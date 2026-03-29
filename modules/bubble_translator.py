"""
bubble_translator.py
Detects and translates every piece of text in manga/manhwa panels using Groq vision.

Text handling by type:
  speech_bubble / thought_bubble / narration:
    → white-fill box, 2px gray border, centered English text at max fitting size
  sfx / title (decorative/stylized):
    → white-fill box only — erased so it doesn't distract; narration covers content

Font is maximised: starts at min(box_w, box_h)//3 and shrinks until wrapped text fits.
Cached per panel — skips if _en.png already exists.

Panel splitting: scale-to-1080px-wide approach (see split_tall_panels).
"""

import os
import json
import base64
from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

FONT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets", "Roboto-Bold.ttf"
)

INNER_PAD    = 5    # px padding inside bubble before text begins
BORDER_COLOR = (160, 160, 160)   # light gray border on translated bubbles
BORDER_WIDTH = 2

LANG_NAMES = {
    "pt-br": "Portuguese (Brazilian)", "pt":    "Portuguese",
    "es":    "Spanish",                "es-la": "Spanish (Latin American)",
    "fr":    "French",                 "de":    "German",
    "it":    "Italian",                "ja":    "Japanese",
    "ko":    "Korean",                 "zh":    "Chinese (Simplified)",
    "zh-hk": "Chinese (Traditional)", "ru":    "Russian",
    "id":    "Indonesian",             "th":    "Thai",
    "vi":    "Vietnamese",             "ar":    "Arabic",
    "pl":    "Polish",                 "nl":    "Dutch",
    "tr":    "Turkish",
}

ERASE_TYPES   = {"sfx", "title"}        # erase only, no replacement text
REPLACE_TYPES = {"speech_bubble", "thought_bubble", "narration"}


def _lang_display(code):
    return LANG_NAMES.get(code, code)


def _image_to_base64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png",  ".webp": "image/webp"}.get(ext, "image/jpeg")


# ── Font helpers ──────────────────────────────────────────────────────────────

def _font(size):
    size = max(8, int(size))
    try:
        if os.path.exists(FONT_PATH):
            return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        pass
    return ImageFont.load_default()


def _line_h(font):
    """Pixel height of one text line (ascent + descent + 2px leading)."""
    try:
        a, d = font.getmetrics()
        return a + d + 2
    except Exception:
        return getattr(font, "size", 12) + 4


