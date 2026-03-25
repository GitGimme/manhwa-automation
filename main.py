"""
main.py — Manhwa Recap Automation Pipeline

Flow:
1.  Load current manhwa + starting chapter
2.  Fetch panels + generate narration for chapters until ~60 min of content
3.  Generate narration audio (Kokoro -> pyttsx3)
4.  Fetch background music
5.  Build full ~1hr slideshow video
6.  Upload to YouTube long-form
7.  Cut into 30s clips
8.  Upload clips to YouTube Shorts + TikTok
9.  Advance chapter tracker (marks ALL covered chapters as done)
10. Log run to manhwa_log.xlsx

RESUME SYSTEM:
  If the pipeline is interrupted at any step, re-running main.py will detect
  the checkpoint and resume from where it left off — skipping already completed
  steps and reusing already generated files.
"""

import os
import sys
import math
import time
import uuid
import subprocess

# ── CONFIG ────────────────────────────────────────────────────────────────────
UPLOAD_LONGFORM  = True
UPLOAD_SHORTS    = True
UPLOAD_TIKTOK    = True
CLIP_DURATION    = 30
TARGET_MINUTES   = 60
MAX_CHAPTERS     = 10
TOTAL_STEPS      = 11

# ── Pi / Modal settings — set these in config/.env ───────────────────────────
# FAST_MODE=true        skip zoompan (recommended for Pi)
# USE_MODAL=true        render video on Modal cloud
# GROQ_TTS_UPGRADE=true if you have Groq Dev tier (no TPD limit)
# VAULT_ROOT=/home/staci/Desktop/vault
# ─────────────────────────────────────────────────────────────────────────────

sys.path.insert(0, os.path.dirname(__file__))

from modules.chapter_tracker    import get_current_manhwa_and_chapter, advance_chapter, get_full_state, MANHWA_QUEUE
from modules.chapter_summarizer import generate_chapter_script
from modules.panel_fetcher      import fetch_chapter_panels
from modules.voice_generator    import generate_all_scene_audio, get_audio_duration
from modules.music_fetcher      import fetch_music
from modules.video_builder      import build_video
from modules.youtube_uploader   import upload_longform, upload_short, set_thumbnail
from modules.tiktok_uploader    import upload_clip
from modules.run_logger         import log_run
from modules.checkpoint         import save as cp_save, load as cp_load, clear as cp_clear, \
                                        matches as cp_matches, completed_step, exists as cp_exists

# Thumbnail generator
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_thumbnail import pick_best_panel, analyze_panel, generate_thumbnail, build_output_path


def step(n, label):
    print(f"\n{'─'*60}")
    print(f"  STEP {n}/{TOTAL_STEPS}: {label}")
    print(f"{'─'*60}")


def cut_into_clips(video_path, run_id, clip_duration=30):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", video_path],
        capture_output=True, text=True
    )
    try:
        total_dur = float(result.stdout.strip())
    except Exception:
        print("[Clipper] Could not get video duration.")
        return []

    num_clips = math.ceil(total_dur / clip_duration)
    print(f"[Clipper] {total_dur/60:.1f} min → {num_clips} clips of {clip_duration}s")

    output_dir = os.path.dirname(video_path)
    clip_paths = []

    for i in range(num_clips):
        start     = i * clip_duration
        clip_path = os.path.join(output_dir, f"{run_id}_clip_{i+1:03d}.mp4")

        # Skip already cut clips
        if os.path.exists(clip_path) and os.path.getsize(clip_path) > 10000:
            print(f"  [{i+1:03d}] ✓ already exists")
            clip_paths.append(clip_path)
            continue

        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", str(start),
            "-i", video_path,
            "-t", str(clip_duration),
            "-c", "copy",          # stream copy — no re-encoding, very fast
            clip_path
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and os.path.exists(clip_path):
            clip_paths.append(clip_path)
        else:
            print(f"[Clipper] Failed clip {i+1}: {r.stderr[-200:]}")

    print(f"[Clipper] ✅ {len(clip_paths)}/{num_clips} clips ready.")
    return clip_paths


def _identify_audio_chapter(wav_path, groq_api_key, secs=20):
    """
    Transcribe first N seconds of a WAV file using Groq Whisper.
    Returns transcription text or None.
    """
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", wav_path, "-t", str(secs),
            "-q:a", "5", tmp_path
        ], capture_output=True)
        if r.returncode != 0:
            return None
        import groq as groq_lib
        client = groq_lib.Groq(api_key=groq_api_key)
        with open(tmp_path, "rb") as f:
            result = client.audio.transcriptions.create(
                model="whisper-large-v3-turbo",
                file=f,
                response_format="text"
            )
        return result.strip() if result else None
    except Exception as e:
        print(f"[Recovery] Transcription error: {e}")
        return None
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _parse_audio_filename(filename):
    """
    Parse a properly named audio file.
    Format: {manhwa_safe}_ch{NNN}_{run_id}_scene_{NN}.wav
    Example: solo_leveling_ch001_21a09ffe_scene_00.wav

    Returns (manhwa_safe, chapter, run_id, scene_index) or None.
    """
    import re
    name = os.path.splitext(filename)[0]
    # Try new format: manhwa_ch001_runid_scene_00
    m = re.match(r"^(.+)_ch(\d+)_([a-f0-9]+)_scene_(\d+)$", name)
    if m:
        return m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
    # Try old format: runid_scene_00
    m2 = re.match(r"^([a-f0-9]{8})_scene_(\d+)$", name)
    if m2:
        return None, None, m2.group(1), int(m2.group(2))
    return None


