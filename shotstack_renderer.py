"""
shotstack_renderer.py

Builds manhwa recap videos using Shotstack cloud API.

Features:
- Smart panel effects: zooms and pans based on panel orientation
- Word-by-word captions from narration text
- Background music via soundtrack
- Landscape 16:9 output
- Uploads via Shotstack ingest API (no third party hosting)
"""

import os
import re
import time
import requests
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "config", ".env"))

SHOTSTACK_ENV            = os.getenv("SHOTSTACK_ENV", "sandbox")
SHOTSTACK_SANDBOX_KEY    = os.getenv("SHOTSTACK_SANDBOX_KEY", "")
SHOTSTACK_PRODUCTION_KEY = os.getenv("SHOTSTACK_PRODUCTION_KEY", "")

API_KEY    = SHOTSTACK_SANDBOX_KEY if SHOTSTACK_ENV == "sandbox" else SHOTSTACK_PRODUCTION_KEY
VERSION    = "stage" if SHOTSTACK_ENV == "sandbox" else "v1"
EDIT_URL   = f"https://api.shotstack.io/edit/{VERSION}"
INGEST_URL = f"https://api.shotstack.io/ingest/{VERSION}"

HEADERS = {
    "x-api-key": API_KEY,
    "Content-Type": "application/json",
    "Accept": "application/json",
}

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)

GROQ_API_KEY = ""
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
if os.path.exists(_env_path):
    for _line in open(_env_path):
        if _line.strip().startswith("GROQ_API_KEY="):
            GROQ_API_KEY = _line.strip().split("=", 1)[1].strip()
            break


def analyze_panel_whitespace(image_path):
    """
    Examine a panel and return the appropriate animation type.

    Tall panels (height > 2× width, e.g. scaled webtoon strips) always use
    scroll_down so Shotstack pans from top to bottom over the full panel.

    For normal panels examine top/bottom 15% brightness:
      {"type": "scroll_down"} — top is white, content at bottom
      {"type": "scroll_up"}   — bottom is white, content at top
      {"type": "zoom"}        — neither edge white → slight Ken Burns zoom
    """
    try:
        from PIL import Image
        img  = Image.open(image_path).convert("RGB")
        w, h = img.size

        THRESHOLD = 240

        # Tall panel (webtoon strip scaled to 1080px wide) → always scroll down
        if h > w * 2:
            img.close()
            return {"type": "scroll_down"}

        band_h = max(1, int(h * 0.15))
        top_px = list(img.crop((0, 0, w, band_h)).getdata())
        bot_px = list(img.crop((0, h - band_h, w, h)).getdata())
        img.close()

        top_bright = sum(sum(p) / 3 for p in top_px) / max(1, len(top_px)) > THRESHOLD
        bot_bright = sum(sum(p) / 3 for p in bot_px) / max(1, len(bot_px)) > THRESHOLD

        if top_bright and not bot_bright:
            return {"type": "scroll_down"}
        elif bot_bright and not top_bright:
            return {"type": "scroll_up"}
        elif top_bright and bot_bright:
            return {"type": "scroll_down"}
        else:
            return {"type": "zoom"}
    except Exception:
        return {"type": "zoom"}


def _whitespace_to_effect(anim_type):
    """Map whitespace analysis type to Shotstack effect name."""
    return {"scroll_down": "slideDown", "scroll_up": "slideUp"}.get(anim_type, "zoomIn")


def transcribe_audio(wav_path, max_chars=800):
    """
    Transcribe a WAV file using Groq Whisper.
    Returns transcription text or empty string.
    """
    if not GROQ_API_KEY or not os.path.exists(wav_path):
        return ""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        # Convert to small MP3 for faster upload
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", wav_path, "-q:a", "5", tmp_path
        ], capture_output=True)
        if r.returncode != 0:
            return ""
        import groq
        client = groq.Groq(api_key=GROQ_API_KEY)
        with open(tmp_path, "rb") as f:
            result = client.audio.transcriptions.create(
                model="whisper-large-v3-turbo",
                file=f,
                response_format="verbose_json",
                timestamp_granularities=["word"]
            )
        # Get full text
        text = result.text.strip() if hasattr(result, "text") else ""
        return text[:max_chars] if text else ""
    except Exception as e:
        print(f"  [Whisper] Transcription error: {e}")
        return ""
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ── File upload ───────────────────────────────────────────────────────────────

