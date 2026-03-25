"""
chapter_tracker.py
Manages the manhwa rotation queue and tracks chapter progress.
Reads/writes config/chapter_tracker.json
"""

import os
import json

TRACKER_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "chapter_tracker.json")

# ─────────────────────────────────────────────────────────────────────────────
# MANHWA QUEUE  — verified MangaDex IDs as of March 2026
# Tower of God REMOVED — DMCA takedown on MangaDex, only 8 Arabic pages available
# ─────────────────────────────────────────────────────────────────────────────
MANHWA_QUEUE = [
    {
        "title": "Solo Leveling",
        "author": "Chugong",
        "artist": "DUBU (Redice Studio)",
        "total_chapters": 179,
        "genre": "Action, Fantasy, Adventure",
        "description": "In a world where hunters fight monsters in dungeons, the weakest hunter Sung Jinwoo gains a mysterious power that lets him level up without limits.",
        "limit": 50,
        "mangadex_id": "32d76d19-8a05-4db0-9fc2-e0b0648fe9d0",
        "start_chapter": 1
    },
    {
        "title": "Omniscient Reader's Viewpoint",
        "author": "Sing Shong",
        "artist": "Sleepy-C",
        "total_chapters": 175,
        "genre": "Action, Fantasy, Thriller",
        "description": "The only reader of a web novel finds himself inside its story when the apocalypse it described begins in real life.",
        "limit": 50,
        "mangadex_id": "9a414441-bbad-43f1-a3a7-dc262ca790a3",
        "start_chapter": 1
    },
    {
        "title": "Nano Machine",
        "author": "Hanjung Wolya",
        "artist": "Geumgang Bulgoe",
        "total_chapters": 220,
        "genre": "Martial Arts, Action, Fantasy",
        "description": "A descendant of the Demonic Cult receives a nano machine from a future descendant, gaining incredible martial arts abilities.",
        "limit": 50,
        "mangadex_id": "6e4805a6-75ab-462d-883c-4ddedb8e4df6",
        "start_chapter": 1
    },
    {
        "title": "Returner's Magic Should Be Special",
        "author": "Usonan",
        "artist": "Woo Seoha",
        "total_chapters": 250,
        "genre": "Fantasy, Action, Adventure",
        "description": "After surviving the Shadow Labyrinth, the world's most powerful mage returns to the past to prevent the catastrophe before it happens.",
        "limit": 50,
        "mangadex_id": "4038161d-3c5e-4507-b9c7-2dfbbca955ef",
        "start_chapter": 1
    },
    {
        "title": "The Beginning After the End",
        "author": "TurtleMe",
        "artist": "Fuyuki23",
        "total_chapters": 180,
        "genre": "Action, Fantasy, Adventure",
        "description": "King Grey reincarnates into a new world of magic and monsters, determined to find meaning beyond power and status.",
        "limit": 50,
        "mangadex_id": "641f5e28-ea44-4726-9c85-4f56c0cfb5a8",
        "start_chapter": 1
    }
]


def _load():
    if not os.path.exists(TRACKER_PATH):
        return {"manhwa_index": 0, "per_manhwa": {}}
    with open(TRACKER_PATH, "r") as f:
        return json.load(f)


def _save(data):
    os.makedirs(os.path.dirname(TRACKER_PATH), exist_ok=True)
    with open(TRACKER_PATH, "w") as f:
        json.dump(data, f, indent=2)


def get_current_manhwa_and_chapter():
    data  = _load()
    idx   = data.get("manhwa_index", 0) % len(MANHWA_QUEUE)
    manhwa = MANHWA_QUEUE[idx]
    key   = str(idx)
    per   = data.get("per_manhwa", {}).get(key, {})
    chapter       = per.get("chapter", manhwa["start_chapter"])
    chapters_done = per.get("chapters_done", 0)
    return manhwa, chapter, chapters_done


def advance_chapter():
    data  = _load()
    idx   = data.get("manhwa_index", 0) % len(MANHWA_QUEUE)
    manhwa = MANHWA_QUEUE[idx]
    key   = str(idx)
    per   = data.setdefault("per_manhwa", {}).setdefault(key, {
        "chapter": manhwa["start_chapter"], "chapters_done": 0
    })

    per["chapter"]       += 1
    per["chapters_done"] += 1

    # Rotate to next manhwa when limit reached
    if per["chapters_done"] >= manhwa["limit"]:
        print(f"[Tracker] ✅ Completed {manhwa['limit']} chapters of {manhwa['title']} — rotating")
        data["manhwa_index"] = (idx + 1) % len(MANHWA_QUEUE)

    _save(data)
    return per["chapter"], per["chapters_done"]



def get_full_state():
    """Returns full tracker state for main.py."""
    data          = _load()
    idx           = data.get("manhwa_index", 0) % len(MANHWA_QUEUE)
    manhwa        = MANHWA_QUEUE[idx]
    key           = str(idx)
    per           = data.get("per_manhwa", {}).get(key, {})
    chapter       = per.get("chapter", manhwa["start_chapter"])
    chapters_done = per.get("chapters_done", 0)
    return {
        "manhwa":        manhwa,
        "chapter":       chapter,
        "chapters_done": chapters_done,
        "limit":         manhwa["limit"],
        "queue_index":   idx,
    }


def reset_tracker():
    """Reset all progress — useful for testing."""
    _save({"manhwa_index": 0, "per_manhwa": {}})
    print("[Tracker] ✅ Reset complete")