def _recover_assets(manhwa_title, chapter):
    """
    Smart asset recovery with naming convention support.

    New naming: {manhwa_safe}_ch{NNN}_{run_id}_scene_{NN}.wav
    Old naming: {run_id}_scene_{NN}.wav

    For old-format files: transcribes first scene via Groq Whisper
    to identify chapter, then renames all to new convention.
    """
    try:
        from modules.paths import AUDIO_DIR, OUTPUT_DIR, PANELS_DIR
    except ImportError:
        AUDIO_DIR  = os.path.join(os.path.dirname(__file__), "assets", "audio")
        OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "assets", "output")
        PANELS_DIR = os.path.join(os.path.dirname(__file__), "assets", "panels")

    MIN_VIDEO_MB    = 10
    MIN_VIDEO_SECS  = 300
    MIN_AUDIO_FILES = 5
    MIN_AUDIO_KB    = 10

    groq_api_key = ""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                if line.strip().startswith("GROQ_API_KEY="):
                    groq_api_key = line.strip().split("=", 1)[1].strip()
                    break

    manhwa_safe = manhwa_title.lower().replace(" ", "_").replace("'", "").replace(".", "")

    print("\n[Recovery] Scanning for existing assets...")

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

    def is_valid_video(path):
        if not path or not os.path.exists(path):
            return False, "file not found"
        size_mb = os.path.getsize(path) / (1024 * 1024)
        if size_mb < MIN_VIDEO_MB:
            return False, f"too small ({size_mb:.1f}MB < {MIN_VIDEO_MB}MB)"
        duration = get_video_duration(path)
        if duration < MIN_VIDEO_SECS:
            return False, f"too short ({duration:.0f}s < {MIN_VIDEO_SECS}s)"
        return True, f"{size_mb:.1f}MB, {duration/60:.1f}min"

    # Scan audio
    audio_files = []
    if os.path.isdir(AUDIO_DIR):
        for f in os.listdir(AUDIO_DIR):
            full = os.path.join(AUDIO_DIR, f)
            if f.endswith(".wav") and os.path.getsize(full) > MIN_AUDIO_KB * 1024:
                audio_files.append(full)
    audio_files = sorted(audio_files)

    # Scan videos and clips
    all_videos, all_clips = [], []
    if os.path.isdir(OUTPUT_DIR):
        for f in os.listdir(OUTPUT_DIR):
            full = os.path.join(OUTPUT_DIR, f)
            if f.endswith("_final.mp4"):
                all_videos.append(full)
            elif "_clip_" in f and f.endswith(".mp4"):
                all_clips.append(full)
    all_videos = sorted(all_videos, key=os.path.getmtime, reverse=True)

    if not audio_files and not all_videos:
        print("[Recovery] No existing assets found — starting fresh")
        return None

    # Group audio by run_id
    groups = {}
    for f in audio_files:
        parsed = _parse_audio_filename(os.path.basename(f))
        if not parsed:
            continue
        mw_safe, ch, run_id, scene_idx = parsed
        if run_id not in groups:
            groups[run_id] = {"files": [], "chapter": ch, "manhwa": mw_safe, "named": ch is not None}
        groups[run_id]["files"].append((scene_idx, f))

    for run_id in groups:
        groups[run_id]["files"].sort(key=lambda x: x[0])

    best_run_id, best_audio = None, []

    for run_id, group in sorted(groups.items(), key=lambda x: -len(x[1]["files"])):
        files_sorted = [f for _, f in group["files"]]
        count = len(files_sorted)

        if count < MIN_AUDIO_FILES:
            print(f"[Recovery] Run {run_id}: {count} scenes — too few, skipping")
            continue

        ch    = group["chapter"]
        named = group["named"]

        if named:
            print(f"[Recovery] Run {run_id}: {count} scenes, Ch.{ch} ({group['manhwa']}) — named")
            if group["manhwa"] == manhwa_safe and ch == chapter:
                best_run_id = run_id
                best_audio  = files_sorted
                print(f"[Recovery] Matches current chapter — using")
                break
            else:
                print(f"[Recovery] Wrong chapter ({group['manhwa']} Ch.{ch}) — skipping")
        else:
            print(f"[Recovery] Run {run_id}: {count} scenes, unnamed — identifying via Whisper...")
            if groq_api_key:
                text = _identify_audio_chapter(files_sorted[0], groq_api_key)
                if text:
                    print(f"[Recovery] Content: {text[:120]}...")
                    # Build keywords dynamically from manhwa data
                    keywords = set()
                    # Title words
                    for w in manhwa_title.lower().split():
                        if len(w) > 3:
                            keywords.add(w)
                    # Description and author words
                    try:
                        from modules.chapter_tracker import MANHWA_QUEUE
                        for m in MANHWA_QUEUE:
                            if m["title"].lower() == manhwa_title.lower():
                                for w in (m.get("description","") + " " + m.get("author","")).lower().split():
                                    w = w.strip(".,!?'\"()")
                                    if len(w) > 4:
                                        keywords.add(w)
                                break
                    except Exception:
                        pass
                    # Character names from registry
                    try:
                        from modules.character_tracker import load_registry
                        for char_name in load_registry(manhwa_title).get("characters", {}).keys():
                            for w in char_name.lower().split():
                                if len(w) > 3:
                                    keywords.add(w)
                    except Exception:
                        pass
                    # Common manhwa terms as fallback
                    keywords.update(["hunter","dungeon","mage","sword","magic",
                                     "level","power","gate","monster","guild"])
                    text_lower = text.lower()
                    matched = any(kw in text_lower for kw in keywords)
                    print(f"[Recovery] Checking {len(keywords)} keywords — matched: {matched}")
                    if matched:
                        print(f"[Recovery] Matches {manhwa_title} — renaming to new convention")
                        renamed = []
                        for i, fpath in enumerate(files_sorted):
                            new_name = f"{manhwa_safe}_ch{int(chapter):03d}_{run_id}_scene_{i:02d}.wav"
                            new_path = os.path.join(AUDIO_DIR, new_name)
                            try:
                                os.rename(fpath, new_path)
                                renamed.append(new_path)
                            except Exception:
                                renamed.append(fpath)
                        best_run_id = run_id
                        best_audio  = renamed
                        break
                    else:
                        print(f"[Recovery] Does not match {manhwa_title} — skipping")
                else:
                    print(f"[Recovery] Could not transcribe — assuming current chapter")
                    best_run_id = run_id
                    best_audio  = files_sorted
                    break
            else:
                print(f"[Recovery] No Groq key — assuming current chapter")
                best_run_id = run_id
                best_audio  = files_sorted
                break

    if not best_audio:
        print("[Recovery] No matching audio — starting fresh")
        return None

    print(f"\n[Recovery] Using run {best_run_id}: {len(best_audio)} scenes")

    # Find and validate video
    best_video = None
    for v in all_videos:
        if best_run_id in os.path.basename(v):
            valid, reason = is_valid_video(v)
            if valid:
                best_video = v
                print(f"[Recovery] Video: {os.path.basename(v)} ({reason}) -- VALID")
            else:
                print(f"[Recovery] Video: {os.path.basename(v)} ({reason}) -- INVALID, rebuilding")
            break

    if not best_video:
        print(f"[Recovery] No valid video — will build from audio")

    # Validate clips
    valid_clips = []
    if best_video:
        for c in sorted(all_clips):
            if best_run_id in os.path.basename(c) and os.path.getsize(c) > 100000:
                valid_clips.append(c)
    if valid_clips:
        print(f"[Recovery] Clips: {len(valid_clips)} valid")

    # Determine resume step
    if best_video and valid_clips:
        step = "uploaded_long"
        print(f"[Recovery] Resuming from: upload")
    elif best_video:
        step = "video"
        print(f"[Recovery] Resuming from: clip cutting")
    else:
        step = "audio"
        print(f"[Recovery] Resuming from: video build")

    recovered = {
        "run_id":        best_run_id,
        "manhwa_title":  manhwa_title,
        "start_chapter": chapter,
        "chapters_used": [chapter],
        "step":          step,
        "audio_paths":   best_audio,
        "final_video":   best_video,
        "clips":         valid_clips,
        "scenes":        [],
        "longform_url":  None,
        "shorts_urls":   [],
        "tiktok_count":  0,
        "music_path":    None,
    }

    # Rebuild scenes from panels
    try:
        import re as _re2
        manhwa_safe_dir = _re2.sub(r"[^a-zA-Z0-9_]", "_", manhwa_title)
        ch_dir = os.path.join(PANELS_DIR, manhwa_safe_dir, f"ch{int(chapter):03d}")
        if os.path.isdir(ch_dir):
            panel_files = sorted([
                os.path.join(ch_dir, f)
                for f in os.listdir(ch_dir)
                if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
            ])
            if panel_files:
                scenes = []
                for i, aud in enumerate(best_audio):
                    panel = panel_files[i] if i < len(panel_files) else panel_files[-1]
                    scenes.append({"panel_path": panel, "narration": "", "description": ""})
                recovered["scenes"] = scenes
                print(f"[Recovery] Rebuilt {len(scenes)} scenes from {len(panel_files)} panels")
    except Exception as e:
        print(f"[Recovery] Could not rebuild scenes: {e}")

    return recovered



