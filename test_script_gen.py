"""
test_script_gen.py  v3

Pipeline per chapter:
  1. Vision pass      — Groq llama-4-scout reads every panel image
  2. Event extraction — Claude Sonnet extracts story events from raw panel data
  3. Narration        — Claude Sonnet writes cinematic prose per event chunk

Multi-chapter loop:
  Keeps processing chapters until TARGET_WORDS is reached (~60 min audio).
  Chapters are read from CHAPTER_START onward, panels from assets/panels/<ch>/

Output:
  script_output/<title>_ch<N>_raw.txt
  script_output/<title>_ch<N>_events.txt
  script_output/<title>_multi_ch<S>-<E>_script.txt
"""

import os, sys, base64, time, re
from groq import Groq
import anthropic
from dotenv import load_dotenv

load_dotenv(os.path.join("config", ".env"))

# ── Config ────────────────────────────────────────────────────────────────────

GROQ_API_KEY      = os.getenv("GROQ_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

VISION_MODEL    = "meta-llama/llama-4-scout-17b-16e-instruct"
NARRATION_MODEL = "claude-sonnet-4-5"

MANHWA_TITLE    = "Omniscient Reader's Viewpoint"
CHAPTER_START   = 1
MAX_CHAPTERS    = 7
TARGET_WORDS    = 9000
EVENTS_PER_PART = 4

import sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modules.paths import SCRIPT_OUTPUT_DIR as OUTPUT_DIR
os.makedirs(OUTPUT_DIR, exist_ok=True)

VISION_DELAY = 3.0
_lv = 0.0


# ── Utilities ─────────────────────────────────────────────────────────────────

def safe(title):
    return title.lower().replace(" ", "_").replace("'", "").replace(".", "")

def throttle_vision():
    global _lv
    elapsed = time.time() - _lv
    if elapsed < VISION_DELAY:
        time.sleep(VISION_DELAY - elapsed)
    _lv = time.time()

def parse_wait(err):
    m = re.search(r"try again in (\d+)m([0-9.]+)s", err)
    if m: return int(m.group(1)) * 60 + float(m.group(2)) + 5
    m2 = re.search(r"please try again in ([0-9.]+)s", err.lower())
    if m2: return float(m2.group(1)) + 2
    return 65

def encode_image(path):
    with open(path, "rb") as f:
        data = f.read()
    ext  = os.path.splitext(path)[1].lower().lstrip(".")
    mime = {"jpg":"image/jpeg","jpeg":"image/jpeg",
            "png":"image/png","webp":"image/webp"}.get(ext, "image/jpeg")
    return base64.b64encode(data).decode(), mime

def get_panels(d):
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    return sorted([f for f in os.listdir(d)
                   if os.path.splitext(f)[1].lower() in exts])

def find_manhwa_dir():
    """
    Find the manhwa folder under assets/panels/ by matching the title.
    Tries exact match first, then fuzzy (replace spaces with underscores, etc.)
    e.g. assets/panels/Omniscient_Reader_s_Viewpoint/
    """
    base = os.path.join("assets", "panels")
    if not os.path.isdir(base):
        return None

    # Normalize title for comparison
    def norm(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())

    target = norm(MANHWA_TITLE)

    for entry in os.listdir(base):
        full = os.path.join(base, entry)
        if os.path.isdir(full) and norm(entry) == target:
            return full

    return None

def find_chapter_dir(chapter):
    """
    Look for chapter folder inside the manhwa directory.
    Matches: ch001, ch01, ch1, 001, 01, 1
    """
    manhwa_dir = find_manhwa_dir()
    if not manhwa_dir:
        return None

    candidates = [
        os.path.join(manhwa_dir, f"ch{chapter:03d}"),
        os.path.join(manhwa_dir, f"ch{chapter:02d}"),
        os.path.join(manhwa_dir, f"ch{chapter}"),
        os.path.join(manhwa_dir, f"{chapter:03d}"),
        os.path.join(manhwa_dir, f"{chapter:02d}"),
        os.path.join(manhwa_dir, str(chapter)),
    ]
    for c in candidates:
        if os.path.isdir(c) and get_panels(c):
            return c
    return None

def word_count(text):
    return len(text.split())

def anthropic_call(anth_client, prompt, max_tokens=2000, temperature=0.7):
    resp = anth_client.messages.create(
        model=NARRATION_MODEL,
        max_tokens=max_tokens,
        temperature=temperature,
        messages=[{"role": "user", "content": prompt}]
    )
    return resp.content[0].text.strip()


# ── PASS 1: Vision (Groq) ─────────────────────────────────────────────────────

VISION_PROMPT = """You are a structured data extractor for manhwa panels.

OUTPUT FORMAT:
DIALOGUE: [CharacterName or Unknown]: "line in English"  (one line per bubble)
ACTION: One sentence — who does what.
EXPRESSIONS: Character: emotion  (skip if nothing notable)
KEY MOMENT: Plot-important beat (new character, reveal, twist, death). Otherwise: NONE
LOCATION: Setting. If same as previous panel write: SAME

RULES:
- Translate ALL dialogue to English regardless of source language
- Skip scanlation credits, watermarks, chapter titles, sound effects
- If no dialogue: DIALOGUE: none
- Be concise — one or two lines per field max"""

def read_panel(groq_client, path, index, retries=2):
    throttle_vision()
    b64, mime = encode_image(path)
    try:
        resp = groq_client.chat.completions.create(
            model=VISION_MODEL,
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                {"type": "text", "text": VISION_PROMPT}
            ]}],
            max_tokens=400, temperature=0.05
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:
        err = str(e)
        if ("rate_limit_exceeded" in err or "429" in err) and retries > 0:
            w = parse_wait(err)
            print(f"  [Vision] Rate limit — waiting {int(w)}s...")
            time.sleep(w)
            return read_panel(groq_client, path, index, retries - 1)
        print(f"  [Vision] FAILED: {err[:100]}")
        return None

