"""
music_fetcher.py
Fetches background music from Freesound API.
Same as Shorts version but genre tuned for manhwa (epic, orchestral, action).
"""

import os
import time
import requests
from groq import Groq
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

FREESOUND_API_KEY = os.getenv("FREESOUND_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

from modules.paths import MUSIC_DIR
os.makedirs(MUSIC_DIR, exist_ok=True)

# Manhwa-appropriate fallback genres
MANHWA_GENRES = ["epic orchestral", "dark fantasy", "action cinematic", "anime battle music", "dramatic instrumental"]


def _pick_genre(manhwa_title, chapter_summary):
    """Use Groq to pick the best music genre for the chapter mood."""
    try:
        client = Groq(api_key=GROQ_API_KEY)
        response = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{
                "role": "user",
                "content": f"Pick ONE music genre keyword for background music for a manhwa recap video about '{manhwa_title}'. Chapter summary: {chapter_summary[:200]}. Choose from: epic orchestral, dark fantasy, action cinematic, anime instrumental, dramatic fantasy, suspense, adventure. Reply with ONLY the genre, nothing else."
            }],
            max_tokens=10
        )
        return response.choices[0].message.content.strip().lower()
    except Exception:
        return "epic orchestral"


def _search_freesound(query, run_id):
    """Search Freesound and download first suitable result."""
    url = "https://freesound.org/apiv2/search/text/"
    params = {
        "query": query,
        "token": FREESOUND_API_KEY,
        "filter": "duration:[60 TO 600] type:mp3",
        "fields": "id,name,previews,duration",
        "page_size": 5
    }
    response = requests.get(url, params=params, timeout=30)
    response.raise_for_status()
    results = response.json().get("results", [])

    for result in results:
        preview_url = result.get("previews", {}).get("preview-hq-mp3")
        if not preview_url:
            continue
        try:
            audio_response = requests.get(
                preview_url,
                headers={"Authorization": f"Token {FREESOUND_API_KEY}"},
                timeout=30
            )
            audio_response.raise_for_status()
            music_path = os.path.join(MUSIC_DIR, f"{run_id}_music.mp3")
            with open(music_path, "wb") as f:
                f.write(audio_response.content)
            print(f"[Music] Downloaded: {result['name']}")
            return music_path
        except Exception as e:
            print(f"[Music] Download failed for {result['name']}: {e}")
            continue
    return None


def fetch_music(manhwa_title, chapter_summary, run_id):
    """
    Fetch background music for a manhwa chapter.
    Returns path to music file or None.
    """
    genre = _pick_genre(manhwa_title, chapter_summary)
    print(f"[Music] Picked genre: {genre}")

    queries = [
        f"{genre} music",
        f"epic fantasy instrumental",
        f"dramatic orchestral background",
        f"anime action music",
        f"cinematic instrumental"
    ]

    for query in queries:
        print(f"[Music] Searching Freesound: '{query}'...")
        try:
            path = _search_freesound(query, run_id)
            if path:
                return path
        except Exception as e:
            print(f"[Music] Search failed: {e}")
        time.sleep(1)

    print("[Music] Could not find music. Continuing without.")
    return None
