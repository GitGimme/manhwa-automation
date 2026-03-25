"""
checkpoint.py
Saves and restores pipeline progress so a crash or interruption
can be resumed exactly where it left off.

Checkpoint file: config/checkpoint.json
Structure:
{
  "run_id":         "abc12345",
  "manhwa_title":   "Solo Leveling",
  "start_chapter":  1,
  "chapters_used":  [1, 2, 3],
  "step":           "audio",        <- last completed step
  "scenes":         [...],          <- all scene dicts (panel_path + narration)
  "audio_paths":    [...],          <- generated audio file paths
  "final_video":    null or path,
  "longform_url":   null or url,
  "clips":          [],
  "shorts_urls":    [],
  "tiktok_count":   0,
  "music_path":     null or path
}

Steps in order:
  panels   -> scripts -> audio -> music -> video -> uploaded_long -> uploaded_clips
"""

import os
import json

CHECKPOINT_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "checkpoint.json")


def save(data: dict):
    """Save checkpoint dict to disk."""
    os.makedirs(os.path.dirname(CHECKPOINT_PATH), exist_ok=True)
    with open(CHECKPOINT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


def load() -> dict | None:
    """Load checkpoint if it exists, else return None."""
    if not os.path.exists(CHECKPOINT_PATH):
        return None
    try:
        with open(CHECKPOINT_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def clear():
    """Delete checkpoint after a successful run."""
    if os.path.exists(CHECKPOINT_PATH):
        os.remove(CHECKPOINT_PATH)
        print("[Checkpoint] ✅ Cleared.")


def exists() -> bool:
    return os.path.exists(CHECKPOINT_PATH)


def matches(manhwa_title: str, start_chapter: int, cp: dict) -> bool:
    """Check if an existing checkpoint is for the same manhwa + chapter."""
    return (
        cp is not None
        and cp.get("manhwa_title") == manhwa_title
        and cp.get("start_chapter") == start_chapter
    )


def completed_step(cp: dict, step: str) -> bool:
    """Check if a given step was already completed in the checkpoint."""
    steps_order = ["panels", "scripts", "audio", "music", "video",
                   "uploaded_long", "uploaded_clips", "done"]
    cp_step = cp.get("step", "")
    if cp_step not in steps_order or step not in steps_order:
        return False
    return steps_order.index(cp_step) >= steps_order.index(step)