def run_vision_pass(groq_client, chapter, panels_dir):
    st        = safe(MANHWA_TITLE)
    raw_cache = os.path.join(OUTPUT_DIR, f"{st}_ch{chapter}_raw.txt")
    panel_files = get_panels(panels_dir)

    if os.path.exists(raw_cache):
        print(f"  ⚡ Cached vision: {raw_cache}")
        with open(raw_cache, "r", encoding="utf-8") as f:
            raw_text = f.read()
        panels = []
        blocks = re.split(r"--- panel_\d+\.\w+ ---\n", raw_text)
        for i, b in enumerate(blocks[1:], 1):
            panels.append({"file": f"panel_{i:03d}", "data": b.strip()})
        return raw_text, panels

    print(f"  Vision — {len(panel_files)} panels...")
    panels = []
    failed = 0
    for i, fname in enumerate(panel_files):
        fpath = os.path.join(panels_dir, fname)
        print(f"    [{i+1}/{len(panel_files)}] {fname}", end="  ", flush=True)
        data = read_panel(groq_client, fpath, i)
        if data:
            panels.append({"file": fname, "data": data})
            print("✅ " + data[:50].replace("\n", " ") + "...")
        else:
            panels.append({"file": fname, "data": "[UNREADABLE]"})
            failed += 1
            print("⚠️  failed")

    print(f"  ✅ {len(panel_files)-failed}/{len(panel_files)} panels")

    raw_text = f"{MANHWA_TITLE} Ch.{chapter} — Raw Vision Data\n{'='*60}\n\n"
    for pd in panels:
        raw_text += f"--- {pd['file']} ---\n{pd['data']}\n\n"

    with open(raw_cache, "w", encoding="utf-8") as f:
        f.write(raw_text)
    print(f"  📄 Saved: {raw_cache}")
    return raw_text, panels


# ── PASS 2: Event Extraction (Claude) ────────────────────────────────────────

