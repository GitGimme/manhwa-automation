"""
colab_renderer.py — Google Drive asset staging for Colab rendering

Stages render assets in Google Drive so a Colab notebook can pick them up:
  1. render.py — render script from .github/scripts/
  2. job.json — run metadata: run_id, manhwa, chapter  ← triggers the worker
  3. {run_id}_colab.zip — panels, audio, music, narrations

The Colab notebook (colab_render.ipynb) runs continuously on Colab, polling
Drive every 30s for job.json.  When found it renders and uploads the output MP4.
The Pi polls for {run_id}_output.mp4 to appear then downloads it.

To start the worker: open colab_render.ipynb in Colab → Runtime → Run all.
Keep-alive JS + a background thread prevent the session from disconnecting.

For standalone use from the Pi, see run_colab.py.
"""

import os
import json
import time
import pickle
import zipfile
import tempfile
import io

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


def _get_drive_service():
    """Load Drive service using token.pickle OAuth credentials."""
    from googleapiclient.discovery import build
    token_path = os.path.join(
        os.path.dirname(__file__), "..", "config", "token.pickle"
    )
    with open(token_path, "rb") as f:
        creds = pickle.load(f)
    return build("drive", "v3", credentials=creds)


def _upload_file(service, name, content, mime_type="application/octet-stream"):
    """Upload bytes or file path to Drive folder. Returns file ID."""
    from googleapiclient.http import MediaIoBaseUpload, MediaFileUpload

    meta = {"name": name, "parents": [FOLDER_ID]}

    if isinstance(content, (str, os.PathLike)):
        media = MediaFileUpload(content, mimetype=mime_type, resumable=True)
    else:
        media = MediaIoBaseUpload(
            io.BytesIO(content), mimetype=mime_type, resumable=True
        )

    # Delete existing file with same name first
    existing = service.files().list(
        q=f"name='{name}' and '{FOLDER_ID}' in parents",
        fields="files(id)"
    ).execute().get("files", [])
    for f in existing:
        service.files().delete(fileId=f["id"]).execute()

    result = service.files().create(
        body=meta, media_body=media, fields="id"
    ).execute()
    return result["id"]


def _find_output(service, run_id, timeout=7200, interval=30):
    """Poll Drive folder for {run_id}_output.mp4. Returns file ID or None."""
    output_name = f"{run_id}_output.mp4"
    error_name = f"{run_id}_error.json"
    elapsed = 0
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        # Check for error marker written by the Colab worker
        err_files = service.files().list(
            q=f"name='{error_name}' and '{FOLDER_ID}' in parents",
            fields="files(id)"
        ).execute().get("files", [])
        if err_files:
            print(f"  [Colab] Worker reported an error — check Drive for {error_name}")
            return None
        files = service.files().list(
            q=f"name='{output_name}' and '{FOLDER_ID}' in parents",
            fields="files(id,size)"
        ).execute().get("files", [])
        if files:
            print(f"  [Colab] Output found after {elapsed}s")
            return files[0]["id"]
        print(f"  [Colab] Waiting for Colab to finish... ({elapsed}s)", end="\r", flush=True)
    return None


def _download_file(service, file_id, dest_path):
    """Download Drive file to local path."""
    from googleapiclient.http import MediaIoBaseDownload
    request = service.files().get_media(fileId=file_id)
    with open(dest_path, "wb") as f:
        dl = MediaIoBaseDownload(f, request)
        done = False
        while not done:
            _, done = dl.next_chunk()
    return dest_path


def render_with_colab(scenes, image_paths, audio_paths, music_path,
                      run_id, manhwa, chapter_number, **kwargs):
    """
    Stage assets to Google Drive for Colab rendering.
    Returns (video_path, []) or (None, []).
    """
    if not FOLDER_ID:
        print("[Colab] No GOOGLE_DRIVE_FOLDER_ID set — skipping")
        return None, []

    print(f"\n[Colab] Staging assets — {manhwa['title']} Ch.{chapter_number}")
    print(f"[Colab] Drive folder: {FOLDER_ID}")

    try:
        service = _get_drive_service()
    except Exception as e:
        print(f"[Colab] Drive auth failed: {e}")
        return None, []

    # Upload render.py
    render_script = os.path.join(
        os.path.dirname(__file__), "..", ".github", "scripts", "render.py"
    )
    print(f"[Colab] Uploading render.py...", end=" ", flush=True)
    try:
        _upload_file(service, "render.py", render_script, "text/x-python")
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []

    # Write job.json
    job = {
        "run_id": run_id,
        "manhwa": manhwa["title"],
        "chapter": int(chapter_number)
    }
    print(f"[Colab] Uploading job.json...", end=" ", flush=True)
    try:
        _upload_file(service, "job.json",
                     json.dumps(job).encode(), "application/json")
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []

    # Package and upload assets zip
    import re
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch = int(chapter_number)
    zip_name = f"{run_id}_colab.zip"
    zip_path = os.path.join(tempfile.gettempdir(), zip_name)

    narrations = {}
    print(f"[Colab] Packaging assets...", end=" ", flush=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, img in enumerate(image_paths):
            if img and os.path.exists(img):
                ext = os.path.splitext(img)[1]
                zf.write(img, f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}")
        for i, aud in enumerate(audio_paths):
            if aud and os.path.exists(aud):
                zf.write(aud, f"audio/{os.path.basename(aud)}")
        if music_path and os.path.exists(music_path):
            zf.write(music_path, f"music/{os.path.basename(music_path)}")
        for i, scene in enumerate(scenes):
            if isinstance(scene, dict) and scene.get("narration"):
                narrations[str(i)] = scene["narration"]
        if narrations:
            zf.writestr("narrations.json", json.dumps(narrations))

    mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f"{mb:.1f}MB")

    print(f"[Colab] Uploading {zip_name}...", end=" ", flush=True)
    try:
        _upload_file(service, zip_name, zip_path, "application/zip")
        os.unlink(zip_path)
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []

    print(f"[Colab] Assets staged. job.json uploaded — Colab worker will pick up within 30s.")
    print(f"[Colab] (If worker isn't running: open colab_render.ipynb → Runtime → Run all)")
    print(f"[Colab] Polling for output...")

    # Poll for output
    file_id = _find_output(service, run_id)
    if not file_id:
        print(f"[Colab] Timed out waiting for output")
        return None, []

    # Download
    output_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    print(f"[Colab] Downloading output...", end=" ", flush=True)
    try:
        _download_file(service, file_id, output_path)
        mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"OK ({mb:.1f}MB)")
        return output_path, []
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []
