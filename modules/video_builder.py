"""
video_builder.py
Assembles manhwa recap video.

Features:
  - Panel crop (85% of image shown — never the full panel)
  - Subject tracking via panel_analyzer (zoom starts on detected face/body)
  - Slow zoom in + scroll down (no left/right movement)
  - Subtitles burned in per scene from narration text
  - Disclaimer card prepended to every video
  - Background music at low volume
Output: 1920x1080 landscape MP4
"""

import os
import re
import subprocess
import textwrap
from dotenv import load_dotenv
from modules.panel_analyzer import get_focal_point
from modules.paths import OUTPUT_DIR

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))
os.makedirs(OUTPUT_DIR, exist_ok=True)

VIDEO_WIDTH  = 1920
VIDEO_HEIGHT = 1080
FPS          = 30
MUSIC_VOLUME = 0.12

# ── Speed / render settings — override in config/.env ─────────────────────────
# FAST_MODE=true        skip zoompan, much faster on Pi
# USE_MODAL=true        render on Modal cloud instead of locally
# ENCODE_PRESET=ultrafast  fastest local encoding
FAST_MODE       = os.getenv("FAST_MODE",       "false").lower() == "true"
USE_IONOS       = os.getenv("USE_IONOS",        "false").lower() == "true"
USE_MODAL       = os.getenv("USE_MODAL",        "false").lower() == "true"
USE_SHOTSTACK   = os.getenv("USE_SHOTSTACK",    "false").lower() == "true"
USE_GITHUB      = os.getenv("USE_GITHUB",       "false").lower() == "true"
USE_RAILWAY     = os.getenv("USE_RAILWAY",      "false").lower() == "true"
ENCODE_PRESET   = os.getenv("ENCODE_PRESET",    "veryfast")
ENCODE_CRF      = int(os.getenv("ENCODE_CRF",   "23"))
PARALLEL_SCENES = int(os.getenv("PARALLEL_SCENES", "1"))  # 1 = safe for Pi RAM

DISCLAIMER = (
    "This video is a fan-made recap and commentary created for educational "
    "and entertainment purposes. All manga/manhwa panels, characters, and story "
    "elements are the intellectual property of their respective authors, artists, "
    "and publishers. This channel does not claim ownership of any original content. "
    "No copyright infringement is intended. If you are the rights holder and have "
    "concerns, please contact us directly."
)


# ── HELPERS ───────────────────────────────────────────────────────────────────

def get_audio_duration(audio_path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
        capture_output=True, text=True
    )
    try:
        return float(result.stdout.strip())
    except Exception:
        return 5.0


