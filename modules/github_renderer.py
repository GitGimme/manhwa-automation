"""
github_renderer.py

Triggers GitHub Actions to render videos on a free Ubuntu runner.
The Pi packages assets, uploads them, triggers the workflow,
polls for completion, and downloads the finished MP4.

Segmented rendering flow:
  1. Split all scenes into ≤15-minute segments by audio duration
  2. For each segment (sequentially):
     a. Package only that segment's panels + audio into a zip
     b. Upload zip to a GitHub release
     c. Trigger render_video.yml workflow for that segment
     d. Poll until complete
     e. Download the rendered segment MP4
     f. If a segment fails, log and continue
  3. Concatenate all successful segments locally via ffmpeg stream copy
  4. Return (full_video_path, segments_list)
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

GITHUB_TOKEN  = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO   = os.getenv("GITHUB_REPO", "")
SEGMENT_SECS  = int(os.getenv("SEGMENT_SECONDS", "900"))   # 15 minutes
HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ── Audio duration helper ─────────────────────────────────────────────────────

def _get_audio_duration(audio_path):
    """Return duration of an audio/video file in seconds."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
            capture_output=True, text=True, timeout=10
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


# ── Segmenting ────────────────────────────────────────────────────────────────

def split_scenes_into_segments(scenes, image_paths, audio_paths,
                                max_duration=SEGMENT_SECS):
    """
    Split scenes/images/audio into segments of at most max_duration seconds
    total audio duration.

    Returns list of dicts:
      {scenes, image_paths, audio_paths, duration, scene_indices}
    """
    segments = []
    current = {
        "scenes": [], "image_paths": [], "audio_paths": [],
        "duration": 0.0, "scene_indices": [],
    }

    n = len(audio_paths)
    for i in range(n):
        scene  = scenes[i]       if i < len(scenes)      else {}
        img    = image_paths[i]  if i < len(image_paths) else None
        audio  = audio_paths[i]
        dur    = _get_audio_duration(audio) if audio and os.path.exists(audio) else 0.0

        # Start a new segment if adding this scene would exceed the limit
        # (always add at least one scene per segment)
        if current["duration"] + dur > max_duration and current["scenes"]:
            segments.append(current)
            current = {
                "scenes": [], "image_paths": [], "audio_paths": [],
                "duration": 0.0, "scene_indices": [],
            }

        current["scenes"].append(scene)
        current["image_paths"].append(img)
        current["audio_paths"].append(audio)
        current["duration"] += dur
        current["scene_indices"].append(i)

    if current["scenes"]:
        segments.append(current)

    return segments


# ── Asset packaging ───────────────────────────────────────────────────────────

def _package_segment_assets(scenes, image_paths, audio_paths, music_path,
                              run_id, manhwa, chapter_number):
    """
    Package one segment's assets into a zip file.
    Returns path to the zip file.
    """
    import re
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch          = int(chapter_number)

    zip_path = os.path.join(tempfile.gettempdir(), f"{run_id}_assets.zip")
    print(f"[GitHub] Packaging segment assets → {os.path.basename(zip_path)}...")

    narrations = {}

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # Panels
        for i, img_path in enumerate(image_paths):
            if img_path and os.path.exists(img_path):
                ext      = os.path.splitext(img_path)[1]
                arc_name = f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}"
                zf.write(img_path, arc_name)

        # Audio
        for i, aud_path in enumerate(audio_paths):
            if aud_path and os.path.exists(aud_path):
                arc_name = f"audio/{os.path.basename(aud_path)}"
                zf.write(aud_path, arc_name)

        # Background music
        if music_path and os.path.exists(music_path):
            zf.write(music_path, f"music/{os.path.basename(music_path)}")

        # Narration JSON
        for i, scene in enumerate(scenes):
            if isinstance(scene, dict) and scene.get("narration"):
                narrations[str(i)] = scene["narration"]
        if narrations:
            zf.writestr("narrations.json", json.dumps(narrations))

    mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f"[GitHub] Package ready: {mb:.1f} MB")
    return zip_path