def upload_to_shotstack(file_path):
    """Upload local file to Shotstack. Returns CDN URL or None."""
    filename = os.path.basename(file_path)
    print(f"  [Shotstack] Uploading {filename}...", end=" ", flush=True)
    try:
        resp = requests.post(f"{INGEST_URL}/upload", headers=HEADERS, timeout=30)
        if resp.status_code not in (200, 201):
            print(f"FAILED ({resp.status_code})")
            return None
        data       = resp.json()
        upload_url = data["data"]["attributes"]["url"]
        source_id  = data["data"]["id"]

        with open(file_path, "rb") as f:
            put = requests.put(upload_url, data=f,
                               headers={"Content-Type": "application/octet-stream"},
                               timeout=120)
        if put.status_code not in (200, 204):
            print(f"FAILED (PUT {put.status_code})")
            return None

        cdn_url = _poll_ingest(source_id)
        if cdn_url:
            print("OK")
            return cdn_url
        print("FAILED (timeout)")
        return None
    except Exception as e:
        print(f"FAILED ({e})")
        return None


def _poll_ingest(source_id, timeout=120, interval=3):
    """Poll until file ready. Returns source URL or None."""
    elapsed = 0
    last_status = None
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        try:
            resp = requests.get(f"{INGEST_URL}/sources/{source_id}",
                                headers=HEADERS, timeout=15)
            if resp.status_code == 200:
                attrs  = resp.json().get("data", {}).get("attributes", {})
                status = attrs.get("status")
                if status != last_status:
                    print(f" [{elapsed}s:{status}]", end=" ", flush=True)
                    last_status = status
                if status == "ready":
                    return attrs.get("source") or attrs.get("url")
                if status in ("failed", "error"):
                    return None
        except Exception:
            pass
    return None


# ── Caption builder ───────────────────────────────────────────────────────────

def _build_word_captions(narration, start_time, duration):
    """
    Build word-by-word caption clips from narration text.
    Distributes words evenly across the scene duration.
    Returns list of Shotstack title clip dicts.
    """
    if not narration or duration <= 0:
        return []

    words = narration.split()
    if not words:
        return []

    # Group into chunks of 4-5 words for readability
    chunks = []
    chunk  = []
    for w in words:
        chunk.append(w)
        if len(chunk) >= 5 or w.endswith(('.', '!', '?', ',')):
            chunks.append(" ".join(chunk))
            chunk = []
    if chunk:
        chunks.append(" ".join(chunk))

    if not chunks:
        return []

    secs_per_chunk = duration / len(chunks)
    clips = []

    for i, text in enumerate(chunks):
        clip_start  = round(start_time + i * secs_per_chunk, 3)
        clip_length = round(secs_per_chunk, 3)

        clips.append({
            "asset": {
                "type":       "title",
                "text":       text,
                "style":      "subtitle",
                "color":      "#ffffff",
                "size":       "medium",
                "background": "#000000bb",
                "position":   "bottom",
                "offset":     {"y": -0.05}
            },
            "start":  round(clip_start, 3),
            "length": round(max(clip_length, 0.5), 3),
        })

    return clips


# ── Smart panel effect ────────────────────────────────────────────────────────

def _get_panel_effect(index, total):
    """
    Rotate through panning effects based on scene index.
    Alternates between different directions for variety.
    """
    effects = [
        "zoomIn",
        "slideUp",
        "slideDown",
        "zoomOut",
        "slideLeft",
        "slideRight",
    ]
    return effects[index % len(effects)]


# ── Timeline builder ──────────────────────────────────────────────────────────

