"""
test_shotstack.py

Tests Shotstack rendering with a few panels and one audio file.
Transcribes audio via Groq Whisper, builds captions, applies effects,
and renders a short test video to verify everything works before
running the full pipeline.

Usage:
    python test_shotstack.py
    python test_shotstack.py --panels 3 --audio assets/audio/solo_leveling_ch001_21a09ffe_scene_00.wav
    python test_shotstack.py --panels 5 --scene 2
"""

import os
import sys
import time
import argparse
import subprocess
import requests
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

# ── Load config ───────────────────────────────────────────────────────────────
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
config   = {}
if os.path.exists(env_path):
    for line in open(env_path):
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            k, _, v = line.partition("=")
            config[k.strip()] = v.strip()

GROQ_API_KEY         = config.get("GROQ_API_KEY", "")
SHOTSTACK_SANDBOX_KEY = config.get("SHOTSTACK_SANDBOX_KEY", "")
SHOTSTACK_ENV        = config.get("SHOTSTACK_ENV", "sandbox")
API_KEY              = SHOTSTACK_SANDBOX_KEY if SHOTSTACK_ENV == "sandbox" else config.get("SHOTSTACK_PRODUCTION_KEY", "")
VERSION              = "stage" if SHOTSTACK_ENV == "sandbox" else "v1"
EDIT_URL             = f"https://api.shotstack.io/edit/{VERSION}"
INGEST_URL           = f"https://api.shotstack.io/ingest/{VERSION}"
HEADERS              = {"x-api-key": API_KEY, "Content-Type": "application/json", "Accept": "application/json"}

try:
    from modules.paths import PANELS_DIR, AUDIO_DIR, OUTPUT_DIR
except ImportError:
    PANELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "panels")
    AUDIO_DIR  = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "audio")
    OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_duration(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=10
        )
        return float(r.stdout.strip())
    except Exception:
        return 10.0


def transcribe(wav_path):
    """Transcribe WAV using Groq Whisper. Returns text."""
    if not GROQ_API_KEY:
        print("  [Whisper] No GROQ_API_KEY — skipping transcription")
        return ""
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name
    try:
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
                response_format="text"
            )
        return result.strip() if result else ""
    except Exception as e:
        print(f"  [Whisper] Error: {e}")
        return ""
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def upload_file(file_path):
    """Upload file to Shotstack. Returns CDN URL or None."""
    filename = os.path.basename(file_path)
    print(f"  Uploading {filename}...", end=" ", flush=True)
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

        # Poll for ready
        for _ in range(20):
            time.sleep(3)
            r = requests.get(f"{INGEST_URL}/sources/{source_id}", headers=HEADERS, timeout=15)
            if r.status_code == 200:
                attrs  = r.json().get("data", {}).get("attributes", {})
                status = attrs.get("status")
                if status == "ready":
                    print("OK")
                    return attrs.get("source") or attrs.get("url")
                if status in ("failed", "error"):
                    print(f"FAILED (ingest {status})")
                    return None
        print("FAILED (timeout)")
        return None
    except Exception as e:
        print(f"FAILED ({e})")
        return None


def build_captions(text, start_time, duration):
    """Build word-by-word caption clips."""
    if not text or duration <= 0:
        return []
    words  = text.split()
    chunks = []
    chunk  = []
    for w in words:
        chunk.append(w)
        if len(chunk) >= 5 or w.endswith(('.', '!', '?')):
            chunks.append(" ".join(chunk))
            chunk = []
    if chunk:
        chunks.append(" ".join(chunk))
    if not chunks:
        return []

    secs_per = duration / len(chunks)
    clips    = []
    for i, text in enumerate(chunks):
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
            "start":  round(start_time + i * secs_per, 3),
            "length": round(max(secs_per, 0.5), 3),
        })
    return clips