# ── GitHub API helpers ────────────────────────────────────────────────────────

def _create_release(run_id):
    """Create a GitHub release to host the assets zip.
    Returns (release_id, upload_url, tag_name) or (None, None, None).
    """
    url  = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
    tag  = f"render-{run_id}-{int(time.time())}"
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
    """Upload zip to GitHub release. Returns download URL or None."""
    filename = os.path.basename(zip_path)
    url      = f"{upload_url}?name={filename}"
    print(f"[GitHub] Uploading {filename}...", end=" ", flush=True)

    with open(zip_path, "rb") as f:
        resp = requests.post(
            url, data=f,
            headers={**HEADERS, "Content-Type": "application/zip"},
            timeout=600,
        )

    if resp.status_code == 201:
        asset_data   = resp.json()
        asset_id     = asset_data["id"]
        download_url = (
            f"https://api.github.com/repos/{GITHUB_REPO}"
            f"/releases/assets/{asset_id}"
        )
        print("OK")
        return download_url
    print(f"FAILED ({resp.status_code}): {resp.text[:100]}")
    return None


def _trigger_workflow(run_id, manhwa_title, chapter, asset_url):
    """Trigger the render_video.yml workflow. Returns True on success."""
    url  = (
        f"https://api.github.com/repos/{GITHUB_REPO}"
        f"/actions/workflows/render_video.yml/dispatches"
    )
    # Keep workflow runs isolated on the optimization branch until promoted.
    workflow_ref = os.getenv("GITHUB_BRANCH", "optimization").strip() or "optimization"
    data = {
        "ref": workflow_ref,
        "inputs": {
            "run_id":    run_id,
            "manhwa":    manhwa_title,
            "chapter":   str(chapter),
            "asset_url": asset_url,
        },
    }
    resp = requests.post(url, json=data, headers=HEADERS, timeout=30)
    if resp.status_code == 204:
        print(f"[GitHub] Workflow triggered for run_id={run_id} on {workflow_ref}")
        return True
    print(f"[GitHub] Trigger failed: {resp.status_code} {resp.text[:200]}")
    return False