def extract_events(anth_client, raw_text, chapter):
    st         = safe(MANHWA_TITLE)
    cache_path = os.path.join(OUTPUT_DIR, f"{st}_ch{chapter}_events.txt")

    if os.path.exists(cache_path):
        print(f"  ⚡ Cached events: {cache_path}")
        with open(cache_path, "r", encoding="utf-8") as f:
            content = f.read()
        lines = [l.strip() for l in content.split("\n")
                 if l.strip() and re.match(r"Event \d+:", l.strip())]
        return "\n".join(lines)

    prompt = (
        f"You are extracting story events from raw manhwa panel data.\n\n"
        f"MANHWA: {MANHWA_TITLE}\nCHAPTER: {chapter}\n\n"
        f"RAW PANEL DATA:\n{raw_text}\n\n"
        f"TASK: Read every panel in order and extract the story events.\n\n"
        f"RULES:\n"
        f"- Use ONLY what is in the panels. Never invent.\n"
        f"- Be specific: include character names, key dialogue, what changed.\n"
        f"- Bad: 'they discuss their lives'\n"
        f"- Good: 'Dok-ja spots Yoo Sang-ah on the subway. She asks if he always takes it. "
        f"He thinks men from the company line up to offer her rides home.'\n"
        f"- Novel title: 'Ways of Survival'. Author: tls123. Use these exact names.\n"
        f"- Panels 1-3 are a web novel app advertisement. Summarise all three in ONE event: "
        f"'The chapter opens with a web novel app ad for Ways of Survival, showing Dok-ja "
        f"and Yoo Sang-ah reading on public transit.' Do not write separate events for each ad panel.\n"
        f"- LOCATION RULE: Track location carefully. If a panel says SAME or shows the same "
        f"setting, do not change the location in your event. Only change location when the panel "
        f"explicitly shows a new place. Most of this chapter takes place on a SUBWAY — "
        f"do not write 'office' or 'classroom' unless the panel clearly shows one.\n"
        f"- Stop when panels end. Do not add analysis after the last panel.\n\n"
        f"FORMAT:\nEvent 1: [what happens]\nEvent 2: [what happens]\n...stop when done."
    )

    print(f"  Extracting events (Claude)...", end=" ", flush=True)
    try:
        result = anthropic_call(anth_client, prompt, max_tokens=2000, temperature=0.2)
        lines  = [l.strip() for l in result.split("\n")
                  if l.strip() and re.match(r"Event \d+:", l.strip())]
        events_text = "\n".join(lines)
        print(f"✅ {len(lines)} events")

        with open(cache_path, "w", encoding="utf-8") as f:
            f.write(f"{MANHWA_TITLE} Ch.{chapter} — Story Events\n{'='*50}\n\n")
            f.write(events_text)

        return events_text
    except Exception as e:
        print(f"FAILED: {str(e)[:100]}")
        return None


# ── PASS 3: Narration (Claude) ────────────────────────────────────────────────

