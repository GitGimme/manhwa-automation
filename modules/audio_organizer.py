"""
audio_organizer.py — Audio file organization and migration

Scans the audio directory, identifies what each file belongs to,
renames/moves to the correct chapter folder, and updates sessions.

Handles:
  Old format: assets/audio/21a09ffe_scene_00.wav
  Old format: assets/audio/solo_leveling_ch001_21a09ffe_scene_00.wav
  New format: assets/audio/Solo_Leveling/ch001/scene_00.wav

For unrecognized files:
  1. Try to parse filename for manhwa/chapter hints
  2. Transcribe first 20s via Groq Whisper
  3. Match transcript against manhwa descriptions + character names
  4. Move to correct folder and update session
"""

import os
import re
import json
import shutil
import subprocess
import tempfile

try:
    from modules.paths import (
        AUDIO_DIR_FLAT, chapter_audio_dir, safe_name,
        ASSETS_DIR
    )
    from modules.session_manager import (
        get_or_create_session, update_session, save_session
    )
    from modules.chapter_tracker import MANHWA_QUEUE
except ImportError:
    from paths import (
        AUDIO_DIR_FLAT, chapter_audio_dir, safe_name,
        ASSETS_DIR
    )
    from session_manager import (
        get_or_create_session, update_session, save_session
    )
    from modules.chapter_tracker import MANHWA_QUEUE

GROQ_API_KEY = ""
_env = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
if os.path.exists(_env):
    for _line in open(_env):
        if _line.strip().startswith("GROQ_API_KEY="):
            GROQ_API_KEY = _line.strip().split("=", 1)[1].strip()


# ── Filename parsing ──────────────────────────────────────────────────────────

def parse_audio_filename(filename):
    """
    Parse audio filename to extract manhwa/chapter/scene info.

    Formats handled:
      solo_leveling_ch001_21a09ffe_scene_00.wav  → (solo_leveling, 1, 0, 21a09ffe)
      21a09ffe_scene_00.wav                       → (None, None, 0, 21a09ffe)
      scene_00.wav                                → (None, None, 0, None)

    Returns: (manhwa_safe, chapter, scene_index, run_id) or None
    """
    name = os.path.splitext(filename)[0]

    # New full format: manhwa_ch001_runid_scene_00
    m = re.match(r"^(.+)_ch(\d+)_([a-f0-9]{8})_scene_(\d+)$", name)
    if m:
        return m.group(1), int(m.group(2)), int(m.group(4)), m.group(3)

    # Old format: runid_scene_00
    m = re.match(r"^([a-f0-9]{8})_scene_(\d+)$", name)
    if m:
        return None, None, int(m.group(2)), m.group(1)

    # Just scene number
    m = re.match(r"^scene_(\d+)$", name)
    if m:
        return None, None, int(m.group(1)), None

    return None


# ── Whisper transcription ─────────────────────────────────────────────────────

def transcribe_audio(wav_path, secs=20):
    """Transcribe first N seconds via Groq Whisper. Returns text or ''."""
    if not GROQ_API_KEY:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", wav_path, "-t", str(secs),
            "-q:a", "5", tmp_path
        ], capture_output=True)
        if r.returncode != 0:
            return ""
        import groq
        client = groq.Groq(api_key=GROQ_API_KEY)
        with open(tmp_path, "rb") as f:
            result = client.audio.transcriptions.create(
                model="whisper-large-v3-turbo",
                file=f, response_format="text"
            )
        return result.strip() if result else ""
    except Exception as e:
        print(f"  [Organizer] Transcription error: {e}")
        return ""
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ── Manhwa matching ───────────────────────────────────────────────────────────

def _build_keywords(manhwa):
    """Build keyword set for matching a manhwa from transcript."""
    keywords = set()
    title = manhwa["title"].lower()

    # Title words
    for w in title.split():
        if len(w) > 3:
            keywords.add(w)

    # Description words
    for w in manhwa.get("description", "").lower().split():
        w = w.strip(".,!?'\"()")
        if len(w) > 4:
            keywords.add(w)

    # Common manhwa terms as fallback
    keywords.update(["hunter", "dungeon", "gate", "monster",
                     "guild", "mage", "sword", "level", "power"])
    return keywords


def match_transcript_to_manhwa(text):
    """
    Match transcript text to a manhwa in the queue.
    Returns (manhwa_title, confidence) or (None, 0).
    """
    text_lower = text.lower()
    best_match = None
    best_score = 0

    for manhwa in MANHWA_QUEUE:
        keywords = _build_keywords(manhwa)
        hits     = sum(1 for kw in keywords if kw in text_lower)
        score    = hits / max(len(keywords), 1)

        if score > best_score:
            best_score = score
            best_match = manhwa["title"]

    return best_match, best_score


# ── Main organizer ────────────────────────────────────────────────────────────

