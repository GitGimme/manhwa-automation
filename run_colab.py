#!/usr/bin/env python3
"""
run_colab.py — Pi-side script to submit a render job to the Colab worker.

Usage:
    python run_colab.py --run_id <id> --manhwa <title> --chapter <num> --assets <zip_path>

    # Or let it build the zip from loose files:
    python run_colab.py --run_id <id> --manhwa <title> --chapter <num> \
        --panels_dir <dir> --audio_dir <dir> --music <file>

The Colab notebook (colab_render.ipynb) must be open and running on Colab.
It polls Drive every 30s, picks up job.json, renders, and uploads the output MP4.
This script uploads the job and polls for the result.

Drive folder is read from config/.env → GOOGLE_DRIVE_FOLDER_ID.
"""

import os
import io
import sys
import json
import time
import pickle
import zipfile
import argparse
import tempfile

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "config", ".env"))

FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")
POLL_INTERVAL = 30   # seconds between Drive polls
TIMEOUT = 7200       # 2 hours max wait


# ── Drive helpers ─────────────────────────────────────────────────────────────

def _get_service():
    from googleapiclient.discovery import build
    token_path = os.path.join(os.path.dirname(__file__), "config", "token.pickle")
    with open(token_path, "rb") as f:
        creds = pickle.load(f)
    return build("drive", "v3", credentials=creds)


def _find(svc, name):
    q = f"name='{name}' and '{FOLDER_ID}' in parents and trashed=false"
    return svc.files().list(q=q, fields="files(id,name,size)").execute().get("files", [])


def _upload(svc, name, content, mime="application/octet-stream"):
    """Upload bytes or file path, replacing any existing file."""
    from googleapiclient.http import MediaIoBaseUpload, MediaFileUpload
    for f in _find(svc, name):
        svc.files().delete(fileId=f["id"]).execute()
    meta = {"name": name, "parents": [FOLDER_ID]}
    if isinstance(content, (str, os.PathLike)):
        media = MediaFileUpload(content, mimetype=mime, resumable=True)
    else:
        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime, resumable=True)
    result = svc.files().create(body=meta, media_body=media, fields="id").execute()
    return result["id"]


def _download(svc, file_id, dest):
    from googleapiclient.http import MediaIoBaseDownload
    with open(dest, "wb") as f:
        dl = MediaIoBaseDownload(f, svc.files().get_media(fileId=file_id))
        done = False
        while not done:
            _, done = dl.next_chunk()
    return dest


# ── Asset packaging ───────────────────────────────────────────────────────────

def _build_zip(run_id, manhwa, chapter, panels_dir, audio_dir, music_path, narrations=None):
    """Build {run_id}_colab.zip from loose asset directories."""
    import re
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa)
    ch = int(chapter)
    zip_path = os.path.join(tempfile.gettempdir(), f"{run_id}_colab.zip")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # Panels
        if panels_dir and os.path.isdir(panels_dir):
            for i, fname in enumerate(sorted(os.listdir(panels_dir))):
                fpath = os.path.join(panels_dir, fname)
                if os.path.isfile(fpath):
                    ext = os.path.splitext(fname)[1]
                    zf.write(fpath, f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}")

        # Audio
        if audio_dir and os.path.isdir(audio_dir):
            for fname in sorted(os.listdir(audio_dir)):
                fpath = os.path.join(audio_dir, fname)
                if os.path.isfile(fpath):
                    zf.write(fpath, f"audio/{fname}")

        # Music
        if music_path and os.path.isfile(music_path):
            zf.write(music_path, f"music/{os.path.basename(music_path)}")

        # Narrations
        if narrations:
            zf.writestr("narrations.json", json.dumps(narrations))

    size_mb = os.path.getsize(zip_path) / 1024 / 1024
    return zip_path, size_mb


# ── Main ──────────────────────────────────────────────────────────────────────

