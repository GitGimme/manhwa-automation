"""
main.py — Manhwa YouTube Automation Pipeline

Pipeline per chapter:
  1. Organize   — scan/migrate audio files, show dashboard
  2. Panels     — fetch panels from MangaDex
  3. Scripts    — generate narration scripts via Claude/Groq
  4. Audio      — generate TTS via Groq Orpheus
  5. Video      — render via GitHub Actions
  6. Thumbnail  — generate via Claude vision
  7. Upload     — upload to YouTube
  8. Shorts     — cut and upload clips
  9. Advance    — move to next chapter

Runs one chapter at a time, start to finish.
Restarts cleanly from any step if interrupted.
"""

import os
import sys
import uuid
import math
import subprocess

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env"))

# ── Module imports ────────────────────────────────────────────────────────────
from modules.paths           import (
    chapter_audio_dir, chapter_panels_dir, chapter_output_dir,
    chapter_final_video, ensure_chapter_dirs, safe_name,
    MUSIC_DIR, THUMB_DIR
)
from modules.session_manager import (
    get_or_create_session, update_session, advance_state,
    session_at_or_past, get_all_sessions, print_dashboard,
    get_chapter_audio_files, audio_complete
)
from modules.audio_organizer    import organize_audio
from modules.chapter_tracker    import (
    get_current_manhwa_and_chapter, advance_chapter, MANHWA_QUEUE
)
from modules.panel_fetcher      import fetch_panels
from modules.chapter_summarizer import generate_chapter_script
from modules.voice_generator    import generate_all_scene_audio, get_audio_duration
from modules.music_fetcher      import fetch_music
from modules.github_renderer    import render_with_github_actions
from modules.youtube_uploader   import upload_video, upload_thumbnail
from modules.run_logger         import log_run

try:
    from modules.character_tracker import load_registry
except ImportError:
    def load_registry(title): return {}

# ── Config ────────────────────────────────────────────────────────────────────
TARGET_MINUTES  = int(os.getenv("TARGET_MINUTES",  "15"))
UPLOAD_SHORTS   = os.getenv("UPLOAD_SHORTS",  "true").lower()  == "true"
UPLOAD_TIKTOK   = os.getenv("UPLOAD_TIKTOK",  "false").lower() == "true"
USE_GITHUB      = os.getenv("USE_GITHUB",     "false").lower() == "true"
USE_SHOTSTACK   = os.getenv("USE_SHOTSTACK",  "false").lower() == "true"
CLIP_DURATION   = int(os.getenv("CLIP_DURATION", "30"))


# ── Helpers ───────────────────────────────────────────────────────────────────

def step(n, label):
    print(f"\n{'─'*60}")
    print(f"  STEP {n}/9: {label}")
    print(f"{'─'*60}")


def get_video_duration(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=10
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def is_valid_video(path, min_mb=10, min_secs=60):
    if not path or not os.path.exists(path):
        return False
    if os.path.getsize(path) / (1024*1024) < min_mb:
        return False
    if get_video_duration(path) < min_secs:
        return False
    return True


def cut_clips(video_path, run_id, manhwa_title, chapter):
    """Cut video into 30s clips for Shorts."""
    from modules.paths import chapter_output_dir
    out_dir   = chapter_output_dir(manhwa_title, chapter)
    total_dur = get_video_duration(video_path)
    num_clips = math.ceil(total_dur / CLIP_DURATION)
    clips     = []

    for i in range(num_clips):
        start     = i * CLIP_DURATION
        clip_path = os.path.join(out_dir, f"{run_id}_clip_{i+1:03d}.mp4")
        if os.path.exists(clip_path) and os.path.getsize(clip_path) > 10000:
            clips.append(clip_path)
            continue
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", str(start), "-i", video_path,
            "-t", str(CLIP_DURATION),
            "-c", "copy", clip_path
        ], capture_output=True, timeout=120)
        if r.returncode == 0:
            clips.append(clip_path)

    print(f"  [Clipper] {len(clips)}/{num_clips} clips cut")
    return clips


