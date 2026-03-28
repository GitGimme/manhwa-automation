"""
chapter_summarizer.py

Two-pass system per panel:
  Pass 1 (Vision): Groq llama-3.2-11b-vision-preview — reads panel, extracts
                   ALL dialogue (translated to English), scene, characters
  Pass 2 (Narration): Groq llama-3.1-8b-instant — writes hype YouTube recap
                      narration based on what happened in the panel

Both models have 500k tokens/day free on Groq — plenty for multiple runs.
"""

import os
import json
import base64
import time
import re
import random
from groq import Groq
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

GROQ_API_KEY    = os.getenv("GROQ_API_KEY")

VISION_MODEL    = "meta-llama/llama-4-scout-17b-16e-instruct"  # current Groq vision model
NARRATION_MODEL = "llama-3.1-8b-instant"            # 500k TPD free

# Rate limits (free tier)
# Vision:    30 RPM, 6k TPM — we stay safe with 3s between vision calls
# Narration: 30 RPM, 6k TPM — 2s between narration calls
VISION_DELAY    = 3.0
NARRATION_DELAY = 2.0

_last_vision_call    = 0.0
_last_narration_call = 0.0


# ── Client ────────────────────────────────────────────────────────────────────

_groq_client = None

def _get_client():
    global _groq_client
    if _groq_client is None:
        if not GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY not set in config/.env")
        _groq_client = Groq(api_key=GROQ_API_KEY)
    return _groq_client


# ── Helpers ───────────────────────────────────────────────────────────────────

def _encode_image(image_path):
    with open(image_path, "rb") as f:
        data = f.read()
    ext  = os.path.splitext(image_path)[1].lower().lstrip(".")
    mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg",
            "png": "image/png",  "webp": "image/webp"}.get(ext, "image/jpeg")
    return base64.b64encode(data).decode("utf-8"), mime


def _parse_wait(err_str):
    match = re.search("try again in ([0-9]+)m([0-9.]+)s", err_str)
    if match:
        return int(match.group(1)) * 60 + float(match.group(2)) + 5
    match2 = re.search("please try again in ([0-9.]+)s", err_str.lower())
    if match2:
        return float(match2.group(1)) + 2
    return 65


def _throttle_vision():
    global _last_vision_call
    elapsed = time.time() - _last_vision_call
    if elapsed < VISION_DELAY:
        time.sleep(VISION_DELAY - elapsed)
    _last_vision_call = time.time()


def _throttle_narration():
    global _last_narration_call
    elapsed = time.time() - _last_narration_call
    if elapsed < NARRATION_DELAY:
        time.sleep(NARRATION_DELAY - elapsed)
    _last_narration_call = time.time()


# ── Vision pass ───────────────────────────────────────────────────────────────

def _vision_read_panel(panel_path, panel_index, retries=2):
    """
    Read a manhwa panel — extract all dialogue (translated to English),
    describe the action, characters, and expressions.
    """
    _throttle_vision()

    prompt = (
        "You are reading a manhwa (Korean comic) panel. Extract everything from it.\n\n"
        "DO THIS:\n"
        "1. Read every speech bubble, thought bubble, narration box, and sound effect. "
        "TRANSLATE them ALL to English no matter what language they are in. "
        "List each one as: Speaker: [text]  or  Narration: [text]  or  SFX: [text]\n"
        "2. Describe what is physically happening — who is doing what to whom\n"
        "3. Describe character expressions and body language\n"
        "4. Note important visual details (new character, transformation, attack, reveal)\n\n"
        "DO NOT describe art style, panel layout, or comic format.\n"
        "If there is no text say NO DIALOGUE and describe the action.\n"
        "Be thorough — every word of dialogue matters."
    )

    try:
        b64, mime = _encode_image(panel_path)
        client = _get_client()
        response = client.chat.completions.create(
            model=VISION_MODEL,
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + b64}},
                {"type": "text", "text": prompt}
            ]}],
            max_tokens=500,
            temperature=0.1
        )
        return response.choices[0].message.content.strip()

    except Exception as e:
        err = str(e)
        if ("rate_limit_exceeded" in err or "429" in err) and retries > 0:
            wait = _parse_wait(err)
            print("  [Vision] Rate limited — waiting " + str(int(wait)) + "s...")
            time.sleep(wait)
            return _vision_read_panel(panel_path, panel_index, retries - 1)
        print("  [Vision] Failed panel " + str(panel_index + 1) + ": " + err[:120])
        return None


