"""
paths.py — Central path configuration

All paths derive from VAULT_ROOT so the whole project
is portable between machines.

Structure:
  assets/
    audio/
      {Manhwa_Title}/
        ch{NNN}/
          scene_{NN}.wav
    panels/
      {Manhwa_Title}/
        ch{NNN}/
          panel_{NNN}.jpg
    output/
      {Manhwa_Title}/
        ch{NNN}/
          {run_id}_final.mp4
    music/
      {run_id}_music.mp3
    thumbnails/
      {run_id}_thumb.jpg
  sessions/
    {Manhwa_Title}/
      ch{NNN}.json
"""

import os
import re
import socket

# ── Device detection ──────────────────────────────────────────────────────────

def get_device():
    """Return 'ionos' when running on the VPS, 'pi' when on the Raspberry Pi."""
    hostname = socket.gethostname().lower()
    if "thirsty-fermi" in hostname:
        return "ionos"
    if "raspberrypi" in hostname:
        return "pi"
    # Fallback: check for vault mount (Pi only)
    if os.path.exists("/mnt/vault"):
        return "pi"
    return "ionos"

DEVICE = get_device()

# ── Root ──────────────────────────────────────────────────────────────────────

def _load_vault_root():
    # Check environment first (set when main.py loads dotenv before imports)
    val = os.getenv("VAULT_ROOT")
    if val:
        return val
    # Fall back to parsing config/.env (one level up from modules/)
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "config", ".env")
    if os.path.exists(env_path):
        for line in open(env_path):
            if line.strip().startswith("VAULT_ROOT="):
                return line.strip().split("=", 1)[1].strip()
    # Device-based default
    if DEVICE == "pi":
        return "/mnt/vault/youtube_project"
    return "/root/manhwa-automation"

VAULT_ROOT = _load_vault_root()

# ── Per-device runtime config ─────────────────────────────────────────────────

if DEVICE == "pi":
    PYTHON_CMD = "python"
    VENV_PATH  = "/mnt/vault/youtube_project/ybot"
else:
    PYTHON_CMD = "python3.11"
    VENV_PATH  = "/root/manhwa-automation/venv311"
ASSETS_DIR   = os.path.join(VAULT_ROOT, "assets")
SESSIONS_DIR = os.path.join(VAULT_ROOT, "sessions")

# Legacy flat dirs (kept for migration)
AUDIO_DIR_FLAT  = os.path.join(ASSETS_DIR, "audio")
PANELS_DIR_FLAT = os.path.join(ASSETS_DIR, "panels")
OUTPUT_DIR_FLAT = os.path.join(ASSETS_DIR, "output")
MUSIC_DIR       = os.path.join(ASSETS_DIR, "music")
THUMB_DIR       = os.path.join(ASSETS_DIR, "thumbnails")
THUMBNAILS_DIR  = os.path.join(ASSETS_DIR, "thumbnails")

# Aliases for backward compatibility
PANELS_DIR = PANELS_DIR_FLAT
AUDIO_DIR  = AUDIO_DIR_FLAT
OUTPUT_DIR = OUTPUT_DIR_FLAT


# ── Safe name helper ──────────────────────────────────────────────────────────

def safe_name(title):
    """Convert title to filesystem-safe name preserving case."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", title)


# ── Per-chapter paths ─────────────────────────────────────────────────────────

def chapter_audio_dir(manhwa_title, chapter):
    return os.path.join(ASSETS_DIR, "audio",
                        safe_name(manhwa_title), f"ch{int(chapter):03d}")

def chapter_panels_dir(manhwa_title, chapter):
    return os.path.join(ASSETS_DIR, "panels",
                        safe_name(manhwa_title), f"ch{int(chapter):03d}")

def chapter_output_dir(manhwa_title, chapter):
    return os.path.join(ASSETS_DIR, "output",
                        safe_name(manhwa_title), f"ch{int(chapter):03d}")

def chapter_session_path(manhwa_title, chapter):
    return os.path.join(SESSIONS_DIR,
                        safe_name(manhwa_title), f"ch{int(chapter):03d}.json")

def chapter_audio_scene(manhwa_title, chapter, scene_index):
    return os.path.join(
        chapter_audio_dir(manhwa_title, chapter),
        f"scene_{scene_index:02d}.wav"
    )

def chapter_final_video(manhwa_title, chapter, run_id):
    return os.path.join(
        chapter_output_dir(manhwa_title, chapter),
        f"{run_id}_final.mp4"
    )


# ── Directory creation ────────────────────────────────────────────────────────

def ensure_chapter_dirs(manhwa_title, chapter):
    """Create all directories for a chapter."""
    for d in [
        chapter_audio_dir(manhwa_title, chapter),
        chapter_panels_dir(manhwa_title, chapter),
        chapter_output_dir(manhwa_title, chapter),
        os.path.dirname(chapter_session_path(manhwa_title, chapter)),
        MUSIC_DIR,
        THUMB_DIR,
    ]:
        os.makedirs(d, exist_ok=True)
