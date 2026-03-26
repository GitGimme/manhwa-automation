"""
github_renderer.py

Triggers GitHub Actions to render videos on a free Ubuntu runner.
The Pi packages assets, uploads them, triggers the workflow,
polls for completion, and downloads the finished MP4.

Flow:
  1. Package panels + audio + music + narrations into a zip
  2. Upload zip to a GitHub release (free storage)
  3. Trigger workflow_dispatch on render_video.yml
  4. Poll workflow run status
  5. Download finished MP4 artifact
  6. Return path to local MP4
"""

import os
import json
import time
import zipfile
import requests
import tempfile
import subprocess
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO  = os.getenv("GITHUB_REPO", "")
HEADERS      = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


def _package_assets(scenes, image_paths, audio_paths, music_path,
                    run_id, manhwa, chapter_number):
    """
    Package all assets into a zip file for upload.
    Returns path to zip file.
    """
    import re
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch          = int(chapter_number)

    zip_path = os.path.join(tempfile.gettempdir(), f"{run_id}_assets.zip")
    print(f"[GitHub] Packaging assets into {os.path.basename(zip_path)}...")

    narrations = {}

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # Add panels
        for i, img_path in enumerate(image_paths):
            if img_path and os.path.exists(img_path):
                ext      = os.path.splitext(img_path)[1]
                arc_name = f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}"
                zf.write(img_path, arc_name)

        # Add audio
        for i, aud_path in enumerate(audio_paths):
            if aud_path and os.path.exists(aud_path):
                arc_name = f"audio/{os.path.basename(aud_path)}"
                zf.write(aud_path, arc_name)

        # Add music
        if music_path and os.path.exists(music_path):
            zf.write(music_path, f"music/{os.path.basename(music_path)}")

        # Add narrations
        for i, scene in enumerate(scenes):
            if isinstance(scene, dict) and scene.get("narration"):
                narrations[str(i)] = scene["narration"]

        if narrations:
            zf.writestr("narrations.json", json.dumps(narrations))

    mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f"[GitHub] Package ready: {mb:.1f}MB")
    return zip_path


def _create_release(run_id):
    """Create a GitHub release to host the assets zip.
    Returns (release_id, upload_url, tag_name) or (None, None, None).
    """
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
    tag = f"render-{run_id}-{int(time.time())}"
    data = {
        "tag_name":   tag,
        "name":       f"Render {run_id}",
        "body":       f"Assets for render job {run_id}",
        "draft":      False,
        "prerelease": True,
    }
    resp = requests.post(url, json=data, headers=HEADERS, timeout=30)
    if resp.status_code == 201:
        release = resp.json()
        print(f"[GitHub] Release created: {release['id']}")
        return release["id"], release["upload_url"].split("{")[0], tag
    print(f"[GitHub] Release creation failed: {resp.status_code} {resp.text[:200]}")
    return None, None, None


def _upload_asset(upload_url, zip_path):
    """Upload zip to GitHub release."""
    filename = os.path.basename(zip_path)
    url      = f"{upload_url}?name={filename}"
    print(f"[GitHub] Uploading {filename}...", end=" ", flush=True)

    with open(zip_path, "rb") as f:
        resp = requests.post(
            url,
            data=f,
            headers={**HEADERS, "Content-Type": "application/zip"},
            timeout=600
        )

    if resp.status_code == 201:
        asset_data   = resp.json()
        # Use API URL with auth instead of browser_download_url
        # which redirects and loses auth on private repos
        asset_id     = asset_data["id"]
        download_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/assets/{asset_id}"
        print(f"OK")
        return download_url
    print(f"FAILED ({resp.status_code}): {resp.text[:100]}")
    return None


def _trigger_workflow(run_id, manhwa_title, chapter, asset_url):
    """Trigger the render_video.yml workflow."""
    url  = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/render_video.yml/dispatches"
    data = {
        "ref": "main",
        "inputs": {
            "run_id":    run_id,
            "manhwa":    manhwa_title,
            "chapter":   str(chapter),
            "asset_url": asset_url,
        }
    }
    resp = requests.post(url, json=data, headers=HEADERS, timeout=30)
    if resp.status_code == 204:
        print(f"[GitHub] Workflow triggered")
        return True
    print(f"[GitHub] Trigger failed: {resp.status_code} {resp.text[:200]}")
    return False