# ── Narration pass ────────────────────────────────────────────────────────────

def _write_narration(panel_data, manhwa, chapter_number, panel_index,
                     total_panels, story_context, chapters_in_video, retries=2):
    """
    Write hype YouTube recap narration based on what happened in the panel.
    The narrator has READ the chapter and is reacting to it — not describing images.
    """
    _throttle_narration()

    is_very_first = (panel_index == 0 and chapter_number == chapters_in_video[0])
    is_very_last  = (panel_index == total_panels - 1 and chapter_number == chapters_in_video[-1])
    is_ch_start   = (panel_index == 0 and not is_very_first)

    if is_very_first:
        position = (
            "This is the very first panel. Open with a hype YouTube intro — "
            "something like: Yo what is up everybody, today we are recapping "
            + manhwa["title"] + " and this story goes absolutely CRAZY. "
            "Then immediately recap what is happening."
        )
    elif is_ch_start:
        position = (
            "Chapter " + str(chapter_number) + " is starting. "
            "Quick one-liner like: Alright Chapter " + str(chapter_number) +
            " let us GO — then immediately get into the recap."
        )
    elif is_very_last:
        position = (
            "This is the FINAL panel of the whole video. "
            "Recap it, react to the cliffhanger, then close with a hype outro "
            "making them desperate to know what happens next. "
            "End with a subscribe and like call to action."
        )
    else:
        position = "Continue the recap naturally. Keep the energy up."

    context = story_context if story_context else "This is the very start of the story."

    # Get character context if available
    char_info = ""
    try:
        from modules.character_tracker import get_character_context
        char_info = get_character_context(manhwa["title"], chapter_number)
    except Exception:
        pass

    prompt = (
        "You are a YouTube manhwa recap narrator with serious energy. "
        "You talk like you just READ this chapter and are hyping it up for your audience.\n\n"
        "MANHWA: " + manhwa["title"] + "\n"
        "CHAPTER: " + str(chapter_number) + "\n"
        "PANEL: " + str(panel_index + 1) + " of " + str(total_panels) + "\n\n"
        "WHAT THIS PANEL CONTAINS:\n" + panel_data + "\n\n"
        "STORY SO FAR:\n" + context + "\n\n"
        + (f"CHARACTER REFERENCE:\n{char_info}\n\n" if char_info else "")
        + "POSITION: " + position + "\n\n"
        "RULES:\n"
        "- You are RECAPPING the story not describing images\n"
        "- Use character NAMES from the character reference above when possible\n"
        "- Think: 'And then he said this' NOT 'In this panel a character says'\n"
        "- Quote dialogue directly and react: He looked him dead in the eyes and said [quote]. BRO.\n"
        "- React like the story events are wild because they are\n"
        "- Use: yo, bro, wait, NAH, okay okay, hold on, I am not gonna lie\n"
        "- Mild swears for big moments only: damn, hell, what the hell, oh shit\n"
        "- 5 to 8 sentences, punchy not padded\n"
        "- NO phrases: in this panel, the image shows, we can see, the artwork depicts\n"
        "- NO markdown bullets or headers — pure spoken narration only\n\n"
        "BAD: In this panel we see the protagonist standing before his enemy.\n"
        "GOOD: And he just WALKS UP. No hesitation. Looks the strongest hunter "
        "in the country dead in the face and does not even flinch. Bro said choose your next words carefully.\n\n"
        "Write the narration now:"
    )

    try:
        client = _get_client()
        response = client.chat.completions.create(
            model=NARRATION_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=600,
            temperature=0.93
        )
        return response.choices[0].message.content.strip()

    except Exception as e:
        err = str(e)
        if ("rate_limit_exceeded" in err or "429" in err) and retries > 0:
            wait = _parse_wait(err)
            print("  [Narrator] Rate limited — waiting " + str(int(wait)) + "s...")
            time.sleep(wait)
            return _write_narration(panel_data, manhwa, chapter_number, panel_index,
                                    total_panels, story_context, chapters_in_video, retries - 1)
        print("  [Narrator] Failed panel " + str(panel_index + 1) + ": " + err[:120])
        return None


# ── Context builder ───────────────────────────────────────────────────────────

def _build_story_context(scenes, max_chars=400):
    if not scenes:
        return ""
    recent = scenes[-3:]
    parts  = [s.get("description", "")[:120] for s in recent if s.get("description")]
    return " ... ".join(parts)[-max_chars:]