def narrate_chunk(anth_client, events_chunk, chapter, part_num, total_parts,
                  is_first, is_last, chapter_changed=False, prev_chapter=None):

    if is_first:
        position = (
            "This is the opening of the entire video. "
            "Begin with one powerful sentence that drops straight into the world. "
            "No preamble. Just start the story."
        )
    elif chapter_changed:
        position = (
            f"Chapter {prev_chapter} just ended. Now Chapter {chapter} begins. "
            "Open with a strong line that marks this shift. Then continue the story."
        )
    elif is_last:
        position = (
            "This is the final part of the video. Narrate all events. "
            "End on the last story beat — the cliffhanger or revelation. "
            "Final sentence: leave the listener suspended. "
            "Then one quiet line: if you want to know what happens next, subscribe."
        )
    else:
        position = "Continue. No recap. No reintroduction. Pick up exactly where you left off."

    prompt = (
        "You are writing a chapter of an audiobook. Not a review. Not a recap. A story.\n\n"
        f"MANHWA: {MANHWA_TITLE}\nCHAPTER: {chapter}\n"
        f"PART: {part_num} of {total_parts}\n\n"
        f"EVENTS — the ONLY facts you have. Do not invent anything not listed:\n"
        f"{events_chunk}\n\n"
        f"POSITION: {position}\n\n"
        "VOICE: Third person. Past tense. Always.\n\n"
        "BANNED PADDING:\n"
        "- a sense of X washed over him / she felt a sense of X\n"
        "- a feeling of X settled upon them / as if somehow\n"
        "Show emotion through action and specific thought only.\n\n"
        "BANNED: a sense of wonder washed over him\n"
        "REQUIRED: His hands went still on the phone. He read the message again. Then a third time.\n\n"
        "NO REPEATED PHRASES — if any phrase appears twice, cut one.\n\n"
        "PACING:\n"
        "- Quiet scenes: long sentences, slow rhythm\n"
        "- Action/shock: short sentences. One idea each.\n"
        "- Reveals: one sentence alone. Then silence. Then reaction.\n\n"
        "FORBIDDEN PHRASES: we see / we are introduced to / this scene / in this panel / "
        "the viewer / the audience / as we move into / let us / stay tuned / keep watching\n\n"
        "FORBIDDEN STARTERS: We / Our / The viewer / The audience / Here / Now we\n\n"
        "OUTPUT: 1200-1500 words of pure prose. No headers. No labels. Start immediately."
    )

    try:
        return anthropic_call(anth_client, prompt, max_tokens=2000, temperature=0.88)
    except Exception as e:
        print(f"  [Part {part_num}] FAILED: {str(e)[:100]}")
        return None


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*60)
    print("  SCRIPT GENERATOR v3 — Multi-Chapter 60-min")
    print(f"  {MANHWA_TITLE} | Ch.{CHAPTER_START} | Target: ~{TARGET_WORDS} words")
    print("="*60)

    if not GROQ_API_KEY:
        print("❌ GROQ_API_KEY missing from config/.env"); sys.exit(1)
    if not ANTHROPIC_API_KEY:
        print("❌ ANTHROPIC_API_KEY missing from config/.env"); sys.exit(1)

    groq_client = Groq(api_key=GROQ_API_KEY)
    anth_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    # ── Phase 1: Vision + Events ──────────────────────────────────────────────
    print("\n── PHASE 1: Vision + Event Extraction ──────────────────")

    chapters_data = []
    total_estimated_words = 0

    for offset in range(MAX_CHAPTERS):
        chapter    = CHAPTER_START + offset
        panels_dir = find_chapter_dir(chapter)

        if not panels_dir:
            if offset == 0:
                print(f"❌ No panels for Ch.{chapter}")
                print("   Put panels in: assets/panels/{chapter}/ or assets/panels/ch{chapter}/")
                sys.exit(1)
            else:
                print(f"\nCh.{chapter}: no panels — stopping")
                break

        panel_files = get_panels(panels_dir)
        print(f"\nCh.{chapter} — {len(panel_files)} panels")

        raw_text, panels = run_vision_pass(groq_client, chapter, panels_dir)
        events_text      = extract_events(anth_client, raw_text, chapter)

        if not events_text:
            print(f"  ⚠️  Skipping Ch.{chapter}")
            continue

        ev_lines = [l for l in events_text.split("\n")
                    if l.strip() and re.match(r"Event \d+:", l)]
        est_words = len(ev_lines) * 150
        total_estimated_words += est_words

        chapters_data.append({
            "chapter":     chapter,
            "events_text": events_text,
            "ev_count":    len(ev_lines),
        })

        print(f"  ✅ Ch.{chapter}: {len(ev_lines)} events | Est. total: ~{total_estimated_words} words")

        if total_estimated_words >= TARGET_WORDS:
            print(f"  🎯 Target reached — stopping")
            break

    if not chapters_data:
        print("❌ No chapters processed"); sys.exit(1)

    # ── Phase 2: Build chunk list ─────────────────────────────────────────────
    all_chunks = []
    for cd in chapters_data:
        lines  = [l.strip() for l in cd["events_text"].split("\n")
                  if l.strip() and re.match(r"Event \d+:", l)]
        groups = [lines[i:i+EVENTS_PER_PART] for i in range(0, len(lines), EVENTS_PER_PART)]
        for g in groups:
            all_chunks.append({"chapter": cd["chapter"], "events": g})

    total_parts = len(all_chunks)
    print(f"\n── PHASE 2: Narration ──────────────────────────────────")
    print(f"  {len(chapters_data)} chapters | {total_parts} parts | "
          f"Est. ~{total_parts * 1350} words (~{round(total_parts * 1350 / 150, 1)} min)\n")

    # ── Phase 3: Narrate ──────────────────────────────────────────────────────
    all_parts    = []
    current_ch   = None
    prev_chapter = None

    for i, chunk_data in enumerate(all_chunks):
        chapter       = chunk_data["chapter"]
        part_num      = i + 1
        is_first      = (part_num == 1)
        is_last       = (part_num == total_parts)
        ch_changed    = (chapter != current_ch)

        print(f"  Part {part_num}/{total_parts} (Ch.{chapter})...", end=" ", flush=True)

        text = narrate_chunk(
            anth_client,
            "\n".join(chunk_data["events"]),
            chapter, part_num, total_parts,
            is_first, is_last,
            chapter_changed=ch_changed,
            prev_chapter=prev_chapter if ch_changed else None
        )

        if text:
            all_parts.append((chapter, text))
            print(f"✅ {word_count(text)} words")
        else:
            print("⚠️  failed")

        if ch_changed:
            prev_chapter = current_ch
            current_ch   = chapter

    if not all_parts:
        print("❌ All narration failed"); sys.exit(1)

    # ── Phase 4: Assemble script ──────────────────────────────────────────────
    ch_start = chapters_data[0]["chapter"]
    ch_end   = chapters_data[-1]["chapter"]
    st       = safe(MANHWA_TITLE)
    fname    = (f"{st}_ch{ch_start}_script.txt" if ch_start == ch_end
                else f"{st}_multi_ch{ch_start}-{ch_end}_script.txt")
    script_path = os.path.join(OUTPUT_DIR, fname)

    lines      = [f"TITLE: {MANHWA_TITLE} — Chapter{'s' if ch_start != ch_end else ''} "
                  f"{ch_start}{'-'+str(ch_end) if ch_start != ch_end else ''} Recap\n"]
    current_ch = None
    pnum       = 0

    for chapter, text in all_parts:
        pnum += 1
        if chapter != current_ch:
            lines.append(f"\n{'━'*60}\nCHAPTER {chapter}\n{'━'*60}\n")
            current_ch = chapter
        lines.append(f"PART {pnum}\n{'─'*40}\n{text}\n")

    script = "\n".join(lines)

    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script)

    wc      = word_count(script)
    minutes = round(wc / 150, 1)

    print(f"\n{'='*60}")
    print(f"✅ {script_path}")
    print(f"📊 {wc} words (~{minutes} min) | {len(all_parts)} parts | Ch.{ch_start}–{ch_end}")
    print(f"{'='*60}\n")

    print("PREVIEW:")
    print("─"*40)
    print(script[:800] + "...\n")

    if input("▶️  Play with pyttsx3? (y/n): ").strip().lower() == "y":
        speak_script(script)

    print(f"\n✅ Files in: {OUTPUT_DIR}/\n")