def build_timeline(scenes, image_urls, audio_urls, music_url=None,
                   portrait=False):
    """
    Build Shotstack timeline with:
    - Panels sized to FIT (not crop) so full panel is visible
    - Whitespace-aware scroll/zoom effects
    - Audio synced to panel duration
    - Word-by-word captions on separate track
    - Background music via soundtrack

    portrait=True → 1080x1920 (9:16) output for Shorts.
    """
    video_clips   = []
    audio_clips   = []
    caption_clips = []
    current_time  = 0.0
    valid_count   = 0

    for i, (scene, img_url, aud_url) in enumerate(zip(scenes, image_urls, audio_urls)):
        if not img_url or not aud_url:
            continue

        # Sync panel duration exactly to audio duration
        duration = float(scene.get("duration", 5.0))
        if duration <= 0:
            duration = 5.0

        narration = scene.get("narration", "")

        # Use whitespace-aware effect (set by render pipeline) or default
        effect = scene.get("effect", "zoomIn")
        fit    = scene.get("fit", "cover" if portrait else "cover")

        # Panel image with smart pan/zoom based on dimensions
        video_clips.append({
            "asset": {
                "type":  "image",
                "src":   img_url,
            },
            "start":  round(current_time, 3),
            "length": round(duration, 3),
            "effect": effect,
            "fit":    fit,
            "transition": {
                "in":  "fade",
                "out": "fade"
            }
        })

        # Audio — exact same start and length as panel
        audio_clips.append({
            "asset": {
                "type":   "audio",
                "src":    aud_url,
                "volume": 1.0,
            },
            "start":  round(current_time, 3),
            "length": round(duration, 3),
        })

        # Captions — synced to this scene's time window
        if narration:
            captions = _build_word_captions(narration, current_time, duration)
            caption_clips.extend(captions)

        current_time += duration
        valid_count  += 1

    if valid_count == 0:
        return None

    # Track order — first track renders on TOP
    tracks = []

    # Captions on top
    if caption_clips:
        tracks.append({"clips": caption_clips})

    # Audio narration
    tracks.append({"clips": audio_clips})

    # Panel images at bottom
    tracks.append({"clips": video_clips})

    timeline = {"tracks": tracks, "background": "#000000"}

    # Background music
    if music_url:
        timeline["soundtrack"] = {
            "src":    music_url,
            "effect": "fadeInFadeOut",
            "volume": 0.10,
        }

    if portrait:
        size = {"width": 1080, "height": 1920}
    else:
        size = {"width": 1920, "height": 1080}

    return {
        "timeline": timeline,
        "output": {
            "format":     "mp4",
            "resolution": "hd",
            "fps":        30,
            "quality":    "low",
            "size":       size,
        }
    }


# ── Render ────────────────────────────────────────────────────────────────────

def submit_render(timeline):
    """Submit render job. Returns render_id or None."""
    resp = requests.post(f"{EDIT_URL}/render", json=timeline,
                         headers=HEADERS, timeout=30)
    if resp.status_code in (200, 201):
        render_id = resp.json().get("response", {}).get("id")
        print(f"  [Shotstack] Job submitted: {render_id}")
        return render_id
    print(f"  [Shotstack] Submit failed ({resp.status_code}): {resp.text[:300]}")
    return None


def poll_render(render_id, timeout=7200, interval=20):
    """Poll until render done. Returns download URL or None."""
    print(f"  [Shotstack] Rendering...")
    elapsed = 0
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        try:
            resp = requests.get(f"{EDIT_URL}/render/{render_id}",
                                headers=HEADERS, timeout=15)
            if resp.status_code != 200:
                continue
            data   = resp.json()
            status = data.get("response", {}).get("status")
            print(f"  [Shotstack] {status} ({elapsed}s)")
            if status == "done":
                return data.get("response", {}).get("url")
            if status in ("failed", "error"):
                print(f"  [Shotstack] Error: {data}")
                return None
        except Exception:
            pass
    print(f"  [Shotstack] Timeout after {timeout}s")
    return None


def download_video(url, output_path):
    """Download finished video."""
    print(f"  [Shotstack] Downloading...", end=" ", flush=True)
    resp = requests.get(url, stream=True, timeout=300)
    if resp.status_code == 200:
        with open(output_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"OK ({mb:.1f}MB)")
        return output_path
    print(f"FAILED ({resp.status_code})")
    return None


# ── Main entry point ──────────────────────────────────────────────────────────