# ── Main pipeline ─────────────────────────────────────────────────────────────

def run_chapter(manhwa, chapter):
    """
    Run the full pipeline for one chapter.
    Resumes from wherever it left off based on session state.
    """
    title   = manhwa["title"]
    session = get_or_create_session(title, chapter)
    run_id  = session["run_id"]
    state   = session["state"]

    print(f"\n{'═'*60}")
    print(f"  🎬  {title} — Chapter {chapter}")
    print(f"  Run ID: {run_id} | State: {state}")
    print(f"{'═'*60}")

    ensure_chapter_dirs(title, chapter)

    # ── STEP 2: Panels ────────────────────────────────────────────────────────
    step(2, "Fetching panels")
    panel_dir = chapter_panels_dir(title, chapter)
    panels    = []

    if session_at_or_past(session, "panels"):
        panels = sorted([
            os.path.join(panel_dir, f)
            for f in os.listdir(panel_dir)
            if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        ]) if os.path.isdir(panel_dir) else []
        print(f"  ⚡ {len(panels)} panels already fetched")
    else:
        panels = fetch_panels(manhwa, chapter)
        if not panels:
            print(f"  ❌ No panels found for Ch.{chapter}")
            return False
        session = advance_state(title, chapter, "panels")
        print(f"  ✅ {len(panels)} panels fetched")

    # ── STEP 3: Scripts ───────────────────────────────────────────────────────
    step(3, "Generating narration scripts")
    scenes = []

    if session_at_or_past(session, "scripts"):
        # Try to load from saved narrations
        import json
        narr_path = os.path.join(chapter_output_dir(title, chapter), "narrations.json")
        if os.path.exists(narr_path):
            narr_data = json.load(open(narr_path))
            scenes    = [{"panel_path": panels[i] if i < len(panels) else panels[-1],
                          "narration": narr_data.get(str(i), ""),
                          "description": ""}
                         for i in range(len(narr_data))]
            print(f"  ⚡ {len(scenes)} scenes loaded from cache")
        else:
            print(f"  ⚠️  No cached scripts — regenerating")
            session["state"] = "panels"

    if not session_at_or_past(session, "scripts"):
        scenes = generate_chapter_script(manhwa, chapter, panels)
        if not scenes:
            print(f"  ❌ Script generation failed")
            return False
        # Save narrations
        import json
        os.makedirs(chapter_output_dir(title, chapter), exist_ok=True)
        narr_path = os.path.join(chapter_output_dir(title, chapter), "narrations.json")
        with open(narr_path, "w") as f:
            json.dump({str(i): s.get("narration","") for i,s in enumerate(scenes)}, f)
        session = advance_state(title, chapter, "scripts")
        session = update_session(title, chapter, scenes=len(scenes))
        print(f"  ✅ {len(scenes)} scenes generated")

    # ── STEP 4: Audio ─────────────────────────────────────────────────────────
    step(4, "Generating audio")
    audio_dir   = chapter_audio_dir(title, chapter)
    audio_paths = get_chapter_audio_files(title, chapter)

    if session_at_or_past(session, "audio") and len(audio_paths) >= len(scenes):
        print(f"  ⚡ {len(audio_paths)} audio files already exist")
    else:
        # Generate missing scenes
        existing = {os.path.basename(p): p for p in audio_paths}
        for i, scene in enumerate(scenes):
            dest = os.path.join(audio_dir, f"scene_{i:02d}.wav")
            if os.path.exists(dest) and os.path.getsize(dest) > 10000:
                print(f"  ⚡ Scene {i+1}/{len(scenes)} already exists")
                continue
            print(f"  🔊 Scene {i+1}/{len(scenes)}...", end=" ", flush=True)
            result = generate_all_scene_audio(
                [scene], run_id, title, chapter
            )
            if result and result[0]:
                # Move to correct location
                import shutil
                if result[0] != dest:
                    shutil.move(result[0], dest)
                print(f"OK")
            else:
                print(f"FAILED")

        audio_paths = get_chapter_audio_files(title, chapter)
        if not audio_paths:
            print(f"  ❌ No audio generated")
            return False

        session = advance_state(title, chapter, "audio")
        print(f"  ✅ {len(audio_paths)} audio files ready")

    # Calculate total duration
    total_secs = sum(get_audio_duration(p) for p in audio_paths)
    mins, secs = int(total_secs//60), int(total_secs%60)
    print(f"  📊 Total audio: {mins}m {secs}s")

    # ── STEP 4b: Music ────────────────────────────────────────────────────────
    music_path = session.get("music_path")
    if not music_path or not os.path.exists(music_path or ""):
        chapter_summary = " ".join(
            s.get("narration","")[:80] for s in scenes[:3]
        )
        music_path = fetch_music(title, chapter_summary, run_id)
        if music_path:
            update_session(title, chapter, music_path=music_path)

    # ── STEP 5: Video ─────────────────────────────────────────────────────────
    step(5, "Rendering video (GitHub Actions)")

    video_path = session.get("video_path")

    if session_at_or_past(session, "video") and is_valid_video(video_path):
        print(f"  ⚡ Video already rendered: {os.path.basename(video_path)}")
    else:
        # Pair panels with audio scenes; trim to whichever list is shorter
        if len(panels) < len(audio_paths):
            print(f"  ⚠️  {len(panels)} panels < {len(audio_paths)} audio scenes — "
                  f"video will use first {len(panels)} scenes only")
            audio_paths = audio_paths[:len(panels)]
            scenes      = scenes[:len(panels)]
        image_paths = panels[:len(audio_paths)]

        video_path = render_with_github_actions(
            scenes=scenes,
            image_paths=image_paths,
            audio_paths=audio_paths,
            music_path=music_path,
            run_id=run_id,
            manhwa=manhwa,
            chapter_number=chapter
        )

        if not video_path or not is_valid_video(video_path):
            print(f"  ❌ Video render failed")
            return False

        update_session(title, chapter, video_path=video_path)
        session = advance_state(title, chapter, "video")
        mb = os.path.getsize(video_path) / (1024*1024)
        print(f"  ✅ Video ready: {mb:.1f}MB | {mins}m {secs}s")

    # ── STEP 6: Thumbnail ─────────────────────────────────────────────────────
    step(6, "Generating thumbnail")
    thumb_path = session.get("thumbnail_path")

    if thumb_path and os.path.exists(thumb_path):
        print(f"  ⚡ Thumbnail exists")
    else:
        try:
            from test_thumbnail import generate_thumbnail
            ch_range = f"Ch.{chapter}"
            thumb_path = generate_thumbnail(
                panels, scenes, title, ch_range, run_id
            )
            if thumb_path:
                update_session(title, chapter, thumbnail_path=thumb_path)
                print(f"  ✅ Thumbnail: {os.path.basename(thumb_path)}")
        except Exception as e:
            print(f"  ⚠️  Thumbnail failed: {e} — skipping")

    # ── STEP 7: Upload to YouTube ─────────────────────────────────────────────
    step(7, "Uploading to YouTube")
    youtube_url = session.get("youtube_url")

    if youtube_url:
        print(f"  ⚡ Already uploaded: {youtube_url}")
    else:
        ch_range    = f"Ch.{chapter}"
        description = (f"{title} Chapter {chapter} full recap. "
                       f"Covering all major story beats.\n\n"
                       f"#manhwa #anime #{title.replace(' ','')} #recap")
        tags = [title, "manhwa", "recap", "anime", "solo leveling",
                f"chapter {chapter}"]
        title_str = (f"He {scenes[0].get('narration','')[:40]}... "
                     f"— {title} Ch.{chapter} Full Recap"
                     if scenes else f"{title} Ch.{chapter} Full Recap")

        youtube_url = upload_video(
            video_path=video_path,
            title=title_str[:100],
            description=description,
            tags=tags,
            thumbnail_path=thumb_path
        )

        if youtube_url:
            update_session(title, chapter, youtube_url=youtube_url)
            session = advance_state(title, chapter, "uploaded")
            print(f"  ✅ Uploaded: {youtube_url}")
        else:
            print(f"  ❌ Upload failed")

    # ── STEP 8: Cut and upload Shorts ─────────────────────────────────────────
    step(8, "Cutting and uploading Shorts")
    shorts_urls = session.get("shorts_urls", [])

    if shorts_urls:
        print(f"  ⚡ {len(shorts_urls)} Shorts already uploaded")
    elif UPLOAD_SHORTS:
        clips = cut_clips(video_path, run_id, title, chapter)
        for i, clip in enumerate(clips[:10]):  # max 10 shorts
            print(f"  📱 Short {i+1}/{min(len(clips),10)}...", end=" ", flush=True)
            try:
                short_url = upload_video(
                    video_path=clip,
                    title=f"{title} Ch.{chapter} — Part {i+1} #Shorts",
                    description=f"#{title.replace(' ','')} #manhwa #shorts",
                    tags=[title, "shorts", "manhwa"],
                    is_short=True
                )
                if short_url:
                    shorts_urls.append(short_url)
                    print(f"OK")
                else:
                    print(f"FAILED")
            except Exception as e:
                print(f"ERROR: {e}")

        update_session(title, chapter, shorts_urls=shorts_urls)
        print(f"  ✅ {len(shorts_urls)} Shorts uploaded")

        # Optional TikTok upload of the same clips
        if UPLOAD_TIKTOK and clips:
            from modules.tiktok_uploader import upload_clip
            total = min(len(clips), 10)
            for i, clip in enumerate(clips[:total]):
                print(f"  🎵 TikTok {i+1}/{total}...", end=" ", flush=True)
                ok = upload_clip(clip, manhwa, chapter, i + 1, total)
                print("OK" if ok else "FAILED")

    # ── STEP 9: Advance tracker ───────────────────────────────────────────────
    step(9, "Advancing chapter tracker")
    advance_chapter()
    session = advance_state(title, chapter, "done")
    print(f"  ✅ Ch.{chapter} complete — advanced to Ch.{chapter+1}")

    # Log run
    try:
        log_run({
            "manhwa": title, "chapter": chapter,
            "scenes": len(scenes), "duration_mins": mins,
            "youtube_url": youtube_url,
            "shorts_count": len(shorts_urls),
        })
    except Exception:
        pass

    return True


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    print("\n" + "═"*60)
    print("  🤖  MANHWA AUTOMATION PIPELINE")
    print("═"*60)

    # ── STEP 1: Organize audio files ──────────────────────────────────────────
    step(1, "Organizing audio files")
    organized = organize_audio(verbose=True)
    print(f"  ✅ Audio organized: {len(organized)} chapter(s) found")

    # ── Show dashboard ────────────────────────────────────────────────────────
    print_dashboard(MANHWA_QUEUE)

    # ── Get current chapter ───────────────────────────────────────────────────
    manhwa, chapter, _ = get_current_manhwa_and_chapter()
    print(f"  📚 Working on: {manhwa['title']} Ch.{chapter}")

    # ── Run pipeline ──────────────────────────────────────────────────────────
    success = run_chapter(manhwa, chapter)

    if success:
        print(f"\n{'═'*60}")
        print(f"  ✅ Pipeline complete for {manhwa['title']} Ch.{chapter}")
        print(f"{'═'*60}\n")
    else:
        print(f"\n{'═'*60}")
        print(f"  ❌ Pipeline failed for {manhwa['title']} Ch.{chapter}")
        print(f"  Check the logs above for details")
        print(f"{'═'*60}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
