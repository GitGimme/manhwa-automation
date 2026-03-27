"""
colab_renderer.py — Google Drive asset staging for Colab rendering

Stages render assets in Google Drive so a Colab notebook can pick them up:
  1. render.py  — render script from .github/scripts/ (always overwrites)
  2. job.json   — run metadata: run_id, manhwa, chapter (always overwrites)
  3. <run_id>_colab.zip — panels, audio, music, narrations

The Colab notebook reads job.json to know what to render, runs render.py
against the zip, and saves the output MP4 back to the same Drive folder.

Auth:   config/service_account.json (Drive API scope: drive.file)
Folder: GOOGLE_DRIVE_FOLDER_ID from config/.env
"""

import os
import re
import json
import zipfile
import tempfile
from io import BytesIO
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")

_HERE            = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT    = os.path.dirname(_HERE)
SERVICE_ACCOUNT  = os.path.join(_PROJECT_ROOT, "config", "service_account.json")
RENDER_SCRIPT    = os.path.join(_PROJECT_ROOT, ".github", "scripts", "render.py")

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(_PROJECT_ROOT, "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ── Auth ──────────────────────────────────────────────────────────────────────

def _get_drive_service():
    """Return an authenticated Drive v3 service using the service account."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT, scopes=SCOPES
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)


# ── Drive helpers ─────────────────────────────────────────────────────────────

def _find_file(service, name, folder_id):
    """Return file ID if `name` exists in `folder_id`, else None."""
    q = f"name='{name}' and '{folder_id}' in parents and trashed=false"
    resp = service.files().list(q=q, fields="files(id)", pageSize=1).execute()
    files = resp.get("files", [])
    return files[0]["id"] if files else None


def _upload_file(service, folder_id, filename,
                 file_path=None, file_bytes=None,
                 mimetype="application/octet-stream"):
    """
    Upload a file to Drive, overwriting any existing file with the same name.
    Supply either file_path (reads from disk) or file_bytes (in-memory).
    Returns the Drive file ID.
    """
    from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload

    if file_path:
        media = MediaFileUpload(file_path, mimetype=mimetype, resumable=True)
    else:
        media = MediaIoBaseUpload(BytesIO(file_bytes), mimetype=mimetype,
                                  resumable=False)

    existing_id = _find_file(service, filename, folder_id)

    if existing_id:
        result = service.files().update(
            fileId=existing_id,
            media_body=media,
            fields="id",
        ).execute()
    else:
        metadata = {"name": filename, "parents": [folder_id]}
        result = service.files().create(
            body=metadata,
            media_body=media,
            fields="id",
        ).execute()

    return result["id"]


# ── Asset packaging ───────────────────────────────────────────────────────────

def _package_assets(scenes, image_paths, audio_paths, music_path,
                    run_id, manhwa, chapter_number):
    """Bundle all render assets into a zip. Returns the zip file path."""
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch          = int(chapter_number)
    zip_path    = os.path.join(tempfile.gettempdir(), f"{run_id}_colab.zip")

    print(f"[Colab] Packaging assets → {os.path.basename(zip_path)}...")
    narrations = {}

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
    print(f"[Colab] Package ready: {mb:.1f} MB")
    return zip_path


# ── Public entry point ────────────────────────────────────────────────────────

def render_with_colab(scenes, image_paths, audio_paths, music_path,
                      run_id, manhwa, chapter_number):
    """
    Stage render assets in Google Drive for a Colab notebook to process.

    Upload order:
      1. render.py  — render script (overwrites any previous copy)
      2. job.json   — {run_id, manhwa, chapter} (overwrites any previous copy)
      3. <run_id>_colab.zip — all panels + audio + music + narrations

    Returns (None, []) — Colab runs interactively so no video path is
    returned here. Interface is compatible with the other *_renderer modules.
    """
    if not FOLDER_ID:
        print("[Colab] GOOGLE_DRIVE_FOLDER_ID not set in config/.env — skipping")
        return None, []

    if not os.path.exists(SERVICE_ACCOUNT):
        print(f"[Colab] Service account not found: {SERVICE_ACCOUNT} — skipping")
        return None, []

    print(f"\n[Colab] Staging assets — {manhwa['title']} Ch.{chapter_number}")
    print(f"[Colab] Drive folder: {FOLDER_ID}")

    try:
        service = _get_drive_service()
    except Exception as e:
        print(f"[Colab] Drive auth failed: {e}")
        return None, []

    # 1. Upload render.py
    if not os.path.exists(RENDER_SCRIPT):
        print(f"[Colab] render.py not found at {RENDER_SCRIPT} — skipping")
        return None, []

    print(f"[Colab] Uploading render.py...", end=" ", flush=True)
    try:
        _upload_file(service, FOLDER_ID, "render.py",
                     file_path=RENDER_SCRIPT, mimetype="text/x-python")
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []

    # 2. Upload job.json
    job_payload = json.dumps({
        "run_id":  run_id,
        "manhwa":  manhwa["title"],
        "chapter": str(chapter_number),
    }, indent=2).encode()

    print(f"[Colab] Uploading job.json...", end=" ", flush=True)
    try:
        _upload_file(service, FOLDER_ID, "job.json",
                     file_bytes=job_payload, mimetype="application/json")
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []

    # 3. Package and upload assets zip
    try:
        zip_path = _package_assets(
            scenes, image_paths, audio_paths,
            music_path, run_id, manhwa, chapter_number,
        )
    except Exception as e:
        print(f"[Colab] Packaging failed: {e}")
        return None, []

    zip_name = os.path.basename(zip_path)
    print(f"[Colab] Uploading {zip_name}...", end=" ", flush=True)
    try:
        _upload_file(service, FOLDER_ID, zip_name,
                     file_path=zip_path, mimetype="application/zip")
        print("OK")
    except Exception as e:
        print(f"FAILED ({e})")
        return None, []
    finally:
        try:
            os.unlink(zip_path)
        except Exception:
            pass

    print(f"[Colab] Done — open your Colab notebook to render")
    print(f"[Colab] https://drive.google.com/drive/folders/{FOLDER_ID}")
    return None, []