def render_with_shotstack(scenes, image_paths, audio_paths, music_path,
                          run_id, manhwa, chapter_number):
    """
    Full Shotstack render pipeline.
    Returns path to final MP4 or None.
    """
    if not API_KEY:
        print("[Shotstack] ERROR: No API key in config/.env")
        return None

    print(f"\n[Shotstack] Starting render — {manhwa['title']} Ch.{chapter_number}")
    print(f"[Shotstack] Environment: {SHOTSTACK_ENV} | {len(scenes)} scenes")

    from modules.voice_generator import get_audio_duration

    # Filter non-story panels and analyze dimensions
    try:
        sys_path = os.path.dirname(os.path.abspath(__file__))
        import sys
        if sys_path not in sys.path:
            sys.path.insert(0, sys_path)
        from panel_filter import filter_and_analyze_panels
        analyzed = filter_and_analyze_panels(image_paths, verbose=True)
        print(f"[Shotstack] {len(analyzed)}/{len(image_paths)} panels passed filter")

        # Rebuild image_paths and add effect/fit to scenes
        filtered_paths = [a["path"] for a in analyzed]
        for i, (scene, analysis) in enumerate(zip(scenes, analyzed)):
            if isinstance(scene, dict):
                scene["effect"] = analysis["effect"]
                scene["fit"]    = analysis["fit"]
        image_paths = filtered_paths
    except Exception as e:
        print(f"[Shotstack] Panel filter skipped: {e}")

    # Apply whitespace analysis to set scroll direction per panel
    print(f"[Shotstack] Analyzing {len(image_paths)} panels for scroll direction...")
    for i, (img_path, scene) in enumerate(zip(image_paths, scenes)):
        if img_path and os.path.exists(img_path) and isinstance(scene, dict):
            anim           = analyze_panel_whitespace(img_path)
            scene["effect"] = _whitespace_to_effect(anim["type"])
            scene["fit"]    = "cover"

    # Add duration AND transcription to scenes from audio
    print(f"[Shotstack] Transcribing {len(audio_paths)} audio files for captions...")
    for i, (scene, aud_path) in enumerate(zip(scenes, audio_paths)):
        if not aud_path or not os.path.exists(aud_path):
            continue
        if isinstance(scene, dict):
            # Always get duration from actual audio
            scene["duration"] = get_audio_duration(aud_path)
            # Transcribe if narration is empty
            if not scene.get("narration", "").strip():
                print(f"  Transcribing scene {i+1}/{len(audio_paths)}...", end=" ", flush=True)
                text = transcribe_audio(aud_path)
                scene["narration"] = text
                print(f"OK ({len(text)} chars)" if text else "empty")

    # Collect all files to upload
    all_files = []
    for i, (img_path, aud_path) in enumerate(zip(image_paths, audio_paths)):
        if img_path and os.path.exists(img_path):
            all_files.append(("image", i, img_path))
        if aud_path and os.path.exists(aud_path):
            all_files.append(("audio", i, aud_path))
    if music_path and os.path.exists(music_path):
        all_files.append(("music", -1, music_path))

    print(f"[Shotstack] Uploading {len(all_files)} files (2 workers)...")

    def do_upload(file_type, idx, path):
        url = upload_to_shotstack(path)
        return (file_type, idx, url)

    results = {}
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {executor.submit(do_upload, ft, idx, path): (ft, idx)
                   for ft, idx, path in all_files}
        for future in as_completed(futures):
            ft, idx, url = future.result()
            results[(ft, idx)] = url

    image_urls = [results.get(("image", i)) for i in range(len(image_paths))]
    audio_urls = [results.get(("audio", i)) for i in range(len(audio_paths))]
    music_url  = results.get(("music", -1))

    # Smart panel matching — cycle panels to match audio count
    # If fewer panels than audio, repeat panels evenly
    if len(image_urls) < len(audio_urls):
        expanded = []
        for i in range(len(audio_urls)):
            idx = i % len(image_urls)
            expanded.append(image_urls[idx])
        image_urls = expanded
        print(f"[Shotstack] Expanded {len(image_paths)} panels to match {len(audio_urls)} audio clips")

    valid = sum(1 for i, a in zip(image_urls, audio_urls) if i and a)
    print(f"\n[Shotstack] {valid}/{len(scenes)} scenes ready")

    if valid == 0:
        print("[Shotstack] No valid scenes — cannot render")
        return None

    print(f"[Shotstack] Building timeline with captions and effects...")
    timeline = build_timeline(scenes, image_urls, audio_urls, music_url)
    if not timeline:
        print("[Shotstack] Empty timeline")
        return None

    render_id = submit_render(timeline)
    if not render_id:
        return None

    video_url = poll_render(render_id)
    if not video_url:
        return None

    output_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    return download_video(video_url, output_path)