# ── TTS ───────────────────────────────────────────────────────────────────────

def speak_script(script):
    import pyttsx3
    engine = pyttsx3.init()
    voices = engine.getProperty("voices")
    chosen = None
    for v in voices:
        if any(x in v.name.lower() for x in ["david","mark","george","english","en_us"]):
            chosen = v.id; break
    engine.setProperty("voice", chosen or (voices[0].id if voices else None))
    engine.setProperty("rate", 165)
    clean = re.sub(r"(TITLE:|CHAPTER \d+|PART \d+|─+|━+)", "", script)
    clean = re.sub(r"\n{2,}", "\n", clean).strip()
    for para in [p.strip() for p in clean.split("\n") if p.strip()]:
        engine.say(para)
    engine.runAndWait()


if __name__ == "__main__":
    main()


# ── main.py-compatible interface ──────────────────────────────────────────────

def generate_chapter_script(manhwa, chapter_number, panel_paths, chapters_in_video=None):
    """
    Drop-in replacement for the old chapter_summarizer.generate_chapter_script.

    Runs the full vision + event extraction + narration pipeline for one chapter,
    then splits the resulting prose into scene dicts that main.py expects.

    Returns:
        [{"panel_path": str, "narration": str, "description": str}, ...]
    """
    if not panel_paths:
        print("[Summarizer] No panels provided.")
        return []

    if not GROQ_API_KEY:
        print("[Summarizer] ERROR: GROQ_API_KEY not set"); return []
    if not ANTHROPIC_API_KEY:
        print("[Summarizer] ERROR: ANTHROPIC_API_KEY not set"); return []

    manhwa_title = manhwa["title"] if isinstance(manhwa, dict) else manhwa
    panels_dir   = os.path.dirname(panel_paths[0]) if panel_paths else None

    print(f"[Summarizer] {manhwa_title} Ch.{chapter_number} — {len(panel_paths)} panels")

    groq_client = Groq(api_key=GROQ_API_KEY)
    anth_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    # Override global title for this call
    global MANHWA_TITLE
    _orig_title  = MANHWA_TITLE
    MANHWA_TITLE = manhwa_title

    try:
        # Phase 1: Vision
        raw_text, panels = run_vision_pass(groq_client, chapter_number, panels_dir)

        # Phase 2: Events
        events_text = extract_events(anth_client, raw_text, chapter_number)
        if not events_text:
            print("[Summarizer] Event extraction failed"); return []

        event_lines = [l.strip() for l in events_text.split("\n")
                       if l.strip() and re.match(r"Event \d+:", l)]

        # Phase 3: Narration — treat whole chapter as one part
        chunks      = [event_lines[i:i+EVENTS_PER_PART]
                       for i in range(0, len(event_lines), EVENTS_PER_PART)]
        total_parts = len(chunks)
        narration_parts = []

        for i, chunk in enumerate(chunks):
            part_num = i + 1
            print(f"  Part {part_num}/{total_parts}...", end=" ", flush=True)
            text = narrate_chunk(
                anth_client, "\n".join(chunk),
                chapter_number, part_num, total_parts,
                is_first=(i == 0), is_last=(i == len(chunks) - 1)
            )
            if text:
                narration_parts.append(text)
                print(f"✅ {word_count(text)} words")
            else:
                print("⚠️  failed")

        if not narration_parts:
            print("[Summarizer] All narration failed"); return []

        # Save the full script to disk
        st          = safe(manhwa_title)
        script_path = os.path.join(OUTPUT_DIR, f"{st}_ch{chapter_number}_script.txt")
        full_script = (
            f"TITLE: {manhwa_title} — Chapter {chapter_number} Recap\n\n"
            + "\n\n".join(
                f"PART {i+1}\n{'─'*40}\n{p}"
                for i, p in enumerate(narration_parts)
            )
        )
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(full_script)
        print(f"  📄 Script saved: {script_path}")

        # Return one scene per narration part — not per panel
        scenes    = []
        part_size = max(1, len(panel_paths) // len(narration_parts))

        for i, narration in enumerate(narration_parts):
            panel_idx  = min(i * part_size, len(panel_paths) - 1)
            panel_path = panel_paths[panel_idx]
            panel_data = panels[panel_idx]["data"] if panel_idx < len(panels) else ""
            scenes.append({
                "panel_path":  panel_path,
                "narration":   narration,
                "description": panel_data,
            })

        print(f"[Summarizer] ✅ {len(scenes)} parts — "
              f"{sum(word_count(s['narration']) for s in scenes)} words total")
        return scenes

    finally:
        MANHWA_TITLE = _orig_title