def organize_audio(verbose=True):
    """
    Scan all audio files, identify them, and move to correct folders.

    Returns dict of {(manhwa_title, chapter): [scene_paths]}
    """
    organized = {}

    # Scan flat audio dir for orphaned files
    flat_files = []
    if os.path.isdir(AUDIO_DIR_FLAT):
        for f in os.listdir(AUDIO_DIR_FLAT):
            full = os.path.join(AUDIO_DIR_FLAT, f)
            if (f.endswith(".wav") and
                    os.path.isfile(full) and
                    os.path.getsize(full) > 10000):
                flat_files.append(full)

    if flat_files and verbose:
        print(f"\n[Organizer] Found {len(flat_files)} unorganized audio files")

    # Group flat files by run_id
    run_groups = {}
    for path in flat_files:
        parsed = parse_audio_filename(os.path.basename(path))
        if not parsed:
            continue
        manhwa_safe, chapter, scene_idx, run_id = parsed
        key = (manhwa_safe, chapter, run_id or "unknown")
        if key not in run_groups:
            run_groups[key] = []
        run_groups[key].append((scene_idx, path))

    # Process each group
    for (manhwa_safe, chapter, run_id), files in run_groups.items():
        files_sorted = [p for _, p in sorted(files)]

        if manhwa_safe and chapter is not None:
            # Already has chapter info — find matching manhwa title
            matched_title = None
            for m in MANHWA_QUEUE:
                if safe_name(m["title"]).lower() == manhwa_safe.lower():
                    matched_title = m["title"]
                    break
            if not matched_title:
                matched_title = manhwa_safe.replace("_", " ").title()

            if verbose:
                print(f"[Organizer] {run_id}: {len(files_sorted)} scenes "
                      f"→ {matched_title} Ch.{chapter} (from filename)")

            _move_files(files_sorted, matched_title, chapter, verbose)

        else:
            # Need to identify via Whisper
            if verbose:
                print(f"[Organizer] {run_id}: {len(files_sorted)} scenes "
                      f"— identifying via Whisper...")

            text = transcribe_audio(files_sorted[0]) if files_sorted else ""
            if text:
                matched_title, confidence = match_transcript_to_manhwa(text)
                if verbose:
                    print(f"  Transcript: {text[:100]}...")
                    print(f"  Match: {matched_title} (confidence: {confidence:.2f})")

                if matched_title and confidence > 0.05:
                    # Try to determine chapter from existing sessions
                    chapter = _guess_chapter(matched_title, run_id)
                    if verbose:
                        print(f"  Assigning to Ch.{chapter}")
                    _move_files(files_sorted, matched_title, chapter, verbose)
                else:
                    if verbose:
                        print(f"  Could not identify — leaving in place")
            else:
                if verbose:
                    print(f"  Could not transcribe — leaving in place")

    # Also scan organized subdirs and collect all audio
    audio_base = os.path.join(ASSETS_DIR, "audio")
    if os.path.isdir(audio_base):
        for manhwa_dir in os.listdir(audio_base):
            manhwa_path = os.path.join(audio_base, manhwa_dir)
            if not os.path.isdir(manhwa_path):
                continue
            for ch_dir in sorted(os.listdir(manhwa_path)):
                ch_path = os.path.join(manhwa_path, ch_dir)
                if not os.path.isdir(ch_path):
                    continue
                m = re.match(r"ch(\d+)", ch_dir)
                if not m:
                    continue
                ch_num = int(m.group(1))
                files = sorted([
                    os.path.join(ch_path, f)
                    for f in os.listdir(ch_path)
                    if f.endswith(".wav") and
                       os.path.getsize(os.path.join(ch_path, f)) > 10000
                ])
                if files:
                    title = manhwa_dir.replace("_", " ")
                    organized[(title, ch_num)] = files

    return organized


def _guess_chapter(manhwa_title, run_id):
    """Guess chapter number for a run_id based on existing sessions."""
    from modules.session_manager import get_all_sessions
    sessions = get_all_sessions(manhwa_title)
    for s in sessions:
        if s.get("run_id") == run_id:
            return s["chapter"]
    # Default to chapter 1 if unknown
    return 1


def _move_files(files, manhwa_title, chapter, verbose=True):
    """Move audio files to correct chapter folder."""
    dest_dir = chapter_audio_dir(manhwa_title, chapter)
    os.makedirs(dest_dir, exist_ok=True)

    for i, src_path in enumerate(files):
        dest_path = os.path.join(dest_dir, f"scene_{i:02d}.wav")

        if src_path == dest_path:
            continue

        try:
            shutil.move(src_path, dest_path)
            if verbose:
                print(f"  Moved: {os.path.basename(src_path)} → "
                      f"{manhwa_title}/ch{int(chapter):03d}/scene_{i:02d}.wav")
        except Exception as e:
            print(f"  Move failed: {e}")

    # Update session
    try:
        session = get_or_create_session(manhwa_title, chapter)
        if session["state"] == "pending":
            session["state"] = "audio"
        session["scenes"] = len(files)
        save_session(session)
    except Exception:
        pass
