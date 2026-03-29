"""
music_fetcher.py
Fetches background music from NCS (No Copyright Sounds) via yt-dlp.

Primary source: NCS YouTube channel (always copyright-safe).
Fallback: yt-dlp search for NCS tracks by genre keyword.
Caches by genre — re-uses existing file if present.

Genre map:
  action   → "NCS epic action music"
  dramatic → "NCS dramatic orchestral music"
  emotional → "NCS emotional piano music"
"""

import os
import glob
import subprocess
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

try:
    from modules.paths import MUSIC_DIR
except ImportError:
    from paths import MUSIC_DIR
os.makedirs(MUSIC_DIR, exist_ok=True)

NCS_CHANNEL = "https://www.youtube.com/c/NoCopyrightSounds"

GENRE_SEARCH_MAP = {
    "action":   "NCS epic action music",
    "dramatic": "NCS dramatic orchestral music",
    "emotional": "NCS emotional piano music",
}


def _pick_genre(manhwa_title, chapter_summary):
    """Use Groq to pick best genre (action / dramatic / emotional)."""
    if not GROQ_API_KEY:
        return "action"
    try:
        from groq import Groq
        client   = Groq(api_key=GROQ_API_KEY)
        response = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{
                "role": "user",
                "content": (
                    f"Pick ONE genre from [action, dramatic, emotional] for background "
                    f"music for a manhwa recap about '{manhwa_title}'. "
                    f"Chapter summary: {chapter_summary[:200]}. "
                    "Reply with ONLY the genre word, nothing else."
                ),
            }],
            max_tokens=10,
        )
        genre = response.choices[0].message.content.strip().lower()
        return genre if genre in GENRE_SEARCH_MAP else "action"
    except Exception:
        return "action"


def _ytdlp_from_channel(genre):
    """Download one track from the NCS channel. Returns path or None."""
    out_template = os.path.join(MUSIC_DIR, f"ncs_{genre}.%(ext)s")
    cmd = [
        "yt-dlp",
        NCS_CHANNEL,
        "--match-filter", "duration < 300",
        "--extract-audio",
        "--audio-format", "mp3",
        "--audio-quality", "128k",
        "--playlist-items", "1",
        "--output", out_template,
        "--quiet",
        "--no-warnings",
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception as e:
        print(f"[Music] NCS channel error: {e}")
        return None

    # Find result
    mp3 = os.path.join(MUSIC_DIR, f"ncs_{genre}.mp3")
    if os.path.exists(mp3) and os.path.getsize(mp3) > 10_000:
        return mp3
    matches = glob.glob(os.path.join(MUSIC_DIR, f"ncs_{genre}.*"))
    return matches[0] if matches else None


def _ytdlp_search(search_term, run_id):
    """Search YouTube for an NCS track. Returns path or None."""
    out_template = os.path.join(MUSIC_DIR, f"ncs_search_{run_id}.%(ext)s")
    cmd = [
        "yt-dlp",
        f"ytsearch1:{search_term}",
        "--extract-audio",
        "--audio-format", "mp3",
        "--audio-quality", "128k",
        "--output", out_template,
        "--quiet",
        "--no-warnings",
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception as e:
        print(f"[Music] Search error: {e}")
        return None

    mp3 = os.path.join(MUSIC_DIR, f"ncs_search_{run_id}.mp3")
    if os.path.exists(mp3) and os.path.getsize(mp3) > 10_000:
        return mp3
    matches = glob.glob(os.path.join(MUSIC_DIR, f"ncs_search_{run_id}.*"))
    return matches[0] if matches else None


def fetch_music(manhwa_title, chapter_summary, run_id):
    """
    Fetch NCS background music for a chapter.
    Returns local MP3 path, or None if all sources fail.
    NCS tracks skip copyright check.
    """
    genre = _pick_genre(manhwa_title, chapter_summary)
    print(f"[Music] Picked genre: {genre}")

    # Cache hit
    cache = os.path.join(MUSIC_DIR, f"ncs_{genre}.mp3")
    if os.path.exists(cache) and os.path.getsize(cache) > 10_000:
        print(f"[Music] Cache hit: ncs_{genre}.mp3")
        return cache

    # Primary: NCS channel
    print("[Music] Downloading from NCS channel...")
    result = _ytdlp_from_channel(genre)
    if result:
        print(f"[Music] NCS ✅  {os.path.basename(result)}")
        return result

    # Fallback: search
    search = GENRE_SEARCH_MAP.get(genre, "NCS epic action music")
    print(f"[Music] Fallback search: '{search}'...")
    result = _ytdlp_search(search, run_id)
    if result:
        print(f"[Music] Search ✅  {os.path.basename(result)}")
        return result

    print("[Music] Could not find music. Continuing without.")
    return None