def _write_srt(narration, duration, srt_path):
    """
    Split narration into subtitle chunks and write an SRT file.
    Roughly one chunk per 4 seconds, max ~12 words per line.
    """
    words   = narration.split()
    if not words:
        return

    # How many chunks based on duration
    num_chunks = max(1, int(duration / 4))
    chunk_size = max(1, len(words) // num_chunks)
    chunks     = [words[i:i+chunk_size] for i in range(0, len(words), chunk_size)]

    time_per_chunk = duration / len(chunks)

    def fmt_time(s):
        h  = int(s // 3600)
        m  = int((s % 3600) // 60)
        sc = int(s % 60)
        ms = int((s % 1) * 1000)
        return f"{h:02d}:{m:02d}:{sc:02d},{ms:03d}"

    with open(srt_path, "w", encoding="utf-8") as f:
        for i, chunk in enumerate(chunks):
            start = i * time_per_chunk + 0.3
            end   = min((i + 1) * time_per_chunk - 0.1, duration - 0.1)
            # Wrap long lines at 10 words
            line  = " ".join(chunk)
            if len(chunk) > 10:
                mid  = len(chunk) // 2
                line = " ".join(chunk[:mid]) + "\n" + " ".join(chunk[mid:])
            f.write(f"{i+1}\n{fmt_time(start)} --> {fmt_time(end)}\n{line}\n\n")


# ── DISCLAIMER CARD ───────────────────────────────────────────────────────────

def _build_disclaimer_card(run_id, duration=8):
    """
    Build a static black card with disclaimer text, fully centered.
    Each line drawn individually so vertical centering is exact.
    """
    out_path  = os.path.join(OUTPUT_DIR, f"{run_id}_disclaimer.mp4")
    font_size = 26
    line_gap  = 10
    line_h    = font_size + line_gap

    lines = textwrap.wrap(DISCLAIMER, width=72)
    total_h   = len(lines) * line_h
    y_start   = f"(h-{total_h})/2"  # top of the text block, vertically centered

    # Build one drawtext filter per line, chained with commas
    drawtext_filters = []
    for i, line in enumerate(lines):
        escaped = line.replace("'", "\u2019").replace(":", "\\:")
        y_pos   = f"({y_start})+{i * line_h}"
        drawtext_filters.append(
            f"drawtext=text='{escaped}':"
            f"fontcolor=white:fontsize={font_size}:font=Arial:"
            f"x=(w-text_w)/2:y={y_pos}"
        )

    vf = f"color=black:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:d={duration}," + ",".join(drawtext_filters)

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", vf,
        "-t", str(duration),
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        out_path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode == 0:
        print(f"[VideoBuilder] Disclaimer card ready ({duration}s)")
        return out_path
    else:
        print(f"[VideoBuilder] Disclaimer card failed: {result.stderr[-200:]}")
        return None


# ── SCENE VIDEO ───────────────────────────────────────────────────────────────

def _get_motion_preset(scene_index, fx, fy, total_frames):
    """
    Returns (zoom_expr, x_expr, y_expr) for a scene.
    Cycles through motion styles with slight randomness so it never feels
    mechanical but also never chaotic.
    """
    import random
    rng = random.Random(scene_index * 7 + 13)  # seeded — same result every run

    y_start = max(0.05, min(fy, 0.55))
    y_end   = min(y_start + 0.35, 0.92)

    # Base presets — each is (zoom_expr, x_expr, y_expr, label)
    presets = [
        # 1. Slow zoom in + scroll down on subject (default)
        (
            f"1.05+0.08*sin(on/{total_frames}*3.14159/2)",
            f"(iw-iw/zoom)*{fx:.4f}",
            f"(ih-ih/zoom)*({y_start:.4f}+({y_end:.4f}-{y_start:.4f})*on/{total_frames})",
            "zoom+scroll_down"
        ),
        # 2. Gentle push in, hold center
        (
            f"1.0+0.12*(1-cos(on/{total_frames}*3.14159))/2",
            f"(iw-iw/zoom)*{fx:.4f}",
            f"(ih-ih/zoom)*{fy:.4f}",
            "push_center"
        ),
        # 3. Start zoomed, slowly pull back
        (
            f"max(1.0,1.15-0.10*on/{total_frames})",
            f"(iw-iw/zoom)*{fx:.4f}",
            f"(ih-ih/zoom)*({y_end:.4f}-({y_end:.4f}-{y_start:.4f})*on/{total_frames})",
            "pullback+scroll_up"
        ),
        # 4. Fast zoom in first half, hold second half
        (
            f"1.0+0.12*min(on/({total_frames}*0.5),1.0)",
            f"(iw-iw/zoom)*{fx:.4f}",
            f"(ih-ih/zoom)*{fy:.4f}",
            "quick_push_hold"
        ),
        # 5. Slow drift down with very subtle zoom
        (
            f"1.04+0.02*sin(on/{total_frames}*3.14159)",
            f"(iw-iw/zoom)*{fx:.4f}",
            f"(ih-ih/zoom)*({y_start:.4f}+({y_end:.4f}-{y_start:.4f})*on/{total_frames})",
            "slow_drift"
        ),
    ]

    # Weighted selection — default (0) most common, others occasionally
    weights = [50, 15, 15, 10, 10]
    cumulative = []
    total_w = sum(weights)
    c = 0
    for w in weights:
        c += w
        cumulative.append(c)

    r = rng.randint(1, total_w)
    idx = next(i for i, c in enumerate(cumulative) if r <= c)

    z, x, y, label = presets[idx]
    return z, x, y, label


def _build_scene_video(image_path, audio_path, narration, scene_index, run_id, duration):
    """
    Build one scene clip:
      - Blurred background (same panel, fills frame)
      - Crop 85% foreground panel centered on top
      - Subject tracking with randomized motion preset
      - Subtitles burned in
    """
    scene_video  = os.path.join(OUTPUT_DIR, f"{run_id}_scene_{scene_index:02d}.mp4")
    srt_path     = os.path.join(OUTPUT_DIR, f"{run_id}_scene_{scene_index:02d}.srt")
    total_frames = max(1, int(duration * FPS))

    # Focal point
    try:
        fx, fy = get_focal_point(image_path)
    except Exception:
        fx, fy = 0.5, 0.25

    # Motion preset
    zoom_expr, x_expr, y_expr, motion_label = _get_motion_preset(scene_index, fx, fy, total_frames)
    print(f"  [VideoBuilder] Scene {scene_index+1}: motion={motion_label} focus=({fx:.2f},{fy:.2f})")

    # SRT
    _write_srt(narration or "", duration, srt_path)
    srt_escaped = srt_path.replace("\\", "/").replace(":", "\\:")

    crop_pct = 0.85
    pad_w    = int(VIDEO_WIDTH  * 1.3)
    pad_h    = int(VIDEO_HEIGHT * 1.3)

    if FAST_MODE:
        # Fast mode: no zoompan — static scale + overlay only
        filter_complex = (
            f"[0:v]scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},gblur=sigma=15,setsar=1[bg];"
            f"[1:v]scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=decrease,"
            f"pad={VIDEO_WIDTH}:{VIDEO_HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"
            f"subtitles='{srt_escaped}':"
            f"force_style='FontName=Arial,FontSize=20,PrimaryColour=&H00FFFFFF,"
            f"OutlineColour=&H00000000,Outline=2,Shadow=1,Alignment=2,MarginV=30'"
        )
    else:
        filter_complex = (
            # [0]: blurred background
            f"[0:v]scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},gblur=sigma=25,setsar=1[bg];"

            # [1]: foreground — zoompan at 720p then upscale to 1080p (much faster)
            f"[1:v]scale=1280:720:force_original_aspect_ratio=decrease,"
            f"pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,"
            f"scale={int(pad_w*0.67)}:{int(pad_h*0.67)},setsar=1,"
            f"zoompan="
            f"z='{zoom_expr}':"
            f"x='{x_expr}':"
            f"y='{y_expr}':"
            f"d={total_frames}:s=1280x720:fps={FPS},"
            f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT},setsar=1[fg];"

            # Overlay fg centered on bg
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"

            # Subtitles
            f"subtitles='{srt_escaped}':"
            f"force_style='FontName=Arial,FontSize=20,PrimaryColour=&H00FFFFFF,"
            f"OutlineColour=&H00000000,Outline=2,Shadow=1,Alignment=2,MarginV=30',"
            f"drawtext=text='YT\\: Manhwa Automated':"
            f"fontcolor=white@0.35:fontsize=18:font=Arial:"
            f"x=w-text_w-20:y=20"
        )

    cmd = [
        "ffmpeg", "-y",
        "-threads", "0",          # use all available CPU cores
        "-loop", "1", "-i", image_path,
        "-loop", "1", "-i", image_path,
        "-i", audio_path,
        "-filter_complex", filter_complex,
        "-map", "2:a",
        "-c:v", "libx264", "-preset", ENCODE_PRESET, "-crf", str(ENCODE_CRF),
        "-threads", "0",          # also max encoder threads
        "-c:a", "aac", "-b:a", "192k",
        "-t", str(duration),
        "-pix_fmt", "yuv420p",
        "-shortest",
        scene_video
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        print(f"  [VideoBuilder] Scene {scene_index} failed, retrying without subtitles...")
        fc_nosubs = filter_complex.split(",subtitles=")[0]
        cmd[cmd.index(filter_complex)] = fc_nosubs
        result2 = subprocess.run(cmd, capture_output=True, text=True)
        if result2.returncode != 0:
            print(f"  [VideoBuilder] Scene {scene_index} fallback to static")
            cmd_static = [
                "ffmpeg", "-y",
                "-loop", "1", "-i", image_path,
                "-i", audio_path,
                "-vf", f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=decrease,"
                       f"pad={VIDEO_WIDTH}:{VIDEO_HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
                "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k",
                "-t", str(duration), "-pix_fmt", "yuv420p", "-shortest",
                scene_video
            ]
            subprocess.run(cmd_static, capture_output=True)

    if os.path.exists(srt_path):
        os.remove(srt_path)

    return scene_video if os.path.exists(scene_video) else None
def _get_transition(scene_index):
    """
    Returns an xfade transition name for between scenes.
    Mostly fade/dissolve for subtlety, occasional wipe or slide for variety.
    Seeded so it's consistent across runs.
    """
    import random
    rng = random.Random(scene_index * 31 + 7)
    weights = [
        ("fade",       40),
        ("dissolve",   30),
        ("fadeblack",  15),
        ("slideleft",   5),
        ("slideright",  5),
        ("wipeleft",    5),
    ]
    total = sum(w for _, w in weights)
    r = rng.randint(1, total)
    c = 0
    for name, w in weights:
        c += w
        if r <= c:
            return name
    return "fade"


def _concatenate_scenes(scene_videos, run_id):
    """
    Concatenate scene clips with xfade transitions between them.
    Falls back to simple concat if xfade fails.
    """
    def get_dur(path):
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True
        )
        try:    return float(r.stdout.strip())
        except: return 6.0

    def has_audio(path):
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True)
        return "audio" in r.stdout

    # Patch silent audio onto any clip missing it (e.g. disclaimer card)
    patched = []
    for sv in scene_videos:
        if not has_audio(sv):
            patched_path = sv.replace(".mp4", "_a.mp4")
            dur = get_dur(sv)
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", sv,
                "-f", "lavfi", "-i", f"aevalsrc=0:c=stereo:s=44100:d={dur}",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                "-shortest", patched_path
            ], capture_output=True)
            patched.append(patched_path)
        else:
            patched.append(sv)
    scene_videos = patched

    if len(scene_videos) == 1:
        combined_path = os.path.join(OUTPUT_DIR, f"{run_id}_combined.mp4")
        import shutil
        shutil.copy(scene_videos[0], combined_path)
        return combined_path

    TRANSITION_DURATION = 0.5  # seconds — short enough to feel snappy
    combined_path = os.path.join(OUTPUT_DIR, f"{run_id}_combined.mp4")

    # Get duration of each clip
    durations = [get_dur(v) for v in scene_videos]

    # Build xfade filter chain
    # Each xfade offsets by cumulative duration minus overlap
    inputs = []
    for v in scene_videos:
        inputs += ["-i", v]

    # Build filter_complex string chaining all clips together
    filter_parts = []
    cumulative_offset = 0.0

    for i in range(len(scene_videos) - 1):
        transition  = _get_transition(i)
        in_a        = f"[v{i}]" if i > 0 else f"[{i}:v]"
        in_b        = f"[{i+1}:v]"
        out         = f"[v{i+1}]"
        cumulative_offset += durations[i] - TRANSITION_DURATION
        offset = round(cumulative_offset, 3)

        filter_parts.append(
            f"{in_a}{in_b}xfade=transition={transition}:"
            f"duration={TRANSITION_DURATION}:offset={offset}{out}"
        )

    # Audio: simple concat (transitions are video only)
    n = len(scene_videos)
    audio_inputs  = "".join(f"[{i}:a]" for i in range(n))
    filter_parts.append(f"{audio_inputs}concat=n={n}:v=0:a=1[aout]")

    filter_complex = ";".join(filter_parts)
    last_v = f"[v{n-1}]"

    cmd = (
        ["ffmpeg", "-y", "-loglevel", "error"]
        + inputs
        + ["-filter_complex", filter_complex,
           "-map", last_v, "-map", "[aout]",
           "-c:v", "libx264", "-preset", ENCODE_PRESET, "-crf", str(ENCODE_CRF),
           "-c:a", "aac", "-b:a", "192k",
           "-pix_fmt", "yuv420p",
           combined_path]
    )

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode == 0:
        print(f"[VideoBuilder] ✅ Transitions applied ({len(scene_videos)-1} cuts)")
        return combined_path

    # Fallback: plain concat if xfade fails
    print(f"[VideoBuilder] xfade failed, falling back to plain concat...")
    concat_list_path = os.path.join(OUTPUT_DIR, f"{run_id}_concat.txt")
    with open(concat_list_path, "w") as f:
        for sv in scene_videos:
            f.write(f"file '{sv}'\n")
    cmd2 = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0",
        "-i", concat_list_path,
        "-c", "copy", combined_path
    ]
    r2 = subprocess.run(cmd2, capture_output=True, text=True)
    if os.path.exists(concat_list_path):
        os.remove(concat_list_path)
    return combined_path if r2.returncode == 0 else None