def build_timeline(panels_urls, audio_url, captions_text, duration,
                    music_url=None, panel_meta=None):
    """Build Shotstack test timeline with smart effects per panel."""
    fallback_effects = ["zoomIn", "zoomOut", "slideLeft", "slideRight", "slideUp", "slideDown"]

    video_clips   = []
    caption_clips = []
    secs_per      = duration / max(len(panels_urls), 1)

    for i, img_url in enumerate(panels_urls):
        if panel_meta and i < len(panel_meta):
            effect = panel_meta[i].get("effect", "zoomIn")
            fit    = panel_meta[i].get("fit", "cover")
        else:
            effect = fallback_effects[i % len(fallback_effects)]
            fit    = "cover"

        # Use video type if clip is .mp4, image type if .jpg/.png
        is_video = img_url and any(img_url.lower().endswith(ext)
                                   for ext in [".mp4", ".mov", ".webm"])
        asset_type = "video" if is_video else "image"

        clip = {
            "asset": {"type": asset_type, "src": img_url},
            "start":  round(i * secs_per, 3),
            "length": round(secs_per, 3),
            "transition": {"in": "fade", "out": "fade"}
        }
        if not is_video:
            clip["effect"] = effect
            clip["fit"]    = fit
        video_clips.append(clip)

    # Captions span full duration
    caption_clips = build_captions(captions_text, 0, duration)

    tracks = []
    if caption_clips:
        tracks.append({"clips": caption_clips})

    tracks.append({"clips": [{
        "asset": {"type": "audio", "src": audio_url, "volume": 1.0},
        "start": 0,
        "length": round(duration, 3),
    }]})

    tracks.append({"clips": video_clips})

    timeline = {"tracks": tracks, "background": "#000000"}
    if music_url:
        timeline["soundtrack"] = {"src": music_url, "effect": "fadeInFadeOut", "volume": 0.10}

    return {
        "timeline": timeline,
        "output": {
            "format":     "mp4",
            "resolution": "hd",
            "fps":        30,
            "quality":    "low",
            "size":       {"width": 1920, "height": 1080}
        }
    }


def submit_render(timeline):
    resp = requests.post(f"{EDIT_URL}/render", json=timeline, headers=HEADERS, timeout=30)
    if resp.status_code in (200, 201):
        rid = resp.json().get("response", {}).get("id")
        print(f"  Job: {rid}")
        return rid
    print(f"  Submit failed ({resp.status_code}): {resp.text[:200]}")
    return None


def poll_render(render_id, timeout=3600, interval=15):
    print("  Rendering...", end=" ", flush=True)
    elapsed = 0
    while elapsed < timeout:
        time.sleep(interval)
        elapsed += interval
        try:
            resp = requests.get(f"{EDIT_URL}/render/{render_id}", headers=HEADERS, timeout=15)
            if resp.status_code == 200:
                data   = resp.json()
                status = data.get("response", {}).get("status")
                print(f"{status}({elapsed}s)...", end=" ", flush=True)
                if status == "done":
                    print()
                    return data.get("response", {}).get("url")
                if status in ("failed", "error"):
                    print(f"\n  Error: {data}")
                    return None
        except Exception:
            pass
    print("\n  Timeout")
    return None