# ── Vertical Shorts renderer ──────────────────────────────────────────────────

def render_shorts_with_shotstack(scenes, image_paths, audio_paths,
                                 run_id, manhwa, chapter_number,
                                 srt_paths=None, n_shorts=5):
    """
    Render 3-5 vertical (1080x1920) Short clips using Shotstack.

    Picks most dramatic scenes (highest word count in narration),
    renders each as a separate portrait MP4 with:
    - Whitespace-aware scroll animation
    - Scene audio
    - Subtitle captions from SRT (or word-split from narration)
    - Duration capped at 59 seconds

    Returns list of local MP4 paths.
    """
    if not API_KEY:
        print("[Shotstack Shorts] ERROR: No API key")
        return []

    from modules.voice_generator import get_audio_duration

    # Pick 3-5 most dramatic scenes (highest word count)
    scene_info = []
    for i, (scene, img, aud) in enumerate(zip(scenes, image_paths, audio_paths)):
        if not img or not os.path.exists(img):
            continue
        if not aud or not os.path.exists(aud):
            continue
        words = len(scene.get("narration", "").split())
        dur   = get_audio_duration(aud)
        if dur <= 0 or dur > 59:
            continue
        scene_info.append({
            "idx":       i,
            "scene":     scene,
            "img_path":  img,
            "aud_path":  aud,
            "words":     words,
            "duration":  dur,
            "srt_path":  (srt_paths[i] if srt_paths and i < len(srt_paths) else None),
        })

    if not scene_info:
        print("[Shotstack Shorts] No eligible scenes")
        return []

    # Sort by word count desc, take top n_shorts
    scene_info.sort(key=lambda x: x["words"], reverse=True)
    selected = scene_info[:max(3, min(n_shorts, len(scene_info)))]
    print(f"[Shotstack Shorts] Rendering {len(selected)} portrait short(s)...")

    results = []

    for si in selected:
        i         = si["idx"]
        scene     = dict(si["scene"])
        img_path  = si["img_path"]
        aud_path  = si["aud_path"]
        duration  = si["duration"]

        # Whitespace analysis
        anim          = analyze_panel_whitespace(img_path)
        scene["effect"]   = _whitespace_to_effect(anim["type"])
        scene["fit"]      = "cover"
        scene["duration"] = duration

        short_run_id = f"{run_id}_short_{i:03d}"
        out_path     = os.path.join(OUTPUT_DIR, f"{short_run_id}_portrait.mp4")

        if os.path.exists(out_path) and os.path.getsize(out_path) > 10_000:
            print(f"[Shotstack Shorts] Scene {i} — cached")
            results.append(out_path)
            continue

        print(f"[Shotstack Shorts] Scene {i} — uploading assets...")
        img_url = upload_to_shotstack(img_path)
        aud_url = upload_to_shotstack(aud_path)
        if not img_url or not aud_url:
            print(f"[Shotstack Shorts] Scene {i} — upload failed, skipping")
            continue

        timeline = build_timeline(
            [scene], [img_url], [aud_url],
            music_url=None, portrait=True,
        )
        if not timeline:
            continue

        render_id = submit_render(timeline)
        if not render_id:
            continue

        video_url = poll_render(render_id)
        if not video_url:
            continue

        path = download_video(video_url, out_path)
        if path:
            print(f"[Shotstack Shorts] Scene {i} → {os.path.basename(path)}")
            results.append(path)

    print(f"[Shotstack Shorts] {len(results)} portrait short(s) rendered")
    return results
