"""
bubble_translator.py
Detects and translates speech/thought/narration bubbles in manga panels.

Key behaviours:
- Only touches text INSIDE bubbles — free art text (sound effects, etc.) is left alone
- Font is maximised to fill the bubble (starts large, shrinks until it fits)
- Text is centred, bold, black on white inside each bubble
- Cached: skips panels that already have _en.png

Also handles smart panel splitting for very tall panels (aspect ratio < 0.3).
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

# Padding inside the bubble bounding box for the text area
INNER_PAD = 10

LANG_NAMES = {
    "pt-br": "Portuguese (Brazilian)",
    "pt":    "Portuguese",
    "es":    "Spanish",
    "es-la": "Spanish (Latin American)",
    "fr":    "French",
    "de":    "German",
    "it":    "Italian",
    "ja":    "Japanese",
    "ko":    "Korean",
    "zh":    "Chinese (Simplified)",
    "zh-hk": "Chinese (Traditional)",
    "ru":    "Russian",
    "id":    "Indonesian",
    "th":    "Thai",
    "vi":    "Vietnamese",
    "ar":    "Arabic",
    "pl":    "Polish",
    "nl":    "Dutch",
    "tr":    "Turkish",
}


def _lang_display(code):
    return LANG_NAMES.get(code, code)


def _image_to_base64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")


# ── Font helpers ──────────────────────────────────────────────────────────────

def _font(size):
    """Load Roboto-Bold at size, fall back to PIL default."""
    try:
        if os.path.exists(FONT_PATH):
            return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        pass
    return ImageFont.load_default()


def _text_width(font, text):
    """Accurate pixel width of a text string with this font."""
    try:
        bb = font.getbbox(text)
        return bb[2] - bb[0]
    except Exception:
        try:
            return font.getlength(text)
        except Exception:
            return len(text) * max(6, getattr(font, "size", 12) // 2)


def _text_height(font):
    """Accurate pixel height (ascent + descent)."""
    try:
        a, d = font.getmetrics()
        return a + d
    except Exception:
        return getattr(font, "size", 12) + 4


def _wrap(text, font, max_px):
    """Word-wrap text so each line is ≤ max_px wide. Returns list of lines."""
    words   = text.split()
    lines   = []
    current = []

    for word in words:
        trial = " ".join(current + [word])
        if _text_width(font, trial) <= max_px or not current:
            current.append(word)
        else:
            lines.append(" ".join(current))
            current = [word]

    if current:
        lines.append(" ".join(current))

    return lines or [text]


def _best_fit(text, inner_w, inner_h):
    """
    Find the LARGEST font size where word-wrapped text fits inside inner_w × inner_h.
    Returns (font, lines, line_height).
    Never returns None — falls back to smallest size.
    """
    # Start size = fit roughly 2–3 lines of text in the bubble height
    start = max(8, min(120, int(inner_h * 0.42)))

    for size in range(start, 7, -1):
        f       = _font(size)
        lh      = _text_height(f) + 2
        wrapped = _wrap(text, f, inner_w)
        if len(wrapped) * lh <= inner_h:
            return f, wrapped, lh

    # Absolute fallback: smallest size, don't check fit
    f       = _font(8)
    wrapped = _wrap(text, f, inner_w)
    lh      = _text_height(f) + 2
    return f, wrapped, lh


# ── Vision prompt ─────────────────────────────────────────────────────────────

PROMPT_TMPL = """\
This is a manga/manhwa panel in {lang}.

Find every speech bubble, thought bubble, and narration box that contains text.
DO NOT include:
  - Sound effects (onomatopoeia) written as part of the artwork
  - Text that is floating freely in the scene without a visible bubble/box around it
  - Author notes, chapter titles, or watermarks

For each BUBBLE or BOX only, return a JSON array:
[
  {{
    "english_text": "Translated English text here",
    "x_pct": 12.5,
    "y_pct": 8.0,
    "w_pct": 25.0,
    "h_pct": 15.0
  }}
]

x_pct/y_pct = top-left corner of the bubble as % of image width/height
w_pct/h_pct = bubble width/height as % of image width/height