# ── Main entry point ──────────────────────────────────────────────────────────

def generate_chapter_script(manhwa, chapter_number, panel_paths, chapters_in_video=None):
    """
    For each panel: read it (vision) then write recap narration.

    Returns list of scene dicts:
        [{"panel_path": str, "narration": str, "description": str}]
    """
    if not panel_paths:
        print("[Summarizer] No panels provided.")
        return []

    if chapters_in_video is None:
        chapters_in_video = [chapter_number]

    if not GROQ_API_KEY:
        print("[Summarizer] ERROR: GROQ_API_KEY not set in config/.env")
        return []

    manhwa_title = manhwa["title"] if isinstance(manhwa, dict) else manhwa

    # Load character context from tracker
    char_context = ""
    try:
        from modules.character_tracker import (
            identify_characters_in_panels,
            get_character_context
        )
        # Run character detection on this chapter's panels
        identify_characters_in_panels(panel_paths, manhwa_title, chapter_number)
        char_context = get_character_context(manhwa_title, chapter_number)
        if char_context:
            print(f"[Summarizer] Character context loaded ({len(char_context)} chars)")
    except Exception as e:
        print(f"[Summarizer] Character tracking skipped: {e}")

    total  = len(panel_paths)
    scenes = []

    transitions = [
        "And then — ", "But here is where it gets crazy — ",
        "So now — ", "Right after that — ", "And bro — ",
        "Now watch this — ", "But THEN — ", "Okay so — ",
        "Meanwhile — ", "And this is the part — "
    ]

    print("[Summarizer] Provider: Groq (" + VISION_MODEL + " + " + NARRATION_MODEL + ")")
    print("[Summarizer] " + str(total) + " panels — " + manhwa["title"] + " Ch." + str(chapter_number))

    for i, panel_path in enumerate(panel_paths):
        print("\n  Panel " + str(i + 1) + "/" + str(total) + ": " + os.path.basename(panel_path))

        # Pass 1: Vision
        print("  -> Reading panel...")
        panel_data = _vision_read_panel(panel_path, i)
        if not panel_data:
            print("  Warning: Vision failed — skipping panel")
            continue
        print("  -> " + panel_data[:100].replace("\n", " ") + "...")

        # Pass 2: Narration
        print("  -> Writing recap...")
        story_context = _build_story_context(scenes)
        narration = _write_narration(
            panel_data, manhwa, chapter_number,
            i, total, story_context, chapters_in_video
        )
        if not narration:
            print("  Warning: Narration failed — skipping panel")
            continue

        # Add transition connector between scenes
        if scenes:
            rng = random.Random(i * 17 + chapter_number)
            connector  = rng.choice(transitions)
            first_word = narration.split()[0].lower() if narration else ""
            skip_words = {"and", "but", "so", "now", "right", "okay",
                          "meanwhile", "then", "yo", "bro", "alright"}
            if first_word not in skip_words:
                narration = connector + narration

        scenes.append({
            "panel_path":  panel_path,
            "narration":   narration,
            "description": panel_data
        })

        print("  Done (" + str(len(narration.split())) + " words)")

    word_count = sum(len(s["narration"].split()) for s in scenes)
    minutes    = round(word_count / 150, 1)
    print("\n[Summarizer] " + str(len(scenes)) + "/" + str(total) + " panels scripted.")
    print("  ~" + str(word_count) + " words / ~" + str(minutes) + " min audio")

    # ── Save scene_map.json ───────────────────────────────────────────────────
    try:
        from modules.paths import chapter_output_dir
        out_dir = chapter_output_dir(manhwa_title, chapter_number)
        os.makedirs(out_dir, exist_ok=True)
        scene_map = []
        for i, scene in enumerate(scenes):
            scene_map.append({
                "panel":             os.path.basename(scene["panel_path"]),
                "panel_index":       i,
                "vision_description": scene.get("description", ""),
                "narration":         scene["narration"],
                "audio":             f"scene_{i:02d}.wav",
            })
        map_path = os.path.join(out_dir, "scene_map.json")
        with open(map_path, "w", encoding="utf-8") as f:
            json.dump(scene_map, f, indent=2, ensure_ascii=False)
        print(f"[Summarizer] scene_map.json saved → {map_path}")
    except Exception as e:
        print(f"[Summarizer] scene_map.json save failed: {e}")

    return scenes
