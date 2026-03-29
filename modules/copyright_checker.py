"""
copyright_checker.py
Checks whether a YouTube video is safe to use as background music.

A video is considered safe when:
- Not licensed content (no Content ID)
- License is Creative Commons
- No content rating flags

NCS tracks always skip this check (they are explicitly no-copyright).
"""

import os
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")


def check_video_copyright(video_id):
    """
    Check if a YouTube video is safe (CC licensed, no Content ID claims).
    Returns True if safe to use, False if claimed or restricted.
    Returns False if API key is missing (conservative default).
    """
    if not YOUTUBE_API_KEY or not video_id:
        return False

    try:
        from googleapiclient.discovery import build
        youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

        response = youtube.videos().list(
            part="contentDetails,status",
            id=video_id,
        ).execute()

        if not response.get("items"):
            return False

        item = response["items"][0]
        is_safe = (
            not item["contentDetails"].get("licensedContent", True)
            and item["status"].get("license") == "creativeCommon"
            and not item["contentDetails"].get("contentRating", {})
        )
        return is_safe

    except Exception as e:
        print(f"  [Copyright] Check error for {video_id}: {e}")
        return False


def extract_video_id(url):
    """Extract YouTube video ID from a URL."""
    import re
    patterns = [
        r"(?:v=|youtu\.be/|/v/|/embed/)([A-Za-z0-9_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None