Be precise with the bounding box — make it TIGHT around the bubble, not the whole panel.
Return [] if there are no speech/thought/narration bubbles.
Return ONLY the JSON array, no explanation."""


# ── Core translate function ───────────────────────────────────────────────────

def translate_panel(image_path, language):
    """
    Translate speech/thought/narration bubbles in one panel.
    Leaves all other text (sound effects, art text) untouched.

    Returns _en.png path (new or cached), or original path if nothing to do.
    """
    base    = os.path.splitext(image_path)[0]
    en_path = base + "_en.png"

    if os.path.exists(en_path) and os.path.getsize(en_path) > 500:
        return en_path

    if not GROQ_API_KEY:
        return image_path

    prompt = PROMPT_TMPL.format(lang=_lang_display(language))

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
            max_tokens=2000,
            temperature=0.0,
        )
        raw = resp.choices[0].message.content.strip()
    except Exception as e:
        print(f"  [BubbleTranslator] API error: {e}")
        return image_path

    # Extract JSON array
    try:
        s = raw.find("[")
        e = raw.rfind("]") + 1
        bubbles = json.loads(raw[s:e]) if s >= 0 and e > s else []
    except (json.JSONDecodeError, ValueError):
        print(f"  [BubbleTranslator] JSON parse failed — skipping")
        return image_path

    if not bubbles:
        return image_path

    # Draw translations onto image
    try:
        img       = Image.open(image_path).convert("RGB")
        iw, ih    = img.size
        draw      = ImageDraw.Draw(img)
        modified  = False

        for bubble in bubbles:
            try:
                english = str(bubble.get("english_text", "")).strip()
                if not english:
                    continue

                x_pct = float(bubble.get("x_pct", 0))
                y_pct = float(bubble.get("y_pct", 0))
                w_pct = float(bubble.get("w_pct", 0))
                h_pct = float(bubble.get("h_pct", 0))

                # Skip bubbles with implausible sizes
                if w_pct < 2 or h_pct < 2 or w_pct > 95 or h_pct > 95:
                    continue

                # Pixel coordinates (tight — no extra outer padding)
                x1 = max(0, int(x_pct / 100 * iw))
                y1 = max(0, int(y_pct / 100 * ih))
                x2 = min(iw, int((x_pct + w_pct) / 100 * iw))
                y2 = min(ih, int((y_pct + h_pct) / 100 * ih))

                bw = x2 - x1
                bh = y2 - y1
                if bw < 10 or bh < 10:
                    continue

                # White-fill the bubble area
                draw.rectangle([x1, y1, x2, y2], fill="white")

                # Text area with inner padding
                inner_w = max(1, bw - INNER_PAD * 2)
                inner_h = max(1, bh - INNER_PAD * 2)

                # Find largest font that fits
                f, lines, lh = _best_fit(english, inner_w, inner_h)

                # Centre the block vertically inside the bubble
                block_h = len(lines) * lh
                cur_y   = y1 + INNER_PAD + max(0, (inner_h - block_h) // 2)

                for line in lines:
                    lw    = _text_width(f, line)
                    cur_x = x1 + INNER_PAD + max(0, (inner_w - lw) // 2)
                    draw.text((cur_x, cur_y), line, fill="black", font=f)
                    cur_y += lh

                modified = True

            except Exception as ex:
                print(f"  [BubbleTranslator] Draw error: {ex}")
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
    Returns list of paths — _en.png where translated, original otherwise.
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
                print("no bubbles")
        result.append(out)
    return result


def split_tall_panels(panel_paths):
    """
    Split panels with aspect ratio < 0.3 (very tall) into 1080 px crops
    with 20 % overlap. Returns new list (may be longer than input).
    """
    result = []
    for path in panel_paths:
        try:
            with Image.open(path) as img:
                pw, ph = img.size
            if ph == 0 or (pw / ph) >= 0.3:
                result.append(path)
                continue
            crops = _make_crops(path, pw, ph)
            result.extend(crops)
            print(f"  [BubbleTranslator] Split {os.path.basename(path)} → {len(crops)} crops")
        except Exception as ex:
            print(f"  [BubbleTranslator] Split error {os.path.basename(path)}: {ex}")
            result.append(path)
    return result


def _make_crops(image_path, pw, ph):
    """Split a tall image into 1080 px-tall crops with 20 % overlap."""
    CROP_H = 1080
    step   = int(CROP_H * 0.8)

    base = os.path.splitext(image_path)[0]
    if base.endswith("_en"):
        crop_base, suffix = base[:-3], "_en"
    else:
        crop_base, suffix = base, ""

    img   = Image.open(image_path)
    crops = []
    y     = 0
    idx   = 1

    while y < ph:
        y2   = min(y + CROP_H, ph)
        crop = img.crop((0, y, pw, y2))
        out  = f"{crop_base}_crop{idx:02d}{suffix}.png"
        crop.save(out, "PNG")
        crops.append(out)
        if y2 >= ph:
            break
        y   += step
        idx += 1

    img.close()
    return crops