# ── MUSIC ─────────────────────────────────────────────────────────────────────

def _add_music(combined_video, music_path, run_id):
    final_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
    cmd = [
        "ffmpeg", "-y",
        "-i", combined_video,
        "-stream_loop", "-1", "-i", music_path,
        "-filter_complex",
        f"[0:a]volume=1.0[narration];[1:a]volume={MUSIC_VOLUME}[music];"
        f"[narration][music]amix=inputs=2:duration=first:dropout_transition=2[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
        final_path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[VideoBuilder] Music mix error — skipping music.")
        return combined_video
    return final_path


# ── MAIN ENTRY ────────────────────────────────────────────────────────────────

def build_video(scenes, image_paths, audio_paths, music_path, run_id, manhwa, chapter_number, chapter_range=None):
    """
    Build the full chapter recap video.
    If USE_MODAL=true in .env, renders on Modal cloud.
    Otherwise renders locally with ffmpeg.
    Returns path to final MP4.
    """
    print(f"[VideoBuilder] Building video for {manhwa['title']} Chapter {chapter_number}...")

    # ── Shotstack cloud render (primary) ──────────────────────────────────────
    if USE_SHOTSTACK:
        print("[VideoBuilder] Renderer 1/5: Shotstack (primary)...")
        try:
            import sys
            sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
            from shotstack_renderer import render_with_shotstack
            result = render_with_shotstack(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            video_path = result[0] if isinstance(result, tuple) else result
            if video_path and os.path.exists(video_path):
                print(f"[VideoBuilder] Shotstack succeeded: {os.path.basename(video_path)}")
                return video_path
            print("[VideoBuilder] Shotstack returned no video — trying IONOS")
        except Exception as e:
            print(f"[VideoBuilder] Shotstack error: {e} — trying IONOS")

    # ── IONOS VPS render (fallback 1) ─────────────────────────────────────────
    if USE_IONOS:
        print("[VideoBuilder] Renderer 2/5: IONOS VPS (fallback)...")
        try:
            from modules.ionos_renderer import render_with_ionos
            result = render_with_ionos(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            video_path = result[0] if isinstance(result, tuple) else result
            if video_path and os.path.exists(video_path):
                print(f"[VideoBuilder] IONOS succeeded: {os.path.basename(video_path)}")
                return video_path
            print("[VideoBuilder] IONOS returned no video — trying Colab")
        except Exception as e:
            print(f"[VideoBuilder] IONOS error: {e} — trying Colab")

    # ── Colab render (fallback 2) ─────────────────────────────────────────────
    _colab_folder = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "")
    if _colab_folder:
        print("[VideoBuilder] Renderer 3/5: Colab (fallback)...")
        try:
            from modules.colab_renderer import render_with_colab
            result = render_with_colab(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            video_path = result[0] if isinstance(result, tuple) else result
            if video_path and os.path.exists(video_path):
                print(f"[VideoBuilder] Colab succeeded: {os.path.basename(video_path)}")
                return video_path
            print("[VideoBuilder] Colab returned no video — trying GitHub Actions")
        except Exception as e:
            print(f"[VideoBuilder] Colab error: {e} — trying GitHub Actions")

    # ── Railway render (fallback 3) ───────────────────────────────────────────
    if USE_RAILWAY:
        print("[VideoBuilder] Renderer 4/5: Railway (fallback)...")
        try:
            from modules.railway_renderer import render_with_railway
            result = render_with_railway(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            video_path = result[0] if isinstance(result, tuple) else result
            if video_path and os.path.exists(video_path):
                print(f"[VideoBuilder] Railway succeeded: {os.path.basename(video_path)}")
                return video_path
            print("[VideoBuilder] Railway returned no video — trying GitHub Actions")
        except Exception as e:
            print(f"[VideoBuilder] Railway error: {e} — trying GitHub Actions")

    # ── GitHub Actions render (fallback 3) ────────────────────────────────────
    if USE_GITHUB:
        print("[VideoBuilder] Renderer 5/5: GitHub Actions (fallback)...")
        try:
            from modules.github_renderer import render_with_github_actions
            result = render_with_github_actions(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            video_path = result[0] if isinstance(result, tuple) else result
            if video_path and os.path.exists(video_path):
                print(f"[VideoBuilder] GitHub Actions succeeded: {os.path.basename(video_path)}")
                return video_path
            print("[VideoBuilder] GitHub Actions failed — falling back to local render")
        except Exception as e:
            print(f"[VideoBuilder] GitHub Actions error: {e} — falling back to local render")

    # ── Shotstack cloud render ────────────────────────────────────────────────
    if USE_SHOTSTACK:
        print("[VideoBuilder] USE_SHOTSTACK=true — sending to Shotstack...")
        try:
            import sys
            sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
            from shotstack_renderer import render_with_shotstack
            result = render_with_shotstack(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number
            )
            if result:
                return result
            print("[VideoBuilder] Shotstack failed — falling back to local render")
        except Exception as e:
            print(f"[VideoBuilder] Shotstack error: {e} — falling back to local render")

    # ── Modal cloud render ────────────────────────────────────────────────────
    if USE_MODAL:
        print("[VideoBuilder] USE_MODAL=true — sending to Modal cloud...")
        try:
            from modules.modal_renderer import render_on_modal
            settings = {
                "fast_mode":     FAST_MODE,
                "encode_preset": ENCODE_PRESET,
                "crf":           ENCODE_CRF,
                "width":         1280,   # Modal renders at 720p to save cost
                "height":        720,
                "fps":           FPS,
            }
            return render_on_modal(
                scenes, image_paths, audio_paths, music_path,
                run_id, manhwa, chapter_number, settings
            )
        except Exception as e:
            print(f"[VideoBuilder] Modal failed: {e} — falling back to local render")

    # ── Local render (last resort) ────────────────────────────────────────────
    print("[VideoBuilder] Local ffmpeg (last resort)...")
    all_clips = []

    # Disclaimer card first
    disclaimer = _build_disclaimer_card(run_id, duration=8)
    if disclaimer:
        all_clips.append(disclaimer)

    # Build scene clips in parallel
    import concurrent.futures

    scene_jobs = []
    for i, (scene, image_path, audio_path) in enumerate(zip(scenes, image_paths, audio_paths)):
        if not image_path or not os.path.exists(image_path):
            print(f"[VideoBuilder] Skipping scene {i} — no image.")
            continue
        if not audio_path or not os.path.exists(audio_path):
            print(f"[VideoBuilder] Skipping scene {i} — no audio.")
            continue
        narration = scene.get("narration", "") if isinstance(scene, dict) else ""
        duration  = get_audio_duration(audio_path)
        scene_jobs.append((i, image_path, audio_path, narration, duration))

    def _build_job(args):
        i, image_path, audio_path, narration, duration = args
        print(f"[VideoBuilder] Scene {i+1}: {duration:.1f}s")
        return i, _build_scene_video(image_path, audio_path, narration, i, run_id, duration)

    scene_results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=PARALLEL_SCENES) as ex:
        futures = {ex.submit(_build_job, job): job[0] for job in scene_jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                i, clip = future.result()
                if clip:
                    scene_results[i] = clip
            except Exception as e:
                print(f"[VideoBuilder] Scene failed: {e}")

    # Preserve order
    for i, _, _, _, _ in scene_jobs:
        if i in scene_results:
            all_clips.append(scene_results[i])

    if not all_clips:
        print("[VideoBuilder] No clips to assemble.")
        return None

    print(f"[VideoBuilder] Concatenating {len(all_clips)} clips (1 disclaimer + {len(all_clips)-1} scenes)...")
    combined = _concatenate_scenes(all_clips, run_id)
    if not combined:
        return None

    if music_path and os.path.exists(music_path):
        print("[VideoBuilder] Adding background music...")
        final = _add_music(combined, music_path, run_id)
    else:
        final_path = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")
        os.rename(combined, final_path)
        final = final_path

    # Cleanup scene clips
    for clip in all_clips:
        if os.path.exists(clip):
            os.remove(clip)

    print(f"[VideoBuilder] ✅ Final video: {final}")
    return final
