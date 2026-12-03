import os, re, sys, json, argparse, glob
import numpy as np
from PIL import Image
from moviepy import (
    ImageClip, AudioFileClip, concatenate_videoclips, CompositeAudioClip,
    concatenate_audioclips,
)

CANVAS_W = 1920
CANVAS_H = 1080
FPS      = 24   # lower than 30 — faster encode, same quality for slideshow


def is_story_panel(path):
    if os.path.getsize(path) / 1024 < 30:
        return False
    try:
        with Image.open(path) as img:
            w, h = img.size
            if w < 150 or h < 150:
                return False
    except Exception:
        pass
    return True


def scale_and_pad(image_path, width=CANVAS_W, height=CANVAS_H):
    """
    Scale image to fit within (width x height) maintaining aspect ratio,
    centre on a black background. Returns a numpy uint8 array (H, W, 3).
    """
    with Image.open(image_path).convert("RGB") as img:
        img.thumbnail((width, height), Image.LANCZOS)
        canvas = Image.new("RGB", (width, height), (0, 0, 0))
        x = (width  - img.width)  // 2
        y = (height - img.height) // 2
        canvas.paste(img, (x, y))
        return np.array(canvas)


def build_scene(panel_path, audio_path, narration=""):
    """
    Build a MoviePy clip for one scene:
      - scale_and_pad the panel onto a 1920x1080 black canvas
      - set duration to match audio length
      - attach AudioFileClip
    Returns a VideoClip with audio, or None on failure.
    """
    try:
        audio    = AudioFileClip(audio_path)
        duration = audio.duration
        frame    = scale_and_pad(panel_path)
        clip     = ImageClip(frame, duration=duration).with_fps(FPS)
        clip     = clip.with_audio(audio)
        return clip
    except Exception as e:
        print(f"    build_scene error: {e}")
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run_id",  required=True)
    parser.add_argument("--manhwa",  required=True)
    parser.add_argument("--chapter", required=True)
    parser.add_argument(
        "--vault",
        default="/mnt/vault",
        help="Path where the Pi vault is mounted (default: /mnt/vault)",
    )
    args = parser.parse_args()

    vault_path  = os.path.join(args.vault, "youtube_project")
    assets_dir  = os.path.join(vault_path, "assets")
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", args.manhwa)
    ch          = int(args.chapter)

    panel_dir  = os.path.join(assets_dir, "panels", manhwa_safe, f"ch{ch:03d}")
    audio_dir  = os.path.join(assets_dir, "audio",  manhwa_safe, f"ch{ch:03d}")
    music_dir  = os.path.join(assets_dir, "music")
    output_dir = os.path.join(assets_dir, "output", manhwa_safe, f"ch{ch:03d}")

    os.makedirs(output_dir, exist_ok=True)

    print(f"Vault:      {vault_path}")
    print(f"Panels:     {panel_dir}")
    print(f"Audio:      {audio_dir}")
    print(f"Output:     {output_dir}")

    if not os.path.isdir(panel_dir):
        print(f"Panel dir not found: {panel_dir}")
        sys.exit(1)

    panels = sorted([
        os.path.join(panel_dir, f)
        for f in os.listdir(panel_dir)
        if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    ])
    panels = [p for p in panels if is_story_panel(p)]
    print(f"Found {len(panels)} story panels")

    if not os.path.isdir(audio_dir):
        print(f"Audio dir not found: {audio_dir}")
        sys.exit(1)

    audio_files = sorted([
        os.path.join(audio_dir, f)
        for f in os.listdir(audio_dir)
        if f.endswith(".wav") and os.path.getsize(os.path.join(audio_dir, f)) > 10000
    ])
    print(f"Found {len(audio_files)} audio files")
    if not audio_files:
        print("No audio files")
        sys.exit(1)
    if len(panels) < len(audio_files):
        print(f"Not enough panels for audio scenes: {len(panels)} panels, {len(audio_files)} audio files")
        sys.exit(1)

    narration_file = os.path.join(output_dir, "narrations.json")
    narrations     = json.load(open(narration_file)) if os.path.exists(narration_file) else {}

    # Build scene clips
    clips = []
    for i, audio_path in enumerate(audio_files):
        panel_path = panels[i % len(panels)] if panels else None
        if not panel_path:
            continue
        narration = narrations.get(str(i), "")
        print(f"  Scene {i+1}/{len(audio_files)}: {os.path.basename(panel_path)}...")
        clip = build_scene(panel_path, audio_path, narration)
        if clip:
            clips.append(clip)
            print("    OK")
        else:
            print("    FAILED — skipping")

    if not clips:
        print("No scenes rendered")
        sys.exit(1)

    # Concatenate
    print(f"Concatenating {len(clips)} scenes...")
    final_clip = concatenate_videoclips(clips, method="compose")

    # Mix in background music at 10% volume
    music_files = glob.glob(os.path.join(music_dir, "*.mp3"))
    if music_files:
        try:
            music = AudioFileClip(music_files[0]).with_volume_scaled(0.10)
            if music.duration < final_clip.duration:
                loops = int(final_clip.duration / music.duration) + 1
                music = concatenate_audioclips([music] * loops)
            music      = music.with_end(final_clip.duration)
            mixed      = CompositeAudioClip([final_clip.audio, music])
            final_clip = final_clip.with_audio(mixed)
            print(f"Music mixed: {os.path.basename(music_files[0])}")
        except Exception as e:
            print(f"Music mix failed ({e}) — continuing without music")

    final_path = os.path.join(output_dir, f"{args.run_id}_final.mp4")
    print(f"Writing {final_path}...")
    final_clip.write_videofile(
        final_path,
        fps=FPS,
        codec="libx264",
        audio_codec="aac",
        preset="ultrafast",
        ffmpeg_params=["-crf", "28"],
        logger=None,
    )

    mb = os.path.getsize(final_path) / (1024 * 1024)
    print(f"Done: {final_path} ({mb:.1f} MB)")


if __name__ == "__main__":
    main()
