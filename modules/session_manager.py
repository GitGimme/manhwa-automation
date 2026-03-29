"""
session_manager.py — Chapter state tracking

Every chapter has a session.json that tracks exactly
what has been done and what still needs to happen.

Session states:
  pending    — nothing started
  panels     — panels downloaded (raw)
  translated — panels translated to English (or confirmed English)
  scripts    — scripts generated
  audio      — all audio generated
  video      — video rendered
  uploaded   — uploaded to YouTube
  done       — shorts cut and uploaded

Example session file:
  sessions/Solo_Leveling/ch001.json
  {
    "manhwa":     "Solo Leveling",
    "chapter":    1,
    "run_id":     "21a09ffe",
    "state":      "audio",
    "scenes":     14,
    "audio_dir":  "assets/audio/Solo_Leveling/ch001",
    "panel_dir":  "assets/panels/Solo_Leveling/ch001",
    "video_path": null,
    "full_video_path": null,
    "full_video_url": null,
    "youtube_url": null,
    "shorts_urls": [],
    "segments": [
      {
        "index": 0,
        "start_scene": 0,
        "end_scene": 7,
        "duration": 870.5,
        "video_path": null,
        "youtube_url": null,
        "scheduled_time": null,
        "status": "done"
      }
    ],
    "shorts": [
      {"path": "...", "youtube_url": "...", "tiktok_url": null}
    ],
    "upload_started_at": null,
    "upload_completed_at": null,
    "created_at": "2026-03-25T20:00:00",
    "updated_at": "2026-03-25T21:00:00"
  }
"""

import os
import json
import uuid
from datetime import datetime

try:
    from modules.paths import (
        chapter_session_path, chapter_audio_dir,
        chapter_panels_dir, chapter_output_dir,
        ensure_chapter_dirs, safe_name, SESSIONS_DIR
    )
except ImportError:
    from paths import (
        chapter_session_path, chapter_audio_dir,
        chapter_panels_dir, chapter_output_dir,
        ensure_chapter_dirs, safe_name, SESSIONS_DIR
    )

STATES = ["pending", "panels", "translated", "scripts", "audio", "video", "uploaded", "done"]


# ── Load / Save ───────────────────────────────────────────────────────────────

def load_session(manhwa_title, chapter):
    """Load session for a chapter. Returns dict or None."""
    path = chapter_session_path(manhwa_title, chapter)
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            pass
    return None


