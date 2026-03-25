"""
paths.py
Central path configuration for the youtube_automation project.

On Ubuntu with vault storage:  VAULT_ROOT = /home/staci/Desktop/vault
On Windows (local):            VAULT_ROOT = None  (uses local assets/ folder)

Set VAULT_ROOT in config/.env:
    VAULT_ROOT=/home/staci/Desktop/vault
"""

import os
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

# If VAULT_ROOT is set in .env, all assets go there
# Otherwise fall back to local assets/ folder inside the project
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_VAULT        = os.getenv("VAULT_ROOT", "").strip()
_BASE         = _VAULT if _VAULT else os.path.join(_PROJECT_ROOT, "assets")

# ── Asset directories ─────────────────────────────────────────────────────────
AUDIO_DIR        = os.path.join(_BASE, "audio")
PANELS_DIR       = os.path.join(_BASE, "panels")
OUTPUT_DIR       = os.path.join(_BASE, "output")
THUMBNAILS_DIR   = os.path.join(_BASE, "thumbnails")
MUSIC_DIR        = os.path.join(_BASE, "music")
VOICE_SAMPLES_DIR= os.path.join(_BASE, "voice_samples")
SCRIPT_OUTPUT_DIR= os.path.join(_BASE, "script_output")
IMAGES_DIR       = os.path.join(_BASE, "images")

# ── Auto-create all directories ───────────────────────────────────────────────
for _d in [AUDIO_DIR, PANELS_DIR, OUTPUT_DIR, THUMBNAILS_DIR,
           MUSIC_DIR, VOICE_SAMPLES_DIR, SCRIPT_OUTPUT_DIR, IMAGES_DIR]:
    os.makedirs(_d, exist_ok=True)


def get_base():
    return _BASE


def summary():
    print(f"[Paths] Base: {_BASE}")
    print(f"[Paths] Audio:     {AUDIO_DIR}")
    print(f"[Paths] Panels:    {PANELS_DIR}")
    print(f"[Paths] Output:    {OUTPUT_DIR}")
    print(f"[Paths] Thumbnails:{THUMBNAILS_DIR}")
    print(f"[Paths] Music:     {MUSIC_DIR}")
    print(f"[Paths] Scripts:   {SCRIPT_OUTPUT_DIR}")
