"""
character_tracker.py

Analyzes manhwa panels to identify and track recurring characters.
Uses Claude vision to detect characters in each panel and builds
a persistent character registry per manhwa.

Features:
- Identifies main characters from panel descriptions
- Tracks which chapters/panels each character appears in
- Provides character context to the script generator
- Saves character data to vault for reuse

Usage:
    from modules.character_tracker import get_chapter_characters, get_character_context
"""

import os
import json
import base64
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

try:
    from modules.paths import SCRIPT_OUTPUT_DIR
except ImportError:
    SCRIPT_OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "script_output")
os.makedirs(SCRIPT_OUTPUT_DIR, exist_ok=True)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")


# ── Character registry ────────────────────────────────────────────────────────

def _registry_path(manhwa_title):
    safe = manhwa_title.lower().replace(" ", "_").replace("'", "").replace(".", "")
    return os.path.join(SCRIPT_OUTPUT_DIR, f"{safe}_characters.json")


def load_registry(manhwa_title):
    """Load existing character registry for a manhwa."""
    path = _registry_path(manhwa_title)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"manhwa": manhwa_title, "characters": {}}


def save_registry(manhwa_title, registry):
    """Save character registry to disk."""
    path = _registry_path(manhwa_title)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(registry, f, indent=2, ensure_ascii=False)


# ── Claude vision character detection ────────────────────────────────────────

def _encode(path):
    with open(path, "rb") as f:
        data = f.read()
    ext  = os.path.splitext(path)[1].lower().lstrip(".")
    mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg",
            "png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
    return base64.b64encode(data).decode(), mime


def identify_characters_in_panels(panel_paths, manhwa_title, chapter_number, existing_registry=None):
    """
    Use Claude vision to identify characters across a set of panels.
    Matches against existing known characters and adds new ones.

    Returns updated registry dict.
    """
    if not ANTHROPIC_API_KEY:
        print("[CharTracker] No ANTHROPIC_API_KEY — skipping character detection")
        return existing_registry or load_registry(manhwa_title)

    import anthropic
    client   = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    registry = existing_registry or load_registry(manhwa_title)

    # Build known characters summary for context
    known = registry.get("characters", {})
    known_summary = ""
    if known:
        known_summary = "KNOWN CHARACTERS:\n"
        for name, info in known.items():
            known_summary += f"- {name}: {info.get('description', 'no description')}\n"

    # Sample panels — every 3rd to keep API cost low
    sampled = panel_paths[::3] + panel_paths[-3:]
    sampled = list(dict.fromkeys(sampled))  # dedupe
    sampled = sampled[:15]  # max 15 panels per call

    print(f"[CharTracker] Analyzing {len(sampled)} panels for Ch.{chapter_number}...")

    content = []
    for i, path in enumerate(sampled):
        if not os.path.exists(path):
            continue
        b64, mime = _encode(path)
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": b64}
        })
        content.append({
            "type": "text",
            "text": f"Panel {i+1}"
        })

    content.append({
        "type": "text",
        "text": (
            f"You are analyzing panels from the manhwa '{manhwa_title}' Chapter {chapter_number}.\n\n"
            f"{known_summary}\n"
            f"Look at all panels above and identify every distinct character you can see.\n\n"
            f"For each character provide:\n"
            f"- NAME: their name if known from dialogue/context, or a descriptive label "
            f"(e.g. 'Black-haired protagonist', 'Silver-haired woman', 'Old bearded man')\n"
            f"- DESCRIPTION: physical appearance — hair color, eye color, clothing, distinguishing features\n"
            f"- ROLE: protagonist / antagonist / side character / unknown\n"
            f"- PANELS: which panel numbers they appear in\n"
            f"- IS_NEW: true if not in the known characters list above, false if they match a known character\n\n"
            f"FORMAT — one character per block:\n"
            f"NAME: [name or label]\n"
            f"DESCRIPTION: [appearance]\n"
            f"ROLE: [role]\n"
            f"PANELS: [list of panel numbers]\n"
            f"IS_NEW: [true/false]\n"
            f"---\n\n"
            f"Only include characters with clear visual presence. Skip background crowd members."
        )
    })

    try:
        resp = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=1500,
            messages=[{"role": "user", "content": content}]
        )
        text = resp.content[0].text.strip()
        _parse_and_update_registry(text, registry, chapter_number)
        save_registry(manhwa_title, registry)
        char_count = len(registry["characters"])
        print(f"[CharTracker] Registry updated: {char_count} characters tracked")
        return registry

    except Exception as e:
        print(f"[CharTracker] Detection failed: {e}")
        return registry


