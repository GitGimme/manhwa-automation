"""
tiktok_uploader.py
Uploads manhwa recap clips to TikTok using session cookies.
Requires: pip install tiktok-uploader && playwright install chrome
Requires: config/tiktok_cookies.txt (exported from Chrome)
"""

import os
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

COOKIES_FILE = os.path.join(os.path.dirname(__file__), "..", "config", "tiktok_cookies.txt")


def upload_to_tiktok(video_path, manhwa, chapter_number, part_number=None, total_parts=None):
    """Legacy wrapper — calls upload_clip internally."""
    clip_num = part_number or 1
    total = total_parts or 1
    return upload_clip(video_path, manhwa, chapter_number, clip_num, total)


def upload_clip(video_path, manhwa, chapter_number, clip_number, total_clips):
    """
    Upload a 30-second clip to TikTok.
    Returns True on success, False on failure.
    """
    if not os.path.exists(COOKIES_FILE):
        print(f"[TikTok] Cookies file not found at {COOKIES_FILE}. Skipping.")
        return False

    try:
        from tiktok_uploader.upload import upload_video

        hashtags = "#manhwa #manhwarecap #webtoon #anime #fyp #viral #shorts #storytime"
        title = (
            f"{manhwa['title']} Ch.{chapter_number} Recap "
            f"Clip {clip_number}/{total_clips} {hashtags}"
        )[:150]  # TikTok title limit

        print(f"[TikTok] Uploading clip {clip_number}/{total_clips}...")
        upload_video(
            filename=video_path,
            description=title,
            cookies=COOKIES_FILE
        )
        print(f"[TikTok] ✅ Clip {clip_number} uploaded.")
        return True

    except ImportError:
        print("[TikTok] tiktok-uploader not installed. Run: pip install tiktok-uploader && playwright install chrome")
        return False
    except Exception as e:
        print(f"[TikTok] Clip {clip_number} upload failed: {e}")
        return False