def save_session(session):
    """Save session dict to disk."""
    path = chapter_session_path(session["manhwa"], session["chapter"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    session["updated_at"] = datetime.now().isoformat()
    with open(path, "w") as f:
        json.dump(session, f, indent=2)
    return session


def new_session(manhwa_title, chapter):
    """Create a new session for a chapter."""
    ensure_chapter_dirs(manhwa_title, chapter)
    session = {
        "manhwa":               manhwa_title,
        "chapter":              int(chapter),
        "run_id":               str(uuid.uuid4())[:8],
        "state":                "pending",
        "scenes":               0,
        "audio_dir":            chapter_audio_dir(manhwa_title, chapter),
        "panel_dir":            chapter_panels_dir(manhwa_title, chapter),
        "output_dir":           chapter_output_dir(manhwa_title, chapter),
        # ── video paths ───────────────────────────────────────────────────────
        "video_path":           None,
        "full_video_path":      None,
        # ── upload tracking ───────────────────────────────────────────────────
        "youtube_url":          None,
        "full_video_url":       None,
        "shorts_urls":          [],   # legacy flat list kept for compat
        # ── segment tracking ──────────────────────────────────────────────────
        "segments": [],
        # Each entry: {index, start_scene, end_scene, duration, video_path,
        #              youtube_url, scheduled_time, status}
        # ── shorts tracking ───────────────────────────────────────────────────
        "shorts": [],
        # Each entry: {path, youtube_url, tiktok_url}
        # ── translation tracking ──────────────────────────────────────────────
        "panel_language":           None,
        "panels_translated":        False,
        "translation_completed_at": None,
        # ── timestamps ────────────────────────────────────────────────────────
        "upload_started_at":    None,
        "upload_completed_at":  None,
        "created_at":           datetime.now().isoformat(),
        "updated_at":           datetime.now().isoformat(),
    }
    return save_session(session)


def get_or_create_session(manhwa_title, chapter):
    """Load existing session or create new one."""
    session = load_session(manhwa_title, chapter)
    if not session:
        session = new_session(manhwa_title, chapter)
    return session


def update_session(manhwa_title, chapter, **kwargs):
    """Update session fields."""
    session = get_or_create_session(manhwa_title, chapter)
    session.update(kwargs)
    return save_session(session)


def advance_state(manhwa_title, chapter, new_state):
    """Advance session to new state."""
    return update_session(manhwa_title, chapter, state=new_state)


def session_at_or_past(session, state):
    """Check if session has reached or passed a given state."""
    if not session:
        return False
    try:
        return STATES.index(session["state"]) >= STATES.index(state)
    except ValueError:
        return False


# ── Dashboard ─────────────────────────────────────────────────────────────────

def get_all_sessions(manhwa_title):
    """Get all sessions for a manhwa, sorted by chapter."""
    base = os.path.join(SESSIONS_DIR, safe_name(manhwa_title))
    if not os.path.isdir(base):
        return []
    sessions = []
    for f in sorted(os.listdir(base)):
        if f.endswith(".json"):
            try:
                with open(os.path.join(base, f)) as fp:
                    sessions.append(json.load(fp))
            except Exception:
                pass
    return sorted(sessions, key=lambda s: s.get("chapter", 0))


def print_dashboard(manhwa_queue):
    """Print full status dashboard for all manhwa."""
    STATE_ICONS = {
        "pending":    "⏳",
        "panels":     "🖼 ",
        "translated": "🌐",
        "scripts":    "📝",
        "audio":      "🔊",
        "video":      "🎬",
        "uploaded":   "📤",
        "done":       "✅",
    }

    print("\n" + "═" * 64)
    print("  📊  CHANNEL STATUS DASHBOARD")
    print("═" * 64)

    for manhwa in manhwa_queue:
        title    = manhwa["title"]
        sessions = get_all_sessions(title)

        if not sessions:
            print(f"\n  {title}")
            print(f"    No chapters started yet")
            continue

        print(f"\n  {title}")
        print(f"  {'Ch':<6} {'State':<12} {'Scenes':<8} {'Segs':<6} {'Run ID':<10} {'Video'}")
        print(f"  {'-'*60}")

        for s in sessions:
            ch      = s.get("chapter", "?")
            state   = s.get("state", "?")
            icon    = STATE_ICONS.get(state, "❓")
            scenes  = s.get("scenes", 0)
            segs    = len(s.get("segments", []))
            run_id  = s.get("run_id", "")[:8]
            video   = "✅" if s.get("video_path") and os.path.exists(s.get("video_path","")) else "—"
            yt      = "📤" if s.get("youtube_url") else ""
            segs_str = f"{segs}seg" if segs else "—"

            print(f"  Ch.{ch:<4} {icon} {state:<10} {scenes:<8} {segs_str:<6} {run_id:<10} {video} {yt}")

    print("\n" + "═" * 64 + "\n")


# ── Audio file management ─────────────────────────────────────────────────────

def get_chapter_audio_files(manhwa_title, chapter):
    """
    Get sorted list of audio files for a chapter.
    Returns list of paths.
    """
    audio_dir = chapter_audio_dir(manhwa_title, chapter)
    if not os.path.isdir(audio_dir):
        return []
    files = sorted([
        os.path.join(audio_dir, f)
        for f in os.listdir(audio_dir)
        if f.endswith(".wav") and
           os.path.getsize(os.path.join(audio_dir, f)) > 10000
    ])
    return files


def audio_complete(manhwa_title, chapter, expected_scenes):
    """Check if all audio scenes exist for a chapter."""
    files = get_chapter_audio_files(manhwa_title, chapter)
    return len(files) >= expected_scenes