def _parse_and_update_registry(text, registry, chapter_number):
    """Parse Claude's character response and update registry."""
    blocks = text.split("---")
    for block in blocks:
        block = block.strip()
        if not block:
            continue

        lines = {}
        for line in block.split("\n"):
            if ":" in line:
                key, _, val = line.partition(":")
                lines[key.strip().upper()] = val.strip()

        name = lines.get("NAME", "").strip()
        if not name:
            continue

        desc    = lines.get("DESCRIPTION", "")
        role    = lines.get("ROLE", "unknown").lower()
        is_new  = lines.get("IS_NEW", "true").lower() == "true"
        panels  = lines.get("PANELS", "")

        if name not in registry["characters"]:
            registry["characters"][name] = {
                "description": desc,
                "role":        role,
                "first_seen":  chapter_number,
                "chapters":    [],
                "appearances": 0,
            }

        char = registry["characters"][name]
        if chapter_number not in char["chapters"]:
            char["chapters"].append(chapter_number)
        char["appearances"] = char.get("appearances", 0) + 1
        if desc and not char.get("description"):
            char["description"] = desc
        if role != "unknown":
            char["role"] = role


# ── Context builder for script generation ────────────────────────────────────

def get_character_context(manhwa_title, chapter_number):
    """
    Returns a formatted string of known characters for the script generator.
    Helps Claude write more consistent character names and descriptions.
    """
    registry = load_registry(manhwa_title)
    chars    = registry.get("characters", {})

    if not chars:
        return ""

    # Sort by appearances (most seen first)
    sorted_chars = sorted(chars.items(),
                          key=lambda x: x[1].get("appearances", 0),
                          reverse=True)

    lines = [f"KNOWN CHARACTERS IN {manhwa_title.upper()}:"]
    for name, info in sorted_chars[:10]:  # top 10 most seen
        role = info.get("role", "unknown")
        desc = info.get("description", "")
        seen = info.get("chapters", [])
        line = f"- {name} ({role})"
        if desc:
            line += f": {desc}"
        if seen:
            line += f" [seen in ch. {', '.join(str(c) for c in seen[:5])}]"
        lines.append(line)

    return "\n".join(lines)


def get_chapter_characters(manhwa_title, chapter_number):
    """
    Get characters that appeared in a specific chapter.
    Returns list of (name, info) tuples.
    """
    registry = load_registry(manhwa_title)
    chars    = registry.get("characters", {})
    return [
        (name, info)
        for name, info in chars.items()
        if chapter_number in info.get("chapters", [])
    ]


def print_registry(manhwa_title):
    """Print the full character registry for a manhwa."""
    registry = load_registry(manhwa_title)
    chars    = registry.get("characters", {})

    if not chars:
        print(f"No characters tracked for {manhwa_title}")
        return

    print(f"\nCharacter Registry: {manhwa_title}")
    print("=" * 50)
    for name, info in sorted(chars.items(),
                              key=lambda x: x[1].get("appearances", 0),
                              reverse=True):
        print(f"\n{name} ({info.get('role', 'unknown')})")
        print(f"  Description: {info.get('description', 'N/A')}")
        print(f"  First seen:  Ch.{info.get('first_seen', '?')}")
        print(f"  Chapters:    {info.get('chapters', [])}")
        print(f"  Appearances: {info.get('appearances', 0)}")
