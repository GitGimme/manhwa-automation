"""
railway_renderer.py — Railway render client

Packages assets into a zip, POSTs them to the Railway render server,
polls /status until done, then downloads the finished MP4.

Called by video_builder.py when USE_RAILWAY=true.
The server-side counterpart is render_server.py.
"""

import os
import re
import json
import time
import zipfile
import tempfile
import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

RAILWAY_URL = os.getenv("RAILWAY_URL", "").rstrip("/")

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ── Asset packaging ───────────────────────────────────────────────────────────

MAX_PANEL_WIDTH = 1920  # Railway canvas width — no point sending wider panels


def _resize_panel(src_path, max_width=MAX_PANEL_WIDTH):
    """
    Return a path to a copy of the panel scaled to max_width wide (keeping
    aspect ratio). If the panel is already within the limit, returns src_path
    unchanged. Resized copies land in /tmp and are PNG.
    """
    try:
        from PIL import Image
        with Image.open(src_path) as img:
            w, h = img.size
            if w <= max_width:
                return src_path
            new_h   = int(h * max_width / w)
            resized = img.resize((max_width, new_h), Image.LANCZOS)
            dst     = os.path.join(
                tempfile.gettempdir(),
                f"rw_{os.path.splitext(os.path.basename(src_path))[0]}.png",
            )
            resized.save(dst, "PNG", optimize=False)
            return dst
    except Exception:
        return src_path   # fall back to original on any error


def _package_assets(scenes, image_paths, audio_paths, music_path,
                    run_id, manhwa, chapter_number):
    """Bundle all assets for one render job into a zip. Returns zip path."""
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch          = int(chapter_number)
    zip_path    = os.path.join(tempfile.gettempdir(), f"{run_id}_railway.zip")

    print(f"[Railway] Packaging assets → {os.path.basename(zip_path)}...")
    narrations  = {}
    tmp_resized = []   # track temp files to clean up after zip is written

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, img in enumerate(image_paths):
            if img and os.path.exists(img):
                resized = _resize_panel(img)
                if resized != img:
                    tmp_resized.append(resized)
                ext = os.path.splitext(resized)[1]
                zf.write(resized, f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}")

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

    for f in tmp_resized:
        try:
            os.unlink(f)
        except Exception:
            pass

    mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f"[Railway] Package ready: {mb:.1f} MB")
    return zip_path


# ── HTTP helpers ──────────────────────────────────────────────────────────────

def _health_check():
    """Return True if the Railway server responds to /health."""
    try:
        r = requests.get(f"{RAILWAY_URL}/health", timeout=10)
        return r.status_code == 200 and r.json().get("status") == "ok"
    except Exception:
        return False


def _submit_job(zip_path, run_id, manhwa_title, chapter):
    """POST assets zip to /render. Returns job_id string."""
    print(f"[Railway] Submitting job...", end=" ", flush=True)
    with open(zip_path, "rb") as f:
        resp = requests.post(
            f"{RAILWAY_URL}/render",
            files={"zip": (os.path.basename(zip_path), f, "application/zip")},
            data={
                "run_id":  run_id,
                "manhwa":  manhwa_title,
                "chapter": str(chapter),
            },
            timeout=120,
        )
    if resp.status_code != 200:
        raise RuntimeError(
            f"Submit failed: {resp.status_code} {resp.text[:200]}"
        )
    job_id = resp.json()["job_id"]
    print(f"OK  (job_id={job_id})")
    return job_id


def _poll_job(job_id, timeout=7200, interval=20):
    """
    Poll /status/{job_id} until the job is done or failed.
    Prints progress lines as they change.
    Returns True on success.
    """
    url          = f"{RAILWAY_URL}/status/{job_id}"
    elapsed      = 0
    last_progress = ""

    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        try:
            r = requests.get(url, timeout=15)
            if r.status_code != 200:
                print(f"[Railway] Status check returned {r.status_code} — retrying")
                continue
            data     = r.json()
            status   = data.get("status")
            progress = data.get("progress", "")

            if progress and progress != last_progress:
                print(f"[Railway] {progress}")
                last_progress = progress

            if status == "done":
                print(f"[Railway] Job complete ({elapsed}s elapsed)")
                return True
            if status == "failed":
                print(f"[Railway] Job failed: {data.get('error')}")
                return False

        except Exception as e:
            print(f"[Railway] Poll error: {e} — retrying")

    print(f"[Railway] Timed out after {timeout}s")
    return False


def _download_result(job_id, output_path):
    """GET /download/{job_id} and save to output_path. Returns path or None."""
    print(f"[Railway] Downloading result...", end=" ", flush=True)
    try:
        r = requests.get(
            f"{RAILWAY_URL}/download/{job_id}",
            stream=True,
            timeout=300,
        )
        if r.status_code != 200:
            print(f"FAILED ({r.status_code}: {r.text[:100]})")
            return None
        with open(output_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)
        mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"OK ({mb:.1f} MB)")
        return output_path
    except Exception as e:
        print(f"FAILED ({e})")
        return None


# ── Public entry point ────────────────────────────────────────────────────────

def render_with_railway(scenes, image_paths, audio_paths, music_path,
                        run_id, manhwa, chapter_number):
    """
    Full Railway render pipeline.
    Returns (video_path, []) on success, (None, []) on failure.
    The empty list is a segments placeholder for interface compatibility
    with render_with_github_actions.
    """
    if not RAILWAY_URL:
        print("[Railway] RAILWAY_URL not set in config/.env — skipping")
        return None, []

    print(f"\n[Railway] Starting render — {manhwa['title']} Ch.{chapter_number}")
    print(f"[Railway] Server: {RAILWAY_URL}")

    # 1. Health check
    if not _health_check():
        print(f"[Railway] Server not reachable at {RAILWAY_URL}")
        return None, []
    print(f"[Railway] Server healthy")

    # 2. Package
    zip_path = _package_assets(
        scenes, image_paths, audio_paths,
        music_path, run_id, manhwa, chapter_number,
    )

    # 3. Submit
    try:
        job_id = _submit_job(zip_path, run_id, manhwa["title"], chapter_number)
    except Exception as e:
        print(f"[Railway] Submit error: {e}")
        try:
            os.unlink(zip_path)
        except Exception:
            pass
        return None, []
    finally:
        if os.path.exists(zip_path):
            os.unlink(zip_path)

    # 4. Poll
    if not _poll_job(job_id):
        return None, []

    # 5. Download
    output_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    result      = _download_result(job_id, output_path)
    if not result:
        return None, []

    print(f"[Railway] Render complete: {os.path.basename(result)}")
    return result, []
