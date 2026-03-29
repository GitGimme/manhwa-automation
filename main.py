"""
main.py — Manhwa YouTube Automation Pipeline

Pipeline per chapter:
  1. Organize   — scan/migrate audio files, show dashboard
  2. Panels     — fetch panels from MangaDex
  3. Scripts    — generate narration scripts via Claude/Groq
  4. Audio      — generate TTS via Groq Orpheus
  5. Video      — render via GitHub Actions (segmented, ≤15 min each)
  6. Thumbnail  — generate via Claude vision
  7. Upload     — Step A: segments (scheduled private)
                  Step B: full video (immediate public + playlist)
  8. Shorts     — Step C: energy-based clips (public YouTube Shorts)
                  Step D: same clips uploaded to TikTok
  9. Advance    — move to next chapter

Runs one chapter at a time, start to finish.
Restarts cleanly from any step if interrupted.

Flags:
  --dry-run   Print the plan for the current chapter without executing.
"""

import os
import sys
import uuid
import math
import subprocess
import argparse
from datetime import datetime

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env"))

# ── Module imports ────────────────────────────────────────────────────────────
from modules.paths           import (
    chapter_audio_dir, chapter_panels_dir, chapter_output_dir,
    chapter_final_video, ensure_chapter_dirs, safe_name,
    MUSIC_DIR, THUMB_DIR, DEVICE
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
from modules.panel_fetcher      import fetch_chapter_panels as fetch_panels
from modules.chapter_summarizer import generate_chapter_script
from modules.voice_generator    import generate_all_scene_audio, get_audio_duration
from modules.music_fetcher      import fetch_music
from modules.github_renderer    import render_with_github_actions, split_scenes_into_segments
USE_RAILWAY = os.getenv("USE_RAILWAY", "false").lower() == "true"
USE_COLAB   = bool(os.getenv("GOOGLE_DRIVE_FOLDER_ID", ""))
from modules.youtube_uploader   import (
    upload_longform, upload_short, set_thumbnail,
    upload_segment, upload_full_video,
    cut_energy_clips, upload_short_clip,
    get_next_schedule_slots,
)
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
MAX_SHORTS      = 10    # max shorts per chapter
SHORTS_PER_SEG  = 2     # shorts cut per segment (energy-based)


# ── Helpers ───────────────────────────────────────────────────────────────────

def step(n, label):
    print(f"\n{'─'*60}")
    print(f"  STEP {n}: {label}")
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
    """Legacy: cut video into fixed-interval 30s clips for Shorts."""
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


# ── Dry-run plan printer ──────────────────────────────────────────────────────

def _print_dry_run_plan(manhwa, chapter):
    """Print what the pipeline would do for this chapter, without executing."""
    title   = manhwa["title"]
    session = get_or_create_session(title, chapter)
    state   = session.get("state", "pending")

    STATES = ["pending", "panels", "translated", "scripts", "audio", "video", "uploaded", "done"]
    state_idx = STATES.index(state) if state in STATES else 0

    print(f"\n{'═'*60}")
    print(f"  DRY RUN PLAN")
    print(f"{'═'*60}")
    print(f"\n  Manhwa  : {title}")
    print(f"  Chapter : {chapter}")
    print(f"  State   : {state}")
    print(f"\n  Steps:")

    plan = [
        (0, "1. Fetch panels from MangaDex"),
        (1, "2. Generate narration scripts"),
        (2, "3. Generate TTS audio"),
        (3, "4. Render video via GitHub Actions (≤15 min segments)"),
        (4, "5. Upload segments (scheduled, private) + full video (public)"),
        (5, "6. Cut & upload Shorts (energy-based) + TikTok"),
    ]
    for threshold, label in plan:
        marker = "  DONE    " if state_idx > threshold else "  PENDING "
        print(f"    [{marker}] {label}")

    # Show segment plan if audio already exists
    audio_paths = get_chapter_audio_files(title, chapter)
    if audio_paths:
        dummy_scenes = [{} for _ in audio_paths]
        dummy_images = [None for _ in audio_paths]
        segments = split_scenes_into_segments(dummy_scenes, dummy_images, audio_paths)
        slots    = get_next_schedule_slots(len(segments))

        total_dur = sum(s["duration"] for s in segments)
        print(f"\n  Segment plan  ({len(segments)} segments, "
              f"{total_dur:.0f}s / {total_dur/60:.1f} min total):")
        for i, (seg, slot) in enumerate(zip(segments, slots)):
            print(f"    Seg {i+1}: {len(seg['scenes'])} scenes, "
                  f"{seg['duration']:.0f}s ({seg['duration']/60:.1f} min)"
                  f"  →  scheduled {slot.strftime('%Y-%m-%d %H:%M UTC')}")

        total_shorts = min(len(segments) * SHORTS_PER_SEG, MAX_SHORTS)
        print(f"\n  Shorts: {total_shorts} clips "
              f"({SHORTS_PER_SEG} per segment, max {MAX_SHORTS})")
    else:
        print(f"\n  (Audio not yet generated — segment plan unavailable)")

    print(f"\n{'═'*60}")
    print(f"  Run without --dry-run to execute")
    print(f"{'═'*60}\n")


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

    import socket as _socket
    print(f"\n{'═'*60}")
    print(f"  {title} — Chapter {chapter}")
    print(f"  Run ID: {run_id} | State: {state}")
    print(f"  Device: {DEVICE} ({_socket.gethostname()})")
    print(f"{'═'*60}")

    ensure_chapter_dirs(title, chapter)

    # ── STEP 2: Panels ────────────────────────────────────────────────────────
    step(2, "Fetching panels")
    panel_dir = chapter_panels_dir(title, chapter)
    panels    = []

    def _validate_panels(paths):
        """Filter out junk files: too small (<30 KB) or sub-thumbnail dimensions."""
        good, bad = [], []
        for p in paths:
            try:
                if os.path.getsize(p) / 1024 < 30:
                    bad.append((p, "< 30 KB"))
                    continue
                from PIL import Image
                with Image.open(p) as img:
                    w, h = img.size
                if w < 150 or h < 150:
                    bad.append((p, f"{w}x{h} too small"))
                    continue
            except Exception:
                pass   # unreadable file — keep it, let ffmpeg decide
            good.append(p)
        if bad:
            print(f"  Filtered {len(bad)} junk panel(s):")
            for p, reason in bad:
                print(f"    {os.path.basename(p)} — {reason}")
        return good


    if session_at_or_past(session, "panels"):
        # Load all images from panel dir; prefer translated (_en.png) files
        all_imgs = sorted([
            os.path.join(panel_dir, f)
            for f in os.listdir(panel_dir)
            if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        ]) if os.path.isdir(panel_dir) else []

        # Prefer _en.png versions when they exist (translated cache)
        en_files  = [p for p in all_imgs if p.endswith("_en.png")]
        raw_files = [p for p in all_imgs if not p.endswith("_en.png")]
        panels = _validate_panels(en_files if en_files else raw_files)
        print(f"  {len(panels)}/{len(all_imgs)} panels valid (cached)")
        if not panels:
            print(f"  Panels missing — resetting session to re-fetch")
            session = update_session(title, chapter, state="pending",
                                     scenes=0, segments=[], shorts=[],
                                     video_path=None, full_video_path=None,
                                     youtube_url=None, full_video_url=None)

    if not session_at_or_past(session, "panels"):
        panels, detected_lang = fetch_panels(manhwa, chapter)
        if not panels:
            print(f"  No panels found for Ch.{chapter}")
            return False
        panels = _validate_panels(panels)
        if not panels:
            print(f"  All fetched panels failed validation")
            return False
        # Advance directly to "translated" — fetch_panels handles translation
        update_session(title, chapter,
                       panel_language=detected_lang,
                       panels_translated=(detected_lang == "en"),
                       translation_completed_at=datetime.now().isoformat())
        session = advance_state(title, chapter, "translated")
        print(f"  {len(panels)} panels fetched and translated [{detected_lang}]")
    elif not session_at_or_past(session, "translated"):
        # Raw panels exist but translation not done — run now
        print(f"  Running translation on cached raw panels...")
        detected_lang = session.get("panel_language", "en")
        if not detected_lang:
            detected_lang = "en"
        if detected_lang != "en":
            from modules.bubble_translator import translate_panels, split_tall_panels
            panels = translate_panels(panels, detected_lang)
            panels = split_tall_panels(panels)
            panels = _validate_panels(panels)
        update_session(title, chapter,
                       panels_translated=True,
                       translation_completed_at=datetime.now().isoformat())
        session = advance_state(title, chapter, "translated")
        print(f"  {len(panels)} panels translated [{detected_lang}]")

    # ── STEP 3: Scripts ───────────────────────────────────────────────────────
    step(3, "Generating narration scripts")
    scenes = []

    if session_at_or_past(session, "scripts"):
        import json
        narr_path = os.path.join(chapter_output_dir(title, chapter), "narrations.json")
        if os.path.exists(narr_path):
            narr_data = json.load(open(narr_path))
            scenes    = [{"panel_path": panels[i] if i < len(panels) else panels[-1],
                          "narration":  narr_data.get(str(i), ""),
                          "description": ""}
                         for i in range(len(narr_data))]
            print(f"  {len(scenes)} scenes loaded from cache")
        else:
            print(f"  No cached scripts — regenerating")
            session["state"] = "translated"

    if not session_at_or_past(session, "scripts"):
        scenes = generate_chapter_script(manhwa, chapter, panels)
        if not scenes:
            print(f"  Script generation failed")
            return False
        import json
        os.makedirs(chapter_output_dir(title, chapter), exist_ok=True)
        narr_path = os.path.join(chapter_output_dir(title, chapter), "narrations.json")
        with open(narr_path, "w") as f:
            json.dump({str(i): s.get("narration","") for i,s in enumerate(scenes)}, f)
        session = advance_state(title, chapter, "scripts")
        session = update_session(title, chapter, scenes=len(scenes))
        print(f"  {len(scenes)} scenes generated")

    # ── STEP 4: Audio ─────────────────────────────────────────────────────────
    step(4, "Generating audio")
    audio_dir   = chapter_audio_dir(title, chapter)
    audio_paths = get_chapter_audio_files(title, chapter)

    if session_at_or_past(session, "audio") and len(audio_paths) >= len(scenes):
        print(f"  {len(audio_paths)} audio files already exist")
    else:
        for i, scene in enumerate(scenes):
            dest = os.path.join(audio_dir, f"scene_{i:02d}.wav")
            if os.path.exists(dest) and os.path.getsize(dest) > 10000:
                print(f"  Scene {i+1}/{len(scenes)} already exists")
                continue
            print(f"  Scene {i+1}/{len(scenes)}...", end=" ", flush=True)
            result = generate_all_scene_audio([scene], run_id, title, chapter)
            if result and result[0]:
                import shutil
                if result[0] != dest:
                    shutil.move(result[0], dest)
                print("OK")
            else:
                print("FAILED")

        audio_paths = get_chapter_audio_files(title, chapter)
        if not audio_paths:
            print(f"  No audio generated")
            return False

        session = advance_state(title, chapter, "audio")
        print(f"  {len(audio_paths)} audio files ready")

    # Calculate total duration
    total_secs = sum(get_audio_duration(p) for p in audio_paths)
    mins, secs = int(total_secs//60), int(total_secs%60)
    print(f"  Total audio: {mins}m {secs}s")

    # ── STEP 4b: Subtitles (Groq Whisper) ────────────────────────────────────
    step("4b", "Generating subtitles")
    srt_files = []
    try:
        from modules.subtitle_generator import generate_subtitles_for_chapter
        srt_results = generate_subtitles_for_chapter(
            audio_paths, run_id, chapter_output_dir(title, chapter)
        )
        srt_files = [r for _, r in srt_results if r]
        print(f"  {len(srt_files)}/{len(audio_paths)} SRT files generated")
    except Exception as e:
        print(f"  Subtitle generation failed: {e} — continuing")

    # ── STEP 4c: Music ────────────────────────────────────────────────────────
    music_path = session.get("music_path")
    if not music_path or not os.path.exists(music_path or ""):
        chapter_summary = " ".join(
            s.get("narration","")[:80] for s in scenes[:3]
        )
        music_path = fetch_music(title, chapter_summary, run_id)
        if music_path:
            update_session(title, chapter, music_path=music_path)

    # ── STEP 5: Render + upload segments one at a time ────────────────────────
    # Auto-enable IONOS renderer when running on the VPS
    USE_IONOS = (DEVICE == "ionos") or (os.getenv("USE_IONOS", "false").lower() == "true")
    step(5, "Rendering and uploading 15-min segments (one at a time)")

    # Align lists
    n = min(len(panels), len(audio_paths), len(scenes))
    panels_n      = panels[:n]
    audio_paths_n = audio_paths[:n]
    scenes_n      = scenes[:n]

    # Story filter
    from modules.story_filter import is_story_panel as _is_story
    image_paths_f, audio_paths_f, scenes_f = [], [], []
    story_skipped = []
    for i, (img, aud, sc) in enumerate(zip(panels_n, audio_paths_n, scenes_n)):
        ok, reason = _is_story(img, panel_index=i)
        if ok:
            image_paths_f.append(img)
            audio_paths_f.append(aud)
            scenes_f.append(sc)
        else:
            story_skipped.append((os.path.basename(img), reason))
    if story_skipped:
        print(f"  Story filter: skipped {len(story_skipped)} non-story panel(s)")
    print(f"  {len(image_paths_f)} story panels ready for rendering")

    # Split into ≤15-min segments
    raw_segments = split_scenes_into_segments(scenes_f, image_paths_f, audio_paths_f)
    total_segs   = len(raw_segments)
    print(f"  {total_segs} segment(s) to render")

    # Load or init persisted segment data
    seg_data = session.get("segments") or []
    if len(seg_data) != total_segs:
        seg_data = [
            {
                "index":          i,
                "start_scene":    seg["scene_indices"][0] if seg["scene_indices"] else 0,
                "end_scene":      seg["scene_indices"][-1] if seg["scene_indices"] else 0,
                "duration":       seg["duration"],
                "video_path":     None,
                "status":         "pending",
                "youtube_url":    None,
                "scheduled_time": None,
            }
            for i, seg in enumerate(raw_segments)
        ]
        update_session(title, chapter, segments=seg_data)

    # Schedule slots for all segments (private scheduled upload)
    slots = get_next_schedule_slots(total_segs)

    # Accumulators for shorts uploaded across all segments
    shorts_data    = session.get("shorts", [])
    existing_paths = {s.get("path") for s in shorts_data if s.get("path")}
    total_shorts   = len(existing_paths)
    out_dir        = chapter_output_dir(title, chapter)
    new_shorts     = []

    render_segments = []   # populated below for concatenation

    for seg_idx, seg in enumerate(raw_segments):
        sd = seg_data[seg_idx]
        seg_run_id = f"{run_id}_s{seg_idx:02d}"

        # ── 5a: Render this segment ──────────────────────────────────────────
        seg_video = sd.get("video_path")
        if seg_video and is_valid_video(seg_video):
            print(f"\n  Segment {seg_idx+1}/{total_segs}: already rendered — "
                  f"{os.path.basename(seg_video)}")
        else:
            print(f"\n  Segment {seg_idx+1}/{total_segs}: rendering "
                  f"({seg['duration']/60:.1f} min, "
                  f"{len(seg['scenes'])} scenes)...")

            from modules.video_builder import build_video
            seg_video = build_video(
                scenes=seg["scenes"],
                image_paths=seg["image_paths"],
                audio_paths=seg["audio_paths"],
                music_path=music_path,
                run_id=seg_run_id,
                manhwa=manhwa,
                chapter_number=chapter,
            )

            if not seg_video or not is_valid_video(seg_video):
                print(f"  Segment {seg_idx+1} render failed — skipping")
                sd["status"] = "failed"
                update_session(title, chapter, segments=seg_data)
                continue

            sd["video_path"] = seg_video
            sd["status"]     = "done"
            update_session(title, chapter, segments=seg_data)
            mb = os.path.getsize(seg_video) / (1024 * 1024)
            print(f"  Segment {seg_idx+1} rendered: {mb:.1f} MB")

        render_segments.append({
            "index":         seg_idx,
            "video_path":    seg_video,
            "duration":      seg["duration"],
            "scenes":        seg["scenes"],
            "audio_paths":   seg["audio_paths"],
            "scene_indices": seg["scene_indices"],
            "status":        sd["status"],
        })

        # ── 5b: Upload this segment to YouTube (scheduled private) ───────────
        if not sd.get("youtube_url"):
            slot      = slots[seg_idx] if seg_idx < len(slots) else None
            narration = seg["scenes"][0].get("narration", "") if seg["scenes"] else ""
            seg_url, seg_vid_id, actual_slot = upload_segment(
                seg_video, manhwa, chapter,
                part_num=seg_idx + 1,
                total_parts=total_segs,
                scheduled_time=slot,
                narration=narration,
            )
            if seg_url:
                sd["youtube_url"]    = seg_url
                sd["scheduled_time"] = actual_slot.isoformat() if actual_slot else None
                update_session(title, chapter, segments=seg_data)
                print(f"  Segment {seg_idx+1} uploaded → {seg_url}")
        else:
            print(f"  Segment {seg_idx+1} already uploaded → {sd['youtube_url']}")

        # ── 5c: Cut and upload Shorts from this segment ──────────────────────
        if UPLOAD_SHORTS and total_shorts < MAX_SHORTS:
            n_clips = min(SHORTS_PER_SEG, MAX_SHORTS - total_shorts)
            clips   = cut_energy_clips(
                seg_video,
                seg["audio_paths"],
                out_dir, run_id,
                segment_idx=seg_idx,
                n_clips=n_clips,
                clip_duration=CLIP_DURATION,
            )
            seg_narration = (
                seg["scenes"][0].get("narration", "") if seg["scenes"] else ""
            )
            for clip_path in clips:
                if total_shorts >= MAX_SHORTS:
                    break
                if clip_path in existing_paths:
                    continue
                print(f"  Short {total_shorts+1}/{MAX_SHORTS}...", end=" ", flush=True)
                short_url, _ = upload_short_clip(
                    clip_path, manhwa, chapter,
                    narration=seg_narration,
                    short_index=total_shorts + 1,
                )
                short_url = short_url or ""
                print("OK" if short_url else "FAILED")

                tiktok_url = None
                if UPLOAD_TIKTOK:
                    from modules.tiktok_uploader import upload_clip
                    ok = upload_clip(
                        clip_path, manhwa, chapter,
                        total_shorts + 1, MAX_SHORTS
                    )
                    if ok:
                        tiktok_url = "uploaded"

                new_shorts.append({
                    "path":        clip_path,
                    "youtube_url": short_url or None,
                    "tiktok_url":  tiktok_url,
                })
                total_shorts    += 1
                existing_paths.add(clip_path)

    # Persist shorts
    if new_shorts:
        shorts_data.extend(new_shorts)
        shorts_urls = [s["youtube_url"] for s in shorts_data if s.get("youtube_url")]
        update_session(title, chapter, shorts=shorts_data, shorts_urls=shorts_urls)
        print(f"\n  {len(new_shorts)} new Shorts uploaded ({total_shorts} total)")

    # ── STEP 6: Thumbnail ─────────────────────────────────────────────────────
    step(6, "Generating thumbnail")
    thumb_path = session.get("thumbnail_path")

    if thumb_path and os.path.exists(thumb_path):
        print(f"  Thumbnail exists")
    else:
        try:
            from modules.thumbnail_generator import generate_thumbnail
            ch_range   = f"Ch.{chapter}"
            thumb_path = generate_thumbnail(panels, scenes_f, title, ch_range, run_id)
            if thumb_path:
                update_session(title, chapter, thumbnail_path=thumb_path)
                print(f"  Thumbnail: {os.path.basename(thumb_path)}")
        except Exception as e:
            print(f"  Thumbnail failed: {e} — skipping")

    # ── STEP 7: Concatenate segments → upload full video ──────────────────────
    step(7, "Concatenating segments and uploading full video")

    done_segs  = [rs for rs in render_segments if rs["status"] == "done"]
    video_path = session.get("full_video_path") or session.get("video_path")
    full_url   = session.get("full_video_url")

    if full_url:
        print(f"  Full video already uploaded: {full_url}")
    elif done_segs:
        # Concatenate if not already done
        if not is_valid_video(video_path):
            seg_videos = [rs["video_path"] for rs in done_segs if rs.get("video_path")]
            if len(seg_videos) == 1:
                video_path = seg_videos[0]
            elif len(seg_videos) > 1:
                concat_list = os.path.join(out_dir, f"{run_id}_concat.txt")
                concat_out  = os.path.join(out_dir, f"{run_id}_full.mp4")
                with open(concat_list, "w") as f:
                    for sv in seg_videos:
                        f.write(f"file '{sv}'\n")
                r = subprocess.run([
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "concat", "-safe", "0",
                    "-i", concat_list,
                    "-c", "copy", concat_out,
                ], capture_output=True, timeout=600)
                try:
                    os.unlink(concat_list)
                except Exception:
                    pass
                if r.returncode == 0 and is_valid_video(concat_out):
                    video_path = concat_out
                    mb = os.path.getsize(video_path) / (1024 * 1024)
                    print(f"  Concatenated: {mb:.1f} MB")
                else:
                    print(f"  Concat failed — uploading first segment only")
                    video_path = seg_videos[0]

            update_session(title, chapter,
                           video_path=video_path,
                           full_video_path=video_path)
            session = advance_state(title, chapter, "video")

        # Upload full video
        total_dur_mins = int(
            sum(s.get("duration", 0) for s in seg_data) / 60
        )
        full_url, full_vid_id = upload_full_video(
            video_path, manhwa, chapter,
            total_parts=total_segs,
            duration_mins=total_dur_mins,
            segments_info=seg_data,
        )
        if full_url:
            if thumb_path and full_vid_id:
                set_thumbnail(full_vid_id, thumb_path)
            update_session(title, chapter,
                           full_video_url=full_url,
                           youtube_url=full_url,
                           upload_completed_at=datetime.now().isoformat())
            session = advance_state(title, chapter, "uploaded")
            print(f"  Full video (public): {full_url}")
        else:
            print(f"  Full video upload failed")
    else:
        print(f"  No segments rendered — skipping full upload")

    # ── STEP 8: Vertical Shorts + TikTok queue ───────────────────────────────
    step(8, "Vertical Shorts + TikTok queue")
    session     = get_or_create_session(title, chapter)
    shorts_data = session.get("shorts", [])

    vertical_clips = []

    if USE_SHOTSTACK and scenes_f and image_paths_f and audio_paths_f:
        try:
            from shotstack_renderer import render_shorts_with_shotstack
            vertical_clips = render_shorts_with_shotstack(
                scenes       = scenes_f,
                image_paths  = image_paths_f,
                audio_paths  = audio_paths_f,
                run_id       = run_id,
                manhwa       = manhwa,
                chapter_number = chapter,
                srt_paths    = srt_files if srt_files else None,
            )
            print(f"  {len(vertical_clips)} vertical short(s) rendered")

            # Generate subtitles for each short if not already done
            if vertical_clips:
                try:
                    from modules.subtitle_generator import generate_srt
                    for i, clip in enumerate(vertical_clips):
                        srt_out = clip.replace(".mp4", ".srt")
                        if not os.path.exists(srt_out) and i < len(audio_paths_f):
                            generate_srt(audio_paths_f[i], srt_out)
                except Exception as e:
                    print(f"  Short subtitle error: {e}")

            # Upload each vertical short to YouTube Shorts
            for i, clip in enumerate(vertical_clips):
                narration = scenes_f[i].get("narration", "") if i < len(scenes_f) else ""
                print(f"  Uploading Short {i+1}/{len(vertical_clips)}...", end=" ", flush=True)
                try:
                    short_url, _ = upload_short_clip(
                        clip, manhwa, chapter,
                        narration=narration,
                        short_index=len(shorts_data) + i + 1,
                    )
                    shorts_data.append({
                        "path":        clip,
                        "youtube_url": short_url or None,
                        "tiktok_url":  None,
                    })
                    print("OK" if short_url else "FAILED")
                except Exception as e:
                    print(f"FAILED ({e})")

            update_session(title, chapter, shorts=shorts_data)

        except Exception as e:
            print(f"  Shotstack Shorts failed: {e}")

    # Add all vertical clips to TikTok queue
    if vertical_clips:
        from modules.tiktok_uploader import queue_clips_for_chapter
        queue_clips_for_chapter(vertical_clips, manhwa, chapter)

    # Final summary
    print(f"\n  ── Final Summary ──")
    print(f"  Manhwa  : {title} Ch.{chapter}")
    print(f"  Scenes  : {len(scenes_f)}")
    print(f"  Shorts  : {len(shorts_data)} total")
    print(f"  Vertical: {len(vertical_clips)} Shotstack portrait clip(s)")
    if srt_files:
        print(f"  Subtitles: {len(srt_files)} SRT file(s)")
    lang = session.get("panel_language", "en")
    if lang and lang != "en":
        print(f"  Translated from: {lang}")

    # ── STEP 9: Advance tracker ───────────────────────────────────────────────
    step(9, "Advancing chapter tracker")
    advance_chapter()
    session = advance_state(title, chapter, "done")
    print(f"  Ch.{chapter} complete — advanced to Ch.{chapter+1}")

    # Log run
    try:
        log_run({
            "manhwa":        title,
            "chapter":       chapter,
            "scenes":        len(scenes),
            "duration_mins": mins,
            "segments":      len(render_segments),
            "youtube_url":   session.get("full_video_url") or session.get("youtube_url"),
            "shorts_count":  len(session.get("shorts", [])),
        })
    except Exception:
        pass

    return True


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Manhwa YouTube Automation Pipeline"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print the plan for the current chapter without executing",
    )
    args = parser.parse_args()

    print("\n" + "═"*60)
    print("  MANHWA AUTOMATION PIPELINE")
    print("═"*60)

    # ── STEP 1: Organize audio files ──────────────────────────────────────────
    step(1, "Organizing audio files")
    organized = organize_audio(verbose=True)
    print(f"  Audio organized: {len(organized)} chapter(s) found")

    # ── Show dashboard ────────────────────────────────────────────────────────
    print_dashboard(MANHWA_QUEUE)

    # ── Get current chapter ───────────────────────────────────────────────────
    manhwa, chapter, _ = get_current_manhwa_and_chapter()
    print(f"  Working on: {manhwa['title']} Ch.{chapter}")

    # ── Dry run ───────────────────────────────────────────────────────────────
    if args.dry_run:
        _print_dry_run_plan(manhwa, chapter)
        return

    # ── Run pipeline ──────────────────────────────────────────────────────────
    success = run_chapter(manhwa, chapter)

    if success:
        print(f"\n{'═'*60}")
        print(f"  Pipeline complete for {manhwa['title']} Ch.{chapter}")
        print(f"{'═'*60}\n")
    else:
        print(f"\n{'═'*60}")
        print(f"  Pipeline failed for {manhwa['title']} Ch.{chapter}")
        print(f"  Check the logs above for details")
        print(f"{'═'*60}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