def download(url, out_path):
    resp = requests.get(url, stream=True, timeout=300)
    if resp.status_code == 200:
        with open(out_path, "wb") as f:
            for chunk in resp.iter_content(8192):
                f.write(chunk)
        mb = os.path.getsize(out_path) / (1024*1024)
        print(f"  Saved: {out_path} ({mb:.1f}MB)")
        return out_path
    print(f"  Download failed ({resp.status_code})")
    return None


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Test Shotstack render with panels + audio")
    parser.add_argument("--panels", type=int, default=4,   help="Number of panels to use (default 4)")
    parser.add_argument("--scene",  type=int, default=0,   help="Audio scene index to use (default 0)")
    parser.add_argument("--audio",  default=None,          help="Specific audio file path")
    parser.add_argument("--manhwa", default="Solo_Leveling", help="Manhwa folder name")
    parser.add_argument("--chapter",default="001",         help="Chapter folder e.g. ch001")
    args = parser.parse_args()

    print("\n" + "="*60)
    print("  SHOTSTACK TEST RENDER")
    print("="*60)

    if not API_KEY:
        print("ERROR: SHOTSTACK_SANDBOX_KEY not found in config/.env")
        sys.exit(1)

    # Find panels
    ch_dir = os.path.join(PANELS_DIR, args.manhwa, f"ch{args.chapter.lstrip('ch')}")
    if not os.path.isdir(ch_dir):
        # Try without leading zeros
        ch_dir = os.path.join(PANELS_DIR, args.manhwa, f"ch{int(args.chapter.lstrip('ch')):03d}")

    if not os.path.isdir(ch_dir):
        print(f"ERROR: Panels dir not found: {ch_dir}")
        print(f"Available: {os.listdir(PANELS_DIR) if os.path.isdir(PANELS_DIR) else 'none'}")
        sys.exit(1)

    all_panels = sorted([
        os.path.join(ch_dir, f)
        for f in os.listdir(ch_dir)
        if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    ])

    if not all_panels:
        print(f"ERROR: No panels found in {ch_dir}")
        sys.exit(1)

    # Filter non-story panels
    try:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from panel_filter import filter_and_analyze_panels
        analyzed = filter_and_analyze_panels(all_panels, verbose=True)
        panels   = [a["path"] for a in analyzed[:args.panels]]
        panel_meta = analyzed[:args.panels]
        print(f"\nPanels: {len(panels)} story panels (filtered from {len(all_panels)} total)")
        for p in panel_meta:
            print(f"  {os.path.basename(p['path'])}: {p['width']}x{p['height']} → effect={p['effect']} fit={p['fit']}")
    except Exception as e:
        print(f"Panel filter failed: {e} — using raw panels")
        panels     = all_panels[:args.panels]
        panel_meta = [{"effect": "zoomIn", "fit": "cover"} for _ in panels]
    print(f"\nPanels: {len(panels)} from {ch_dir}")

    # Find audio
    if args.audio:
        audio_path = args.audio
    else:
        audio_files = sorted([
            os.path.join(AUDIO_DIR, f)
            for f in os.listdir(AUDIO_DIR)
            if f.endswith(".wav") and os.path.getsize(os.path.join(AUDIO_DIR, f)) > 10000
        ])
        if not audio_files:
            print(f"ERROR: No audio files in {AUDIO_DIR}")
            sys.exit(1)
        idx        = min(args.scene, len(audio_files) - 1)
        audio_path = audio_files[idx]

    duration = get_duration(audio_path)
    print(f"Audio:  {os.path.basename(audio_path)} ({duration:.1f}s)")

    # Transcribe
    print(f"\nTranscribing audio...")
    text = transcribe(audio_path)
    if text:
        print(f"Transcript ({len(text)} chars):\n  {text[:200]}...")
    else:
        print("No transcript — captions will be skipped")
        text = ""

    # Preprocess panels into proper landscape video clips
    print(f"\nPreprocessing {len(panels)} panels into landscape clips...")
    try:
        from panel_preprocessor import preprocess_panels
        clip_dir     = os.path.join(OUTPUT_DIR, "panel_clips")
        dur_map      = {p: duration / len(panels) for p in panels}
        panel_clips  = preprocess_panels(panels, clip_dir,
                                         duration_map=dur_map, verbose=True)
        print(f"Preprocessed {len(panel_clips)} clips")
    except Exception as e:
        print(f"Preprocessing failed: {e} — using raw panels")
        panel_clips = panels

    # Upload all files in parallel
    print(f"\nUploading {len(panel_clips)} clips + 1 audio...")
    all_files = [("panel", i, p) for i, p in enumerate(panel_clips)]
    all_files.append(("audio", 0, audio_path))

    results = {}
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {executor.submit(upload_file, path): (ft, idx)
                   for ft, idx, path in all_files}
        for future in as_completed(futures):
            ft, idx = futures[future]
            url = future.result()
            results[(ft, idx)] = url

    panel_urls = [results.get(("panel", i)) for i in range(len(panels))]
    audio_url  = results.get(("audio", 0))

    if not audio_url:
        print("ERROR: Audio upload failed")
        sys.exit(1)

    valid_panels = [u for u in panel_urls if u]
    print(f"\n{len(valid_panels)}/{len(panels)} panels uploaded, audio: {'OK' if audio_url else 'FAILED'}")

    if not valid_panels:
        print("ERROR: No panels uploaded")
        sys.exit(1)

    # Build and submit
    print(f"\nBuilding timeline...")
    # Pass panel metadata for smart effects
    panel_effects = []
    for i, url in enumerate(valid_panels):
        if i < len(panel_meta):
            panel_effects.append(panel_meta[i])
        else:
            panel_effects.append({"effect": "zoomIn", "fit": "cover"})
    timeline = build_timeline(valid_panels, audio_url, text, duration, panel_meta=panel_effects)

    print(f"Submitting render job...")
    render_id = submit_render(timeline)
    if not render_id:
        sys.exit(1)

    # Poll
    video_url = poll_render(render_id)
    if not video_url:
        sys.exit(1)

    # Download
    out_path = os.path.join(OUTPUT_DIR, "test_shotstack_output.mp4")
    print(f"\nDownloading...")
    result = download(video_url, out_path)

    if result:
        print(f"\nSUCCESS! Check: {result}")
        print(f"Panels: {len(valid_panels)} | Duration: {duration:.1f}s | Captions: {'yes' if text else 'no'}")
    else:
        print("FAILED to download")


if __name__ == "__main__":
    main()