def _get_workflow_run(triggered_after=None, timeout=120):
    """
    Find the most recently queued/in-progress workflow run.
    triggered_after: ISO timestamp string; only consider runs created after this.
    Returns workflow run ID or None.
    """
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs"
    for _ in range(timeout // 5):
        time.sleep(5)
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            runs = resp.json().get("workflow_runs", [])
            for run in runs:
                if triggered_after and run.get("created_at", "") < triggered_after:
                    continue
                if run.get("status") in ("queued", "in_progress"):
                    return run["id"]
    return None


def _poll_workflow(workflow_run_id, timeout=7200, interval=30):
    """Poll until workflow completes. Returns True if successful."""
    url     = (
        f"https://api.github.com/repos/{GITHUB_REPO}"
        f"/actions/runs/{workflow_run_id}"
    )
    print(f"[GitHub] Polling workflow run {workflow_run_id}...")
    elapsed = 0
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200:
            data       = resp.json()
            status     = data.get("status")
            conclusion = data.get("conclusion")
            print(f"[GitHub] {status}/{conclusion} ({elapsed}s elapsed)")
            if status == "completed":
                return conclusion == "success"
    print(f"[GitHub] Polling timed out after {timeout}s")
    return False


def _download_artifact(workflow_run_id, run_id, output_path):
    """Download the rendered MP4 artifact. Returns output_path or None."""
    url  = (
        f"https://api.github.com/repos/{GITHUB_REPO}"
        f"/actions/runs/{workflow_run_id}/artifacts"
    )
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return None

    artifacts = resp.json().get("artifacts", [])
    target    = next((a for a in artifacts if run_id in a["name"]), None)
    if not target:
        print(f"[GitHub] No artifact found for run_id={run_id}")
        return None

    dl_url   = target["archive_download_url"]
    zip_path = output_path.replace(".mp4", "_artifact.zip")

    print(f"[GitHub] Downloading artifact...", end=" ", flush=True)
    resp = requests.get(dl_url, headers=HEADERS, stream=True, timeout=300)
    if resp.status_code == 200:
        with open(zip_path, "wb") as f:
            for chunk in resp.iter_content(8192):
                f.write(chunk)
        with zipfile.ZipFile(zip_path, "r") as zf:
            mp4_files = [n for n in zf.namelist() if n.endswith(".mp4")]
            if mp4_files:
                zf.extract(mp4_files[0], os.path.dirname(output_path))
                extracted = os.path.join(os.path.dirname(output_path), mp4_files[0])
                os.rename(extracted, output_path)
                mb = os.path.getsize(output_path) / (1024 * 1024)
                print(f"OK ({mb:.1f} MB)")
                os.unlink(zip_path)
                return output_path
    print(f"FAILED ({resp.status_code})")
    return None


def _delete_release(release_id, tag_name):
    """Clean up the temporary release and its tag after render."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/{release_id}"
    requests.delete(url, headers=HEADERS, timeout=15)
    tag_url = (
        f"https://api.github.com/repos/{GITHUB_REPO}"
        f"/git/refs/tags/{tag_name}"
    )
    requests.delete(tag_url, headers=HEADERS, timeout=15)


# ── Concatenation ─────────────────────────────────────────────────────────────

def _concatenate_segments(segment_paths, output_path):
    """
    Concatenate MP4 segments using ffmpeg stream copy (no re-encoding).
    Returns True on success.
    """
    if not segment_paths:
        return False

    if len(segment_paths) == 1:
        import shutil
        shutil.copy2(segment_paths[0], output_path)
        return True

    list_path = output_path.replace(".mp4", "_concat_list.txt")
    with open(list_path, "w") as f:
        for p in segment_paths:
            f.write(f"file '{p}'\n")

    print(f"[GitHub] Concatenating {len(segment_paths)} segments → "
          f"{os.path.basename(output_path)}...")
    r = subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0",
        "-i", list_path,
        "-c", "copy", output_path,
    ], capture_output=True, timeout=600)

    try:
        os.unlink(list_path)
    except Exception:
        pass

    if r.returncode == 0 and os.path.exists(output_path):
        mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"[GitHub] Concat complete: {mb:.1f} MB")
        return True

    print(f"[GitHub] Concat failed: {r.stderr.decode()[:300]}")
    return False


# ── Single-segment render ─────────────────────────────────────────────────────

def _render_segment(seg_idx, seg_scenes, seg_images, seg_audios, music_path,
                    run_id, manhwa, chapter_number, output_dir):
    """
    Run the full GitHub Actions render flow for one segment.
    Returns the path to the downloaded segment MP4, or None on failure.
    """
    seg_run_id = f"{run_id}_seg{seg_idx:02d}"
    total_dur  = sum(
        _get_audio_duration(a) for a in seg_audios if a and os.path.exists(a)
    )
    print(f"\n[GitHub] Segment {seg_idx + 1}: "
          f"{len(seg_scenes)} scenes, {total_dur:.0f}s "
          f"({total_dur / 60:.1f} min)")

    # 1. Package
    zip_path = _package_segment_assets(
        seg_scenes, seg_images, seg_audios,
        music_path, seg_run_id, manhwa, chapter_number,
    )

    # 2. Create release
    release_id, upload_url, tag_name = _create_release(seg_run_id)
    if not release_id:
        return None

    # 3. Upload zip
    asset_url = _upload_asset(upload_url, zip_path)
    try:
        os.unlink(zip_path)
    except Exception:
        pass
    if not asset_url:
        _delete_release(release_id, tag_name)
        return None

    # 4. Trigger workflow
    trigger_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not _trigger_workflow(seg_run_id, manhwa["title"], chapter_number, asset_url):
        _delete_release(release_id, tag_name)
        return None

    # 5. Find the workflow run
    time.sleep(10)
    workflow_run_id = _get_workflow_run(triggered_after=trigger_time)
    if not workflow_run_id:
        print(f"[GitHub] Segment {seg_idx + 1}: could not find workflow run")
        _delete_release(release_id, tag_name)
        return None

    # 6. Poll until complete
    success = _poll_workflow(workflow_run_id)
    if not success:
        print(f"[GitHub] Segment {seg_idx + 1}: workflow failed or timed out")
        _delete_release(release_id, tag_name)
        return None

    # 7. Download artifact
    output_path = os.path.join(output_dir, f"{seg_run_id}_segment.mp4")
    result = _download_artifact(workflow_run_id, seg_run_id, output_path)

    # 8. Cleanup release regardless of download result
    _delete_release(release_id, tag_name)

    return result


# ── Public entry point ────────────────────────────────────────────────────────

def render_with_github_actions(scenes, image_paths, audio_paths, music_path,
                                run_id, manhwa, chapter_number):
    """
    Full segmented GitHub Actions render pipeline.

    Splits scenes into ≤15-minute segments, renders each via a separate
    GitHub Actions job, downloads them, and concatenates into one final MP4.

    Returns:
        (full_video_path, segments) where segments is a list of:
          {index, video_path, duration, scene_count, scenes, audio_paths,
           scene_indices, status}
        Returns (None, []) on complete failure.
    """
    if not GITHUB_TOKEN or not GITHUB_REPO:
        print("[GitHub] ERROR: GITHUB_TOKEN or GITHUB_REPO not set in config/.env")
        return None, []

    print(f"\n[GitHub] Starting segmented render — "
          f"{manhwa['title']} Ch.{chapter_number}")

    # Split into ≤15-minute segments
    raw_segments = split_scenes_into_segments(
        scenes, image_paths, audio_paths, max_duration=SEGMENT_SECS
    )
    total_dur = sum(s["duration"] for s in raw_segments)
    print(f"[GitHub] {len(raw_segments)} segment(s), "
          f"{total_dur:.0f}s total ({total_dur / 60:.1f} min)")

    rendered = []
    for seg_idx, seg in enumerate(raw_segments):
        seg_video = _render_segment(
            seg_idx,
            seg["scenes"],
            seg["image_paths"],
            seg["audio_paths"],
            music_path,
            run_id,
            manhwa,
            chapter_number,
            OUTPUT_DIR,
        )

        status = "done" if seg_video else "failed"
        if not seg_video:
            print(f"[GitHub] Segment {seg_idx + 1} FAILED — continuing")

        rendered.append({
            "index":        seg_idx,
            "video_path":   seg_video,
            "duration":     seg["duration"],
            "scene_count":  len(seg["scenes"]),
            "scenes":       seg["scenes"],
            "audio_paths":  seg["audio_paths"],
            "scene_indices": seg["scene_indices"],
            "status":       status,
        })

    successful = [s for s in rendered if s["video_path"]]
    if not successful:
        print("[GitHub] All segments failed — no video produced")
        return None, rendered

    # Single segment: no concat needed
    if len(successful) == 1:
        print(f"[GitHub] Single segment — skipping concatenation")
        return successful[0]["video_path"], rendered

    # Concatenate
    full_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    seg_paths = [s["video_path"] for s in successful]

    if _concatenate_segments(seg_paths, full_path):
        print(f"[GitHub] Final video: {os.path.basename(full_path)}")
        return full_path, rendered

    # Concatenation failed — return first successful segment as fallback
    print("[GitHub] Concatenation failed — returning first successful segment")
    return successful[0]["video_path"], rendered
