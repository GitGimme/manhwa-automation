"""
modal_renderer.py

Offloads ffmpeg video building to Modal.com serverless cloud.
Scenes are sent one at a time to avoid OOM on Pi CM4 4GB.

Pipeline:
  Phase 1 — render_scene_clip: one Modal call per scene → MP4 clip saved to disk
  Phase 2 — stitch_clips:      one Modal call to concat all clips + mix music

Setup:
    pip install modal
    modal token new          # authenticate once
    modal deploy modules/modal_renderer.py  # deploy the app

Usage in video_builder.py:
    Set USE_MODAL=true in config/.env

Cost: ~$0.05-0.15 per video on Modal's cheapest CPU instance
"""

import os
import modal

app = modal.App("manhwa-video-renderer")

renderer_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-liberation", "fonts-dejavu")
    .pip_install("Pillow", "numpy")
)


# ── Phase 1: render one scene into a clip ─────────────────────────────────────

@app.function(
    image=renderer_image,
    cpu=4,
    memory=4096,
    timeout=1800,   # 30 min — covers cold start + image build on first run
    min_containers=1,
    retries=2,      # retry on worker preemption
)
def render_scene_clip(scene_job: dict) -> dict:
    """
    Render a single scene clip on Modal.

    scene_job keys:
        panel_b64:  base64 encoded panel image
        audio_b64:  base64 encoded WAV audio
        duration:   float seconds
        index:      scene index (for logging)
        settings:   {fast_mode, encode_preset, crf, width, height, fps}

    Returns:
        {success: bool, clip_b64: str, error: str}
    """
    import base64, subprocess, tempfile, os

    settings     = scene_job.get("settings", {})
    fast_mode    = settings.get("fast_mode", True)
    preset       = settings.get("encode_preset", "veryfast")
    crf          = settings.get("crf", 23)
    W            = settings.get("width", 1280)
    H            = settings.get("height", 720)
    fps          = settings.get("fps", 30)
    duration     = scene_job["duration"]
    total_frames = max(1, int(duration * fps))

    with tempfile.TemporaryDirectory() as tmp:
        panel_path = os.path.join(tmp, "panel.jpg")
        audio_path = os.path.join(tmp, "audio.wav")
        clip_path  = os.path.join(tmp, "clip.mp4")

        with open(panel_path, "wb") as f:
            f.write(base64.b64decode(scene_job["panel_b64"]))
        with open(audio_path, "wb") as f:
            f.write(base64.b64decode(scene_job["audio_b64"]))

        if fast_mode:
            vf = (
                f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                f"crop={W}:{H},gblur=sigma=15,setsar=1[bg];"
                f"[1:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2"
            )
        else:
            vf = (
                f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                f"crop={W}:{H},gblur=sigma=25,setsar=1[bg];"
                f"[1:v]scale=1280:720:force_original_aspect_ratio=decrease,"
                f"pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,"
                f"scale={int(W*0.87)}:{int(H*0.87)},setsar=1,"
                f"zoompan=z='1.05+0.08*sin(on/{total_frames}*3.14159/2)':"
                f"x='(iw-iw/zoom)*0.5':y='(ih-ih/zoom)*0.35':"
                f"d={total_frames}:s={W}x{H}:fps={fps},setsar=1[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2"
            )

        cmd = [
            "ffmpeg", "-y", "-threads", "0",
            "-loop", "1", "-i", panel_path,
            "-loop", "1", "-i", panel_path,
            "-i", audio_path,
            "-filter_complex", vf,
            "-map", "2:a",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-c:a", "aac", "-b:a", "192k",
            "-t", str(duration), "-pix_fmt", "yuv420p", "-shortest",
            clip_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            return {"success": False, "clip_b64": None, "error": result.stderr[-500:]}

        with open(clip_path, "rb") as f:
            clip_b64 = base64.b64encode(f.read()).decode()

    return {"success": True, "clip_b64": clip_b64, "error": None}


# ── Phase 2: stitch clips + mix music ─────────────────────────────────────────

@app.function(
    image=renderer_image,
    cpu=4,
    memory=8192,
    timeout=3600,
)
def stitch_clips(stitch_job: dict) -> dict:
    """
    Concatenate scene clips and mix in background music.

    stitch_job keys:
        clips_b64:  list of base64 encoded MP4 clips in order
        music_b64:  optional base64 encoded music file
        run_id:     unique run identifier

    Returns:
        {success: bool, video_b64: str, error: str}
    """
    import base64, subprocess, tempfile, os

    clips_b64 = stitch_job["clips_b64"]
    music_b64 = stitch_job.get("music_b64")
    run_id    = stitch_job["run_id"]

    with tempfile.TemporaryDirectory() as tmp:
        clip_paths = []
        for i, cb64 in enumerate(clips_b64):
            p = os.path.join(tmp, f"clip_{i:02d}.mp4")
            with open(p, "wb") as f:
                f.write(base64.b64decode(cb64))
            clip_paths.append(p)

        concat_list = os.path.join(tmp, "concat.txt")
        with open(concat_list, "w") as f:
            for p in clip_paths:
                f.write(f"file '{p}'\n")

        combined = os.path.join(tmp, "combined.mp4")
        result = subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", concat_list, "-c", "copy", combined],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            return {"success": False, "video_b64": None, "error": result.stderr[-500:]}

        final = os.path.join(tmp, "final.mp4")
        if music_b64:
            music_path = os.path.join(tmp, "music.mp3")
            with open(music_path, "wb") as f:
                f.write(base64.b64decode(music_b64))
            result = subprocess.run([
                "ffmpeg", "-y",
                "-i", combined,
                "-stream_loop", "-1", "-i", music_path,
                "-filter_complex",
                "[0:a]volume=1.0[n];[1:a]volume=0.12[m];[n][m]amix=inputs=2:duration=first[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                final
            ], capture_output=True, text=True)
            if result.returncode != 0:
                final = combined  # fallback: skip music
        else:
            final = combined

        with open(final, "rb") as f:
            video_b64 = base64.b64encode(f.read()).decode()

    return {"success": True, "video_b64": video_b64, "error": None}


# ── Local caller — used by video_builder.py ───────────────────────────────────

def render_on_modal(scenes, image_paths, audio_paths, music_path,
                    run_id, manhwa, chapter_number, settings=None):
    """
    Called from video_builder.py when USE_MODAL=True.

    Phase 1: sends scenes to Modal one at a time (low Pi memory usage).
             Each clip is saved to OUTPUT_DIR as a cache file.
    Phase 2: sends all cached clips + music to Modal for final stitch.

    Returns path to final MP4 or None on failure.
    """
    import base64
    try:
        from modules.paths import OUTPUT_DIR
    except ImportError:
        OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    if settings is None:
        settings = {
            "fast_mode":     True,
            "encode_preset": "veryfast",
            "crf":           23,
            "width":         1280,
            "height":        720,
            "fps":           30,
        }

    total      = len(scenes)
    clip_paths = []

    # ── Phase 1: render each scene clip one at a time ─────────────────────────
    print(f"[Modal] Phase 1: rendering {total} scene clips one at a time...")

    with app.run():
        for i, (scene, img_path, aud_path) in enumerate(zip(scenes, image_paths, audio_paths)):
            if not img_path or not os.path.exists(img_path):
                print(f"[Modal] ⚠️  Scene {i+1}/{total}: missing panel — skipping")
                continue
            if not aud_path or not os.path.exists(aud_path):
                print(f"[Modal] ⚠️  Scene {i+1}/{total}: missing audio — skipping")
                continue

            clip_cache = os.path.join(OUTPUT_DIR, f"{run_id}_clip_{i:02d}.mp4")
            if os.path.exists(clip_cache) and os.path.getsize(clip_cache) > 1000:
                print(f"[Modal] Scene {i+1}/{total}: cached ✅")
                clip_paths.append(clip_cache)
                continue

            # Load only this scene's assets — freed after each iteration
            with open(img_path, "rb") as f:
                panel_b64 = base64.b64encode(f.read()).decode()
            with open(aud_path, "rb") as f:
                audio_b64 = base64.b64encode(f.read()).decode()

            scene_job = {
                "panel_b64": panel_b64,
                "audio_b64": audio_b64,
                "duration":  _get_audio_duration(aud_path),
                "index":     i,
                "settings":  settings,
            }

            print(f"[Modal] Scene {i+1}/{total}: sending...", end=" ", flush=True)
            try:
                result = render_scene_clip.remote(scene_job)
            except Exception as e:
                print(f"❌ {e}")
                continue

            if not result.get("success"):
                print(f"❌ {result.get('error', 'unknown')}")
                continue

            with open(clip_cache, "wb") as f:
                f.write(base64.b64decode(result["clip_b64"]))
            kb = os.path.getsize(clip_cache) // 1024
            print(f"✅ {kb}KB")
            clip_paths.append(clip_cache)

        if not clip_paths:
            print("[Modal] ❌ No clips rendered")
            return None

        # ── Phase 2: stitch clips + add music ─────────────────────────────────
        print(f"[Modal] Phase 2: stitching {len(clip_paths)} clips...")

        clips_b64 = []
        for p in clip_paths:
            with open(p, "rb") as f:
                clips_b64.append(base64.b64encode(f.read()).decode())

        music_b64 = None
        if music_path and os.path.exists(music_path):
            with open(music_path, "rb") as f:
                music_b64 = base64.b64encode(f.read()).decode()

        try:
            result = stitch_clips.remote({
                "clips_b64": clips_b64,
                "music_b64": music_b64,
                "run_id":    run_id,
            })
        except Exception as e:
            print(f"[Modal] ❌ Stitch failed: {e}")
            return None

        if not result.get("success"):
            print(f"[Modal] ❌ Stitch error: {result.get('error')}")
            return None

        final_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
        with open(final_path, "wb") as f:
            f.write(base64.b64decode(result["video_b64"]))

        mb = os.path.getsize(final_path) / (1024 * 1024)
        print(f"[Modal] ✅ Final video: {final_path} ({mb:.1f}MB)")
        return final_path


def _get_audio_duration(audio_path):
    """Get WAV duration without ffprobe using Python's wave module."""
    try:
        import wave
        with wave.open(audio_path, "rb") as wf:
            return wf.getnframes() / float(wf.getframerate())
    except Exception:
        try:
            import soundfile as sf
            return sf.info(audio_path).duration
        except Exception:
            return 5.0
