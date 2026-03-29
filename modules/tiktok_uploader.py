"""
tiktok_uploader.py
Queues vertical clips for TikTok upload via a per-chapter queue file.

Queue file: assets/output/{manhwa}/ch{NNN}/tiktok_queue.txt
Format per line: {video_path}|{caption}|{hashtags}|{timestamp}

# TODO: TikTok API integration — replace queue_clip() with direct upload
#       once TikTok Content Posting API credentials are available.
"""

import os
from datetime import datetime
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

HASHTAGS = "#manhwa #anime #sololeveling #shorts #manwharecap #fyp #viral"


# ── Queue helpers ─────────────────────────────────────────────────────────────

def queue_clip(video_path, caption, manhwa, chapter_number):
    """
    Append a vertical clip to the chapter TikTok queue file.
    Returns True on success, False on failure.
    """
    try:
        from modules.paths import chapter_output_dir
    except ImportError:
        from paths import chapter_output_dir

    queue_dir  = chapter_output_dir(manhwa["title"], chapter_number)
    queue_file = os.path.join(queue_dir, "tiktok_queue.txt")
    os.makedirs(queue_dir, exist_ok=True)

    timestamp = datetime.now().isoformat()
    line      = f"{video_path}|{caption}|{HASHTAGS}|{timestamp}\n"

    try:
        with open(queue_file, "a") as f:
            f.write(line)
        return True
    except Exception as e:
        print(f"[TikTok] Queue write error: {e}")
        return False


def queue_clips_for_chapter(video_paths, manhwa, chapter_number):
    """
    Queue multiple vertical clips for a chapter.
    Prints summary. Returns count of queued clips.
    """
    if not video_paths:
        return 0

    try:
        from modules.paths import chapter_output_dir
    except ImportError:
        from paths import chapter_output_dir

    queue_dir  = chapter_output_dir(manhwa["title"], chapter_number)
    queue_file = os.path.join(queue_dir, "tiktok_queue.txt")
    os.makedirs(queue_dir, exist_ok=True)

    count = 0
    for i, video_path in enumerate(video_paths):
        caption   = f"{manhwa['title']} Ch.{chapter_number} Recap #{i + 1} {HASHTAGS}"
        timestamp = datetime.now().isoformat()
        line      = f"{video_path}|{caption}|{HASHTAGS}|{timestamp}\n"
        try:
            with open(queue_file, "a") as f:
                f.write(line)
            count += 1
        except Exception as e:
            print(f"[TikTok] Queue write error: {e}")

    print(f"[TikTok] {count} clips queued → {queue_file}")
    return count


# ── Legacy compatibility ──────────────────────────────────────────────────────

def upload_to_tiktok(video_path, manhwa, chapter_number, part_number=None,
                     total_parts=None):
    """Legacy wrapper."""
    return upload_clip(video_path, manhwa, chapter_number,
                       part_number or 1, total_parts or 1)


def upload_clip(video_path, manhwa, chapter_number, clip_number, total_clips):
    """
    Queue one clip for TikTok (replaces live upload).
    Returns True when successfully added to queue.
    """
    caption = (
        f"{manhwa['title']} Ch.{chapter_number} Recap "
        f"#{clip_number} {HASHTAGS}"
    )
    ok = queue_clip(video_path, caption, manhwa, chapter_number)
    if ok:
        print(f"[TikTok] Clip {clip_number} queued.")
    return ok