def main():
    # ── CHECK FOR EXISTING CHECKPOINT ─────────────────────────────────────────
    cp = cp_load()

    if cp and cp.get("step") != "done":
        print(f"\n{'═'*60}")
        print(f"  ⚡ RESUMING interrupted run")
        print(f"  Manhwa:  {cp.get('manhwa_title')}")
        print(f"  Chapter: Ch.{cp.get('start_chapter')}")
        print(f"  Resumed from step: {cp.get('step', 'unknown')}")
        print(f"{'═'*60}")
        resuming = True
        run_id   = cp["run_id"]
    else:
        if cp and cp.get("step") == "done":
            cp_clear()
            cp = None

        # No checkpoint — scan for existing assets before starting fresh
        manhwa_peek, chapter_peek, _ = get_current_manhwa_and_chapter()
        recovered = _recover_assets(manhwa_peek["title"], chapter_peek)

        if recovered:
            print(f"\n{'═'*60}")
            print(f"  ♻️  RECOVERED from existing assets")
            print(f"  Manhwa:  {recovered['manhwa_title']}")
            print(f"  Chapter: Ch.{recovered['start_chapter']}")
            print(f"  Resuming from: {recovered['step']}")
            print(f"{'═'*60}")
            cp       = recovered
            resuming = True
            run_id   = recovered["run_id"]
            cp_save(recovered)
        else:
            resuming = False
            run_id   = str(uuid.uuid4())[:8]
            print(f"\n{'═'*60}")
            print(f"  MANHWA RECAP AUTOMATION  |  Run ID: {run_id}")
            print(f"{'═'*60}")

    # ── STEP 1: Load manhwa ───────────────────────────────────────────────────
    step(1, "Loading manhwa & chapter")
    manhwa, start_chapter, _ = get_current_manhwa_and_chapter()
    state         = get_full_state()
    manhwa_index  = state.get("queue_index", 0)
    chapters_done = state.get("chapters_done", 0)

    # If resuming, verify checkpoint matches current manhwa/chapter
    if resuming and not cp_matches(manhwa["title"], start_chapter, cp):
        print("[Main] ⚠️  Checkpoint is for a different manhwa/chapter — starting fresh.")
        cp_clear()
        cp       = None
        resuming = False
        run_id   = str(uuid.uuid4())[:8]

    print(f"  📚 Manhwa:   {manhwa['title']}")
    print(f"  📖 Chapter:  {start_chapter}")
    print(f"  🎯 Target:   ~{TARGET_MINUTES} minutes")
    print(f"  📊 Progress: {chapters_done}/{manhwa['limit']} chapters done")
    if resuming:
        print(f"  ⚡ Resuming from: {cp.get('step')}")

    # ── STEP 2: Panels + Scripts ──────────────────────────────────────────────
    step(2, f"Fetching chapters until ~{TARGET_MINUTES} min of content")

    if resuming and completed_step(cp, "scripts"):
        print("  ⚡ Resuming — reusing saved scenes from checkpoint")
        all_scenes      = cp["scenes"]
        all_panel_paths = [s["panel_path"] for s in all_scenes]
        chapters_used   = cp["chapters_used"]
        print(f"  ✅ {len(all_scenes)} scenes, {len(chapters_used)} chapters from checkpoint")
    else:
        all_scenes      = []
        all_panel_paths = []
        chapters_used   = []
        estimated_secs  = 0.0
        TARGET_SECS     = TARGET_MINUTES * 60
        WORDS_PER_SEC   = 150 / 60
        chapter_number  = start_chapter

        for attempt in range(MAX_CHAPTERS):
            if estimated_secs >= TARGET_SECS:
                print(f"\n[Main] 🎯 Target reached — {estimated_secs/60:.1f} min. Stopping.")
                break

            print(f"\n  ── Chapter {chapter_number} ({estimated_secs/60:.1f}/{TARGET_MINUTES} min) ──")

            panels = fetch_chapter_panels(manhwa, chapter_number)
            if not panels:
                print(f"  ⚠️  No panels for Ch.{chapter_number} — skipping")
                chapter_number += 1
                continue

            try:
                scenes = generate_chapter_script(
                    manhwa, chapter_number, panels,
                    chapters_in_video=chapters_used + [chapter_number]
                )
            except Exception as e:
                err = str(e).lower()
                # Stop completely on billing/auth errors — don't burn through chapters
                if any(x in err for x in ["credit", "billing", "quota", "overloaded",
                                           "insufficient", "payment", "api key", "401", "403"]):
                    print(f"\n  ❌ Claude API unavailable: {e}")
                    print(f"  ⏸️  Stopping — add credits at console.anthropic.com then restart")
                    # Save checkpoint so we resume from this chapter
                    cp_data = cp_load() or {}
                    cp_data.update({
                        "run_id":        run_id,
                        "manhwa_title":  manhwa["title"],
                        "start_chapter": start_chapter,
                        "chapters_used": chapters_used,
                        "step":          "panels",
                        "scenes":        all_scenes,
                        "audio_paths":   [],
                        "final_video":   None,
                        "longform_url":  None,
                        "clips":         [],
                        "shorts_urls":   [],
                        "tiktok_count":  0,
                        "music_path":    None,
                    })
                    cp_save(cp_data)
                    sys.exit(0)
                else:
                    print(f"  ⚠️  Script failed for Ch.{chapter_number}: {e} — skipping")
                    chapter_number += 1
                    continue

            if not scenes:
                print(f"  ⚠️  Script failed for Ch.{chapter_number} — skipping")
                chapter_number += 1
                continue

            total_words   = sum(len(s["narration"].split()) for s in scenes)
            chapter_secs  = total_words / WORDS_PER_SEC
            all_scenes.extend(scenes)
            all_panel_paths.extend(panels)
            chapters_used.append(chapter_number)
            estimated_secs += chapter_secs
            chapter_number  += 1
            print(f"  📊 Running total: ~{estimated_secs/60:.1f} min ({len(chapters_used)} chapters)")

            # Save checkpoint after each chapter's script is done
            cp_save({
                "run_id":        run_id,
                "manhwa_title":  manhwa["title"],
                "start_chapter": start_chapter,
                "chapters_used": chapters_used,
                "step":          "scripts",
                "scenes":        all_scenes,
                "audio_paths":   [],
                "final_video":   None,
                "longform_url":  None,
                "clips":         [],
                "shorts_urls":   [],
                "tiktok_count":  0,
                "music_path":    None
            })

        if not all_scenes:
            print("[Main] ❌ No scenes generated. Exiting.")
            sys.exit(1)

    ch_range = (f"Ch.{chapters_used[0]}" if len(chapters_used) == 1
                else f"Ch.{chapters_used[0]}-{chapters_used[-1]}")

    # Build image_paths — use scenes if available, otherwise recover from panels dir
    if all_scenes and all_scenes[0].get("panel_path"):
        image_paths = [s["panel_path"] for s in all_scenes]
    else:
        image_paths = []
        try:
            from modules.paths import PANELS_DIR
            import re as _re
            manhwa_safe = _re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
            ch_dir = os.path.join(PANELS_DIR, manhwa_safe, f"ch{int(chapters_used[0]):03d}")
            if os.path.isdir(ch_dir):
                panel_files = sorted([
                    os.path.join(ch_dir, f)
                    for f in os.listdir(ch_dir)
                    if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
                ])
                n = len(cp.get("audio_paths", [])) or len(all_scenes) or len(panel_files)
                for i in range(n):
                    panel = panel_files[i] if i < len(panel_files) else panel_files[-1] if panel_files else None
                    if panel:
                        image_paths.append(panel)
                print(f"  [Main] Rebuilt {len(image_paths)} image paths from panels")
        except Exception as e:
            print(f"  [Main] Could not rebuild image paths: {e}")

    chapter_summary = " ".join(s["narration"][:80] for s in all_scenes[:5]) if all_scenes else ""
    print(f"\n  ✅ {len(all_scenes)} scenes across {len(chapters_used)} chapter(s) — {ch_range}")

    # ── STEP 3: Audio ─────────────────────────────────────────────────────────
    step(3, "Generating narration audio (Kokoro → pyttsx3)")

    if resuming and completed_step(cp, "audio") and cp.get("audio_paths"):
        audio_paths = cp["audio_paths"]
        valid_audio = [p for p in audio_paths if p and os.path.exists(p)]
        print(f"  ⚡ Resuming — {len(valid_audio)} audio clips from checkpoint")
    else:
        audio_paths = generate_all_scene_audio(all_scenes, run_id, manhwa["title"], chapters_used[0])
        valid_audio = [p for p in audio_paths if p and os.path.exists(p)]

        cp_data = cp_load() or {}
        cp_data.update({"step": "audio", "audio_paths": audio_paths})
        cp_save(cp_data)

    if not valid_audio:
        print("[Main] No audio generated. Exiting.")
        sys.exit(1)

    total_duration = sum(get_audio_duration(p) for p in valid_audio)
    mins = int(total_duration // 60)
    secs = int(total_duration % 60)
    print(f"  ✅ {len(valid_audio)}/{len(all_scenes)} clips | Total: {mins}m {secs}s")

    # ── STEP 4: Music ─────────────────────────────────────────────────────────
    step(4, "Fetching background music (Freesound)")

    if resuming and completed_step(cp, "music") and cp.get("music_path"):
        music_path = cp["music_path"]
        print(f"  ⚡ Resuming — reusing music: {os.path.basename(music_path)}")
    else:
        music_path = fetch_music(manhwa["title"], chapter_summary, run_id)
        cp_data = cp_load() or {}
        cp_data.update({"step": "music", "music_path": music_path})
        cp_save(cp_data)

    print(f"  {'✅ ' + os.path.basename(music_path) if music_path else '⚠️  No music found'}")

    # ── STEP 5: Build video ───────────────────────────────────────────────────
    step(5, f"Building ~{mins}m slideshow video (FFmpeg)")

    if resuming and completed_step(cp, "video") and cp.get("final_video"):
        final_video = cp["final_video"]
        if os.path.exists(final_video):
            print(f"  ⚡ Resuming — reusing video: {os.path.basename(final_video)}")
        else:
            print(f"  ⚠️  Checkpoint video missing — rebuilding...")
            final_video = None

    if not (resuming and completed_step(cp, "video") and cp.get("final_video")
            and os.path.exists(cp.get("final_video", ""))):
        final_video = build_video(
            scenes=all_scenes if all_scenes else [{"panel_path": p, "narration": "", "description": ""} for p in image_paths],
            image_paths=image_paths,
            audio_paths=valid_audio,
            music_path=music_path, run_id=run_id, manhwa=manhwa,
            chapter_number=chapters_used[0], chapter_range=ch_range
        )
        if not final_video or not os.path.exists(final_video):
            print("[Main] Video build failed. Exiting.")
            sys.exit(1)
        cp_data = cp_load() or {}
        cp_data.update({"step": "video", "final_video": final_video})
        cp_save(cp_data)

    size_mb = os.path.getsize(final_video) / (1024 * 1024)
    print(f"  ✅ Video ready: {size_mb:.1f} MB | {mins}m {secs}s")

    # ── STEP 6: Generate thumbnail ────────────────────────────────────────────
    step(6, "Generating thumbnail")

    thumbnail_path = None
    if resuming and cp.get("thumbnail_path") and os.path.exists(cp.get("thumbnail_path","")):
        thumbnail_path = cp["thumbnail_path"]
        print(f"  ⚡ Resuming — reusing thumbnail: {thumbnail_path}")
    else:
        try:
            # Use panel paths already collected from scenes
            panels = [s["panel_path"] for s in all_scenes if s.get("panel_path") and os.path.exists(s.get("panel_path",""))]

            if panels:
                print(f"  Found {len(panels)} panels for thumbnail...")
                panel = pick_best_panel(panels)
                print(f"  Selected: {os.path.basename(panel)}")
                ch_range_str = f"{chapters_used[0]}-{chapters_used[-1]}" if len(chapters_used) > 1 else str(chapters_used[0])
                hook, vibe, accent = analyze_panel(panel, manhwa["title"], ch_range_str)
                thumbnail_path = build_output_path(manhwa["title"], ch_range_str)
                generate_thumbnail(panel, manhwa["title"], ch_range_str, hook, vibe, accent, thumbnail_path)
                print(f"  Thumbnail saved: {thumbnail_path}")
            else:
                print("  No panels found for thumbnail — skipping")
        except Exception as e:
            print(f"  Thumbnail generation failed: {e}")

        cp_data = cp_load() or {}
        cp_data.update({"step": "thumbnail", "thumbnail_path": thumbnail_path})
        cp_save(cp_data)

    # ── STEP 7: Upload long-form ──────────────────────────────────────────────
    step(7, "Uploading full video to YouTube (long-form)")

    if resuming and completed_step(cp, "uploaded_long") and cp.get("longform_url"):
        longform_url = cp["longform_url"]
        print(f"  ⚡ Resuming — already uploaded: {longform_url}")
    else:
        longform_url = None
        longform_id  = None
        if UPLOAD_LONGFORM:
            longform_url, longform_id = upload_longform(final_video, manhwa, chapters_used[0], ch_range)
            print(f"  {'✅ ' + longform_url if longform_url else '⚠️  Upload failed'}")
            # Set thumbnail immediately after upload
            if longform_id and thumbnail_path:
                set_thumbnail(longform_id, thumbnail_path)
        else:
            print("  ⏭️  Long-form upload disabled")
        cp_data = cp_load() or {}
        cp_data.update({"step": "uploaded_long", "longform_url": longform_url})
        cp_save(cp_data)

    # ── STEP 8: Cut clips ─────────────────────────────────────────────────────
    step(8, f"Cutting into {CLIP_DURATION}s clips for Shorts & TikTok")

    if resuming and cp.get("clips"):
        clips = [p for p in cp["clips"] if os.path.exists(p)]
        if clips:
            print(f"  ⚡ Resuming — {len(clips)} clips from checkpoint")
        else:
            clips = cut_into_clips(final_video, run_id, CLIP_DURATION)
    else:
        clips = cut_into_clips(final_video, run_id, CLIP_DURATION)

    total_clips = len(clips)
    print(f"  ✅ {total_clips} clips ready")

    cp_data = cp_load() or {}
    cp_data.update({"clips": clips})
    cp_save(cp_data)

    # ── STEP 9: Upload clips ──────────────────────────────────────────────────
    step(9, f"Uploading {total_clips} clips to YouTube Shorts & TikTok")

    already_shorts  = set(cp.get("shorts_urls", [])) if resuming else set()
    already_tiktok  = cp.get("tiktok_count", 0) if resuming else 0
    shorts_urls     = list(already_shorts)
    tiktok_count    = already_tiktok

    for i, clip_path in enumerate(clips):
        clip_num = i + 1
        print(f"\n  Clip {clip_num}/{total_clips}: {os.path.basename(clip_path)}")

        if UPLOAD_SHORTS and clip_path not in already_shorts:
            url, _ = upload_short(clip_path, manhwa, chapters_used[0], clip_num, total_clips)
            if url:
                shorts_urls.append(url)
                print(f"  ✅ Shorts: {url}")
                # Save after each successful upload
                cp_data = cp_load() or {}
                cp_data.update({"step": "uploaded_clips", "shorts_urls": shorts_urls})
                cp_save(cp_data)
        elif clip_path in already_shorts:
            print(f"  ⚡ Already uploaded to Shorts")

        if UPLOAD_TIKTOK and i >= already_tiktok:
            ok = upload_clip(clip_path, manhwa, chapters_used[0], clip_num, total_clips)
            if ok:
                tiktok_count += 1
                cp_data = cp_load() or {}
                cp_data.update({"tiktok_count": tiktok_count})
                cp_save(cp_data)
            if i < total_clips - 1:
                time.sleep(5)
        elif i < already_tiktok:
            print(f"  ⚡ Already uploaded to TikTok")

    # ── STEP 10: Advance tracker ──────────────────────────────────────────────
    step(10, f"Advancing tracker ({len(chapters_used)} chapter(s) done)")
    for ch in chapters_used:
        advance_chapter()
        print(f"  ✅ Marked Ch.{ch} complete")

    next_state   = get_full_state()
    next_index   = next_state.get("queue_index", 0)
    next_manhwa  = MANHWA_QUEUE[next_index]
    next_chapter = next_state.get("chapter", 1)
    print(f"  🔄 Next run: {next_manhwa['title']} Chapter {next_chapter}")

    # ── STEP 11: Log run ──────────────────────────────────────────────────────
    step(11, "Logging run to manhwa_log.xlsx")
    video_mb = os.path.getsize(final_video) / (1024*1024) if os.path.exists(final_video) else 0
    log_run(
        manhwa_title        = manhwa["title"],
        chapter_number      = ch_range,
        panels_count        = len(all_panel_paths),
        scenes_count        = len(all_scenes),
        audio_duration_secs = total_duration,
        video_size_mb       = video_mb,
        yt_url              = longform_url,
        shorts_count        = len(shorts_urls),
        tiktok_count        = tiktok_count,
        status              = "✅ Complete",
        notes               = f"Run ID: {run_id} | {len(chapters_used)} chapters"
    )

    # ── CLEAR CHECKPOINT — run fully complete ─────────────────────────────────
    cp_data = cp_load() or {}
    cp_data["step"] = "done"
    cp_save(cp_data)
    cp_clear()

    # ── SUMMARY ───────────────────────────────────────────────────────────────
    print(f"\n{'═'*60}")
    print(f"  ✅ COMPLETE: {manhwa['title']} {ch_range}")
    print(f"  📖 Chapters:       {len(chapters_used)} ({ch_range})")
    print(f"  🖼️  Total panels:  {len(all_panel_paths)}")
    print(f"  🎬 Total scenes:   {len(all_scenes)}")
    print(f"  ⏱️  Video length:  {mins}m {secs}s")
    print(f"  📺 Shorts:        {len(shorts_urls)}/{total_clips} uploaded")
    print(f"  🎵 TikTok:        {tiktok_count}/{total_clips} uploaded")
    if longform_url:
        print(f"  🔗 Full video:    {longform_url}")
    print(f"  🔄 Next run:      {next_manhwa['title']} Ch.{next_chapter}")
    print(f"{'═'*60}\n")


if __name__ == "__main__":
    main()