def submit_job(run_id, manhwa, chapter, zip_path):
    """Upload job assets + job.json to Drive. Returns Drive service for polling."""
    if not FOLDER_ID:
        print("[run_colab] ERROR: GOOGLE_DRIVE_FOLDER_ID not set in config/.env")
        sys.exit(1)

    print(f"[run_colab] Connecting to Drive...")
    svc = _get_service()

    # Upload render.py (from .github/scripts/)
    render_py = os.path.join(os.path.dirname(__file__), ".github", "scripts", "render.py")
    if os.path.exists(render_py):
        print(f"[run_colab] Uploading render.py...", end=" ", flush=True)
        _upload(svc, "render.py", render_py, "text/x-python")
        print("OK")
    else:
        print(f"[run_colab] WARNING: render.py not found at {render_py}")

    # Upload asset zip
    zip_name = f"{run_id}_colab.zip"
    mb = os.path.getsize(zip_path) / 1024 / 1024
    print(f"[run_colab] Uploading {zip_name} ({mb:.1f}MB)...", end=" ", flush=True)
    _upload(svc, zip_name, zip_path, "application/zip")
    print("OK")

    # Upload job.json last — this is the trigger the Colab notebook watches for
    job = {"run_id": run_id, "manhwa": manhwa, "chapter": int(chapter)}
    print(f"[run_colab] Uploading job.json (trigger)...", end=" ", flush=True)
    _upload(svc, "job.json", json.dumps(job).encode(), "application/json")
    print("OK")

    print(f"[run_colab] Job submitted. Colab notebook will pick it up within {POLL_INTERVAL}s.")
    print(f"[run_colab] Make sure colab_render.ipynb is open and running on Colab.")
    return svc


def poll_for_output(svc, run_id, output_path):
    """Poll Drive for {run_id}_output.mp4. Downloads to output_path when found."""
    output_name = f"{run_id}_output.mp4"
    error_name = f"{run_id}_error.json"
    elapsed = 0

    print(f"[run_colab] Polling for {output_name}...")
    while elapsed < TIMEOUT:
        time.sleep(POLL_INTERVAL)
        elapsed += POLL_INTERVAL

        # Check for error marker
        err_files = _find(svc, error_name)
        if err_files:
            tmp = tempfile.mktemp(suffix=".json")
            _download(svc, err_files[0]["id"], tmp)
            with open(tmp) as f:
                err = json.load(f)
            print(f"\n[run_colab] Colab reported error: {err.get('error', 'unknown')}")
            return None

        # Check for output
        out_files = _find(svc, output_name)
        if out_files:
            print(f"\n[run_colab] Output ready after {elapsed}s — downloading...")
            _download(svc, out_files[0]["id"], output_path)
            mb = os.path.getsize(output_path) / 1024 / 1024
            print(f"[run_colab] Downloaded {output_path} ({mb:.1f}MB)")
            return output_path

        mins = elapsed // 60
        secs = elapsed % 60
        print(f"[run_colab] Waiting... {mins:02d}:{secs:02d} elapsed", end="\r", flush=True)

    print(f"\n[run_colab] Timed out after {TIMEOUT}s")
    return None


def main():
    parser = argparse.ArgumentParser(description="Submit a render job to the Colab worker")
    parser.add_argument("--run_id",   required=True, help="Unique run identifier")
    parser.add_argument("--manhwa",   required=True, help="Manhwa title")
    parser.add_argument("--chapter",  required=True, type=int, help="Chapter number")
    parser.add_argument("--output",   default=None, help="Where to save the output MP4")

    # Asset sources (option A: pre-built zip)
    parser.add_argument("--zip", default=None, help="Pre-built {run_id}_colab.zip path")

    # Asset sources (option B: loose directories)
    parser.add_argument("--panels_dir", default=None, help="Directory of panel images")
    parser.add_argument("--audio_dir",  default=None, help="Directory of audio files")
    parser.add_argument("--music",      default=None, help="Background music file")
    parser.add_argument("--narrations", default=None, help="narrations.json path")

    args = parser.parse_args()

    # Resolve zip path
    zip_path = args.zip
    zip_built = False
    if not zip_path:
        if not args.panels_dir:
            parser.error("Provide either --zip or --panels_dir (plus optional --audio_dir, --music)")
        narrations = None
        if args.narrations and os.path.exists(args.narrations):
            with open(args.narrations) as f:
                narrations = json.load(f)
        print(f"[run_colab] Packaging assets...")
        zip_path, mb = _build_zip(
            args.run_id, args.manhwa, args.chapter,
            args.panels_dir, args.audio_dir, args.music, narrations
        )
        print(f"[run_colab] Zip ready: {zip_path} ({mb:.1f}MB)")
        zip_built = True

    # Submit to Drive
    svc = submit_job(args.run_id, args.manhwa, args.chapter, zip_path)

    if zip_built:
        os.unlink(zip_path)

    # Poll for result
    output_path = args.output or os.path.join(
        os.path.dirname(__file__), "assets", "output", f"{args.run_id}_final.mp4"
    )
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    result = poll_for_output(svc, args.run_id, output_path)
    if result:
        print(f"[run_colab] Done: {result}")
        sys.exit(0)
    else:
        print(f"[run_colab] Failed to get output")
        sys.exit(1)


if __name__ == "__main__":
    main()