def _line_w(font, text):
    """Pixel width of a single text string."""
    try:
        bb = font.getbbox(text)
        return bb[2] - bb[0]
    except Exception:
        try:
            return int(font.getlength(text))
        except Exception:
            return len(text) * max(6, getattr(font, "size", 10) // 2)


def _wrap(text, font, max_px):
    """Word-wrap text so every line fits within max_px. Returns list of lines."""
    words, lines, cur = text.split(), [], []
    for word in words:
        trial = " ".join(cur + [word])
        if _line_w(font, trial) <= max_px or not cur:
            cur.append(word)
        else:
            lines.append(" ".join(cur))
            cur = [word]
    if cur:
        lines.append(" ".join(cur))
    return lines or [text]


def _best_fit(text, box_w, box_h):
    """
    Return the largest (font, lines, line_height) where word-wrapped text
    fits inside box_w × box_h (already inset by INNER_PAD).
    Start size = min(box_w, box_h) // 3, never less than 8.
    """
    inner_w = max(1, box_w - INNER_PAD * 2)
    inner_h = max(1, box_h - INNER_PAD * 2)
    start   = max(8, min(box_w, box_h) // 3)

    for size in range(start, 7, -1):
        f       = _font(size)
        lh      = _line_h(f)
        wrapped = _wrap(text, f, inner_w)
        if len(wrapped) * lh <= inner_h:
            return f, wrapped, lh, inner_w, inner_h

    # Fallback: use size 8, ignore overflow
    f       = _font(8)
    lh      = _line_h(f)
    wrapped = _wrap(text, f, inner_w)
    return f, wrapped, lh, inner_w, inner_h


def _draw_text_centered(draw, x1, y1, box_w, box_h, text, font, wrapped, lh,
                        inner_w, inner_h):
    """Draw word-wrapped text centred inside the bubble bounding box."""
    block_h = len(wrapped) * lh
    start_y = y1 + INNER_PAD + max(0, (inner_h - block_h) // 2)

    for line in wrapped:
        lw    = _line_w(font, line)
        pos_x = x1 + INNER_PAD + max(0, (inner_w - lw) // 2)
        draw.text((pos_x, start_y), line, fill="black", font=font)
        start_y += lh


# ── Vision prompt ─────────────────────────────────────────────────────────────

PROMPT_TMPL = """\
Find EVERY piece of text visible in this manga/manhwa panel. It is written in {lang}.

Include ALL of the following:
  - Speech bubbles (oval or round containers with character dialogue)
  - Thought bubbles (cloud-shaped containers)
  - Rectangular narration boxes (story captions)
  - Large stylized title or name text overlaid on the panel (e.g. character names, chapter titles)
  - Sound effects / onomatopoeia (e.g. BOOM, CRASH, 쾅)
  - Any other text anywhere in the image

Return a JSON array — one object per text element:
[
  {{
    "original_text": "exact original text in {lang}",
    "english_text":  "English translation (empty string for sfx/title)",
    "text_type":     "speech_bubble|thought_bubble|narration|sfx|title",
    "x_pct":  12.5,
    "y_pct":   8.0,
    "w_pct":  25.0,
    "h_pct":  15.0
  }}
]

Coordinate rules:
  x_pct / y_pct = top-left corner of the text element as % of image width/height
  w_pct / h_pct = width/height of the text bounding box as % of image width/height
  Make each bounding box TIGHT around its text — do NOT use the whole panel size.

Translation rules:
  speech_bubble, thought_bubble, narration → provide full English translation in english_text
  sfx, title → set english_text to "" (we erase these without replacement)

Be thorough — do not skip any text, no matter how small or decorative.
Return ONLY the JSON array. No explanation, no markdown."""


# ── Core translate ────────────────────────────────────────────────────────────

def translate_panel(image_path, language):
    """
    Find and translate every text element in one panel.
    - Bubbles/narration: white fill → gray border → centred English text
    - SFX/title: white fill only (erased, not replaced)

    Returns _en.png path (new or cached), or original path if nothing modified.
    """
    base    = os.path.splitext(image_path)[0]
    en_path = base + "_en.png"

    if os.path.exists(en_path) and os.path.getsize(en_path) > 500:
        return en_path

    if not GROQ_API_KEY:
        return image_path

    prompt = PROMPT_TMPL.format(lang=_lang_display(language))

    # ── Call Groq vision ──────────────────────────────────────────────────────
    try:
        from groq import Groq
        client  = Groq(api_key=GROQ_API_KEY)
        img_b64 = _image_to_base64(image_path)
        mime    = _mime(image_path)

        resp = client.chat.completions.create(
            model="meta-llama/llama-4-scout-17b-16e-instruct",
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{img_b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }],
            max_tokens=3000,
            temperature=0.0,
        )
        raw = resp.choices[0].message.content.strip()
    except Exception as e:
        print(f"  [BubbleTranslator] API error: {e}")
        return image_path

    # ── Parse JSON ────────────────────────────────────────────────────────────
    try:
        s       = raw.find("[")
        e_      = raw.rfind("]") + 1
        elements = json.loads(raw[s:e_]) if s >= 0 and e_ > s else []
    except (json.JSONDecodeError, ValueError):
        print(f"  [BubbleTranslator] JSON parse failed — skipping")
        return image_path

    if not elements:
        return image_path

    # ── Draw onto image ───────────────────────────────────────────────────────
    try:
        img      = Image.open(image_path).convert("RGB")
        iw, ih   = img.size
        draw     = ImageDraw.Draw(img)
        modified = False

        for el in elements:
            try:
                ttype   = str(el.get("text_type", "speech_bubble")).lower().strip()
                english = str(el.get("english_text", "")).strip()

                x_pct = float(el.get("x_pct", 0))
                y_pct = float(el.get("y_pct", 0))
                w_pct = float(el.get("w_pct", 0))
                h_pct = float(el.get("h_pct", 0))

                # Reject implausible boxes (< 1% or > 98% of image)
                if w_pct < 1 or h_pct < 1 or w_pct > 98 or h_pct > 98:
                    continue

                # Convert % → pixels
                x1 = max(0,  int(x_pct / 100 * iw))
                y1 = max(0,  int(y_pct / 100 * ih))
                x2 = min(iw, int((x_pct + w_pct) / 100 * iw))
                y2 = min(ih, int((y_pct + h_pct) / 100 * ih))

                bw = x2 - x1
                bh = y2 - y1
                if bw < 8 or bh < 8:
                    continue

                # Step 1 — always erase with white fill
                draw.rectangle([x1, y1, x2, y2], fill="white")
                modified = True

                if ttype in ERASE_TYPES or not english:
                    # SFX / title — erase only, no text replacement
                    continue

                # Step 2 — gray border to look like a clean bubble
                draw.rectangle([x1, y1, x2, y2],
                                outline=BORDER_COLOR, width=BORDER_WIDTH)

                # Step 3 — find largest fitting font and draw text centred
                f, wrapped, lh, inner_w, inner_h = _best_fit(english, bw, bh)
                _draw_text_centered(draw, x1, y1, bw, bh,
                                    english, f, wrapped, lh, inner_w, inner_h)

            except Exception as ex:
                print(f"  [BubbleTranslator] Element error: {ex}")
                continue

        if not modified:
            return image_path

        img.save(en_path, "PNG")
        return en_path

    except Exception as ex:
        print(f"  [BubbleTranslator] Image error: {ex}")
        return image_path


# ── Batch helpers ─────────────────────────────────────────────────────────────

def translate_panels(panel_paths, language):
    """
    Translate all panels in a chapter (cached per panel).
    Returns list of paths — _en.png where modified, original otherwise.
    """
    result = []
    for i, path in enumerate(panel_paths):
        print(f"  [BubbleTranslator] {i+1}/{len(panel_paths)}...", end=" ", flush=True)
        out = translate_panel(path, language)
        if out != path:
            print("translated")
        else:
            en_check = os.path.splitext(path)[0] + "_en.png"
            if os.path.exists(en_check):
                out = en_check
                print("cached")
            else:
                print("no text found")
        result.append(out)
    return result


def split_tall_panels(panel_paths):
    """
    Handle very tall panels (aspect ratio < 0.3) by scaling to 1080 px wide
    and keeping the full height as ONE image. Shotstack scrolls through it.

    Only splits into 2 pieces if the scaled height exceeds 15 000 px (with 30% overlap).
    This replaces the old crop-into-many-pieces approach.
    """
    result = []
    for path in panel_paths:
        try:
            with Image.open(path) as chk:
                pw, ph = chk.size

            if ph == 0 or (pw / ph) >= 0.3:
                # Normal panel — keep as-is
                result.append(path)
                continue

            # Scale to 1080 px wide, preserve aspect ratio
            new_w  = 1080
            new_h  = int(ph * (new_w / pw))
            base   = os.path.splitext(path)[0]
            tag    = "_scaled_en" if base.endswith("_en") else "_scaled"
            out    = base.rstrip("_en") + tag + ".png" if base.endswith("_en") \
                     else base + tag + ".png"

            img    = Image.open(path)
            scaled = img.resize((new_w, new_h), Image.LANCZOS)
            img.close()
            scaled.save(out, "PNG")
            scaled.close()

            print(f"  [PanelSplit] Scaled {os.path.basename(path)} → "
                  f"{new_w}×{new_h}px (was {pw}×{ph}px)")

            if new_h <= 15_000:
                result.append(out)
            else:
                # Extremely tall — split into exactly 2 with 30% overlap
                parts = _split_two(out, new_w, new_h)
                result.extend(parts)
                print(f"  [PanelSplit] Extremely tall → split into 2 parts")

        except Exception as ex:
            print(f"  [PanelSplit] Error {os.path.basename(path)}: {ex}")
            result.append(path)

    return result


def _split_two(image_path, pw, ph):
    """Split an extremely tall image into 2 halves with 30% overlap."""
    overlap = int(ph * 0.15)          # each half extends 15% past centre
    mid     = ph // 2
    base    = os.path.splitext(image_path)[0]

    img = Image.open(image_path)
    p1  = img.crop((0, 0,           pw, mid + overlap))
    p2  = img.crop((0, mid - overlap, pw, ph))
    img.close()

    o1 = base + "_part1.png"
    o2 = base + "_part2.png"
    p1.save(o1, "PNG")
    p2.save(o2, "PNG")
    return [o1, o2]