def _get_workflow_run(run_id, timeout=60):
    """Find the workflow run ID for this render job."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs"
    for _ in range(timeout // 5):
        time.sleep(5)
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            runs = resp.json().get("workflow_runs", [])
            for run in runs:
                if run.get("status") in ("queued", "in_progress", "completed"):
                    return run["id"]
    return None


def _poll_workflow(workflow_run_id, timeout=7200, interval=30):
    """Poll until workflow completes. Returns True if successful."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{workflow_run_id}"
    print(f"[GitHub] Polling workflow {workflow_run_id}...")
    elapsed = 0
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            data       = resp.json()
            status     = data.get("status")
            conclusion = data.get("conclusion")
            print(f"[GitHub] {status}/{conclusion} ({elapsed}s)")
            if status == "completed":
                return conclusion == "success"
    print(f"[GitHub] Timeout after {timeout}s")
    return False


def _download_artifact(workflow_run_id, run_id, output_path):
    """Download the rendered video artifact."""
    url  = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{workflow_run_id}/artifacts"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return None

    artifacts = resp.json().get("artifacts", [])
    target    = next((a for a in artifacts if run_id in a["name"]), None)
    if not target:
        print(f"[GitHub] No artifact found for run {run_id}")
        return None

    # Download zip
    dl_url   = target["archive_download_url"]
    zip_path = output_path.replace(".mp4", "_artifact.zip")

    print(f"[GitHub] Downloading artifact...", end=" ", flush=True)
    resp = requests.get(dl_url, headers=HEADERS, stream=True, timeout=300)
    if resp.status_code == 200:
        with open(zip_path, "wb") as f:
            for chunk in resp.iter_content(8192):
                f.write(chunk)
        # Extract mp4
        with zipfile.ZipFile(zip_path, "r") as zf:
            mp4_files = [n for n in zf.namelist() if n.endswith(".mp4")]
            if mp4_files:
                zf.extract(mp4_files[0], os.path.dirname(output_path))
                extracted = os.path.join(os.path.dirname(output_path), mp4_files[0])
                os.rename(extracted, output_path)
                mb = os.path.getsize(output_path) / (1024*1024)
                print(f"OK ({mb:.1f}MB)")
                os.unlink(zip_path)
                return output_path
    print(f"FAILED ({resp.status_code})")
    return None


def _delete_release(release_id, tag_name):
    """Clean up the temporary release and its tag after render."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/{release_id}"
    requests.delete(url, headers=HEADERS, timeout=15)
    tag_url = f"https://api.github.com/repos/{GITHUB_REPO}/git/refs/tags/{tag_name}"
    requests.delete(tag_url, headers=HEADERS, timeout=15)


def render_with_github_actions(scenes, image_paths, audio_paths, music_path,
                                run_id, manhwa, chapter_number):
    """
    Full GitHub Actions render pipeline.
    Called from video_builder.py when USE_GITHUB=true.
    Returns path to final MP4 or None.
    """
    if not GITHUB_TOKEN or not GITHUB_REPO:
        print("[GitHub] ERROR: GITHUB_TOKEN or GITHUB_REPO not set in config/.env")
        return None

    print(f"\n[GitHub] Starting render — {manhwa['title']} Ch.{chapter_number}")

    # 1. Package assets
    zip_path = _package_assets(scenes, image_paths, audio_paths,
                                music_path, run_id, manhwa, chapter_number)

    # 2. Create release for hosting
    release_id, upload_url, tag_name = _create_release(run_id)
    if not release_id:
        return None

    # 3. Upload assets
    asset_url = _upload_asset(upload_url, zip_path)
    os.unlink(zip_path)
    if not asset_url:
        _delete_release(release_id, tag_name)
        return None

    # 4. Trigger workflow
    if not _trigger_workflow(run_id, manhwa["title"], chapter_number, asset_url):
        _delete_release(release_id, tag_name)
        return None

    # 5. Wait for run to appear
    time.sleep(10)
    workflow_run_id = _get_workflow_run(run_id)
    if not workflow_run_id:
        print("[GitHub] Could not find workflow run")
        _delete_release(release_id, tag_name)
        return None

    # 6. Poll until complete
    success = _poll_workflow(workflow_run_id)
    if not success:
        print("[GitHub] Workflow failed or timed out")
        _delete_release(release_id, tag_name)
        return None

    # 7. Download artifact
    output_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    result      = _download_artifact(workflow_run_id, run_id, output_path)

    # 8. Cleanup release regardless of download success
    _delete_release(release_id, tag_name)

    return result
