"""
bubble_translator.py
Translates manga/manhwa speech bubbles using manga-image-translator.

Routing:
  IONOS VPS  — runs manga-image-translator directly via venv311
  Pi         — SSHes to IONOS, uploads panel, runs MIT, downloads result

FALLBACK (both devices) — PIL + Groq vision when MIT fails or is unavailable.

Cached per panel — skips if _en.png already exists.
Also handles tall panel scaling (see split_tall_panels).
"""

import os
import json
import base64
import subprocess
import shutil
import tempfile
from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

try:
    from modules.paths import DEVICE
except ImportError:
    from paths import DEVICE

GROQ_API_KEY   = os.getenv("GROQ_API_KEY", "")
IONOS_HOST     = os.getenv("IONOS_HOST", "50.21.187.232")
IONOS_USER     = os.getenv("IONOS_USER", "root")
IONOS_PASSWORD = os.getenv("IONOS_PASSWORD", "9LLtMIg3")
IONOS_PYTHON   = "/root/manhwa-automation/venv311/bin/python3.11"

FONT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets", "Roboto-Bold.ttf"
)

INNER_PAD    = 5
BORDER_COLOR = (160, 160, 160)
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

ERASE_TYPES   = {"sfx", "title"}
REPLACE_TYPES = {"speech_bubble", "thought_bubble", "narration"}


def _lang_display(code):
    return LANG_NAMES.get(code, code)


# ── manga-image-translator on IONOS (primary) ────────────────────────────────

def _run_mit_local(image_path, en_path):
    """
    Run manga-image-translator locally using venv311 (IONOS only).
    Returns True on success.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_in = os.path.join(tmp_dir, os.path.basename(image_path))
        shutil.copy2(image_path, tmp_in)

        cmd = [
            IONOS_PYTHON, "-m", "manga_translator",
            "--target-lang", "ENG",
            "--input-files", tmp_in,
            "--translator", "google",
            "--detector", "default",
            "--no-cuda",
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=300, cwd=tmp_dir,
            )
        except subprocess.TimeoutExpired:
            print("  [BubbleTranslator] MIT local timed out")
            return False
        except Exception as e:
            print(f"  [BubbleTranslator] MIT local error: {e}")
            return False

        if result.returncode != 0:
            if result.stderr:
                print(f"  [BubbleTranslator] MIT stderr: {result.stderr[-300:]}")
            return False

        candidates = []
        for root, _, files in os.walk(tmp_dir):
            for f in files:
                fp = os.path.join(root, f)
                if fp != tmp_in and f.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    candidates.append(fp)

        if not candidates:
            return False

        best = max(candidates, key=lambda p: os.path.getsize(p))
        shutil.copy2(best, en_path)
        return True


def _run_mit_via_ssh(image_path, en_path):
    """
    SSH to IONOS from Pi: upload panel, run MIT in venv311, download result.
    Returns True on success.
    """
    try:
        import paramiko
    except ImportError:
        print("  [BubbleTranslator] paramiko not installed — cannot SSH to IONOS")
        return False

    fname      = os.path.basename(image_path)
    remote_in  = f"/tmp/bt_{fname}"
    remote_out = f"/tmp/bt_{os.path.splitext(fname)[0]}_en.png"

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=IONOS_HOST,
            username=IONOS_USER,
            password=IONOS_PASSWORD,
            timeout=30,
        )
        client.get_transport().set_keepalive(60)

        # Upload panel
        sftp = client.open_sftp()
        sftp.put(image_path, remote_in)
        sftp.close()

        # Run MIT on IONOS
        cmd = (
            f"{IONOS_PYTHON} -m manga_translator "
            f"--target-lang ENG --input-files {remote_in} "
            f"--translator google --detector default --no-cuda"
        )
        _, stdout, stderr = client.exec_command(cmd)
        exit_code = stdout.channel.recv_exit_status()
        if exit_code != 0:
            err = stderr.read().decode(errors="replace").strip()
            if err:
                print(f"  [BubbleTranslator] SSH MIT stderr: {err[-300:]}")
            # Try to clean up and bail
            client.exec_command(f"rm -f {remote_in}")
            return False

        # MIT typically writes alongside input; find translated file
        find_cmd = f"find /tmp -name 'bt_*' -newer {remote_in} 2>/dev/null"
        _, out_stream, _ = client.exec_command(find_cmd)
        candidates = [
            l.strip() for l in out_stream.read().decode().splitlines()
            if l.strip() and l.strip() != remote_in
            and l.strip().lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
        ]

        if not candidates:
            # Fallback: check expected translated/ subdir
            base_noext = os.path.splitext(remote_in)[0]
            candidates = [f"{base_noext}_translated.png"]

        # Download best candidate
        sftp = client.open_sftp()
        downloaded = False
        for cand in candidates:
            try:
                sftp.get(cand, en_path)
                downloaded = True
                break
            except Exception:
                continue
        sftp.close()

        # Clean up remote files
        client.exec_command(f"rm -f {remote_in} " + " ".join(candidates))

        return downloaded and os.path.exists(en_path) and os.path.getsize(en_path) > 500

    except Exception as e:
        print(f"  [BubbleTranslator] SSH error: {e}")
        return False
    finally:
        client.close()


def _translate_with_mit(image_path, en_path):
    """Route to local (IONOS) or SSH (Pi) MIT execution."""
    if DEVICE == "ionos":
        return _run_mit_local(image_path, en_path)
    else:
        return _run_mit_via_ssh(image_path, en_path)


# ── PIL fallback ──────────────────────────────────────────────────────────────

def _image_to_base64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def _mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png",  ".webp": "image/webp"}.get(ext, "image/jpeg")


def _font(size):
    size = max(8, int(size))
    try:
        if os.path.exists(FONT_PATH):
            return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        pass
    return ImageFont.load_default()


def _line_h(font):
    try:
        a, d = font.getmetrics()
        return a + d + 2
    except Exception:
        return getattr(font, "size", 12) + 4


def _line_w(font, text):
    try:
        bb = font.getbbox(text)
        return bb[2] - bb[0]
    except Exception:
        try:
            return int(font.getlength(text))
        except Exception:
            return len(text) * max(6, getattr(font, "size", 10) // 2)


def _wrap(text, font, max_px):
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
    """Largest font where wrapped text fits inside box, with INNER_PAD inset."""
    inner_w = max(1, box_w - INNER_PAD * 2)
    inner_h = max(1, box_h - INNER_PAD * 2)
    start   = max(8, min(box_w, box_h) // 3)
    for size in range(start, 7, -1):
        f       = _font(size)
        lh      = _line_h(f)
        wrapped = _wrap(text, f, inner_w)
        if len(wrapped) * lh <= inner_h:
            return f, wrapped, lh, inner_w, inner_h
    f       = _font(8)
    lh      = _line_h(f)
    wrapped = _wrap(text, f, inner_w)
    return f, wrapped, lh, inner_w, inner_h


def _draw_centered(draw, x1, y1, box_w, box_h, text, font, wrapped, lh,
                   inner_w, inner_h):
    block_h = len(wrapped) * lh
    cur_y   = y1 + INNER_PAD + max(0, (inner_h - block_h) // 2)
    for line in wrapped:
        lw    = _line_w(font, line)
        pos_x = x1 + INNER_PAD + max(0, (inner_w - lw) // 2)
        draw.text((pos_x, cur_y), line, fill="black", font=font)
        cur_y += lh


PROMPT_TMPL = """\
Find EVERY piece of text visible in this manga/manhwa panel. It is written in {lang}.

Include ALL of the following:
  - Speech bubbles (oval or round containers with dialogue)
  - Thought bubbles (cloud-shaped containers)
  - Rectangular narration boxes
  - Large stylized title or name text overlaid on the panel
  - Sound effects / onomatopoeia

Return a JSON array — one object per text element:
[
  {{
    "original_text": "exact text in {lang}",
    "english_text":  "English translation (empty string for sfx/title)",
    "text_type":     "speech_bubble|thought_bubble|narration|sfx|title",
    "x_pct":  12.5,
    "y_pct":   8.0,
    "w_pct":  25.0,
    "h_pct":  15.0
  }}
]

Coordinate rules:
  x_pct / y_pct = top-left corner as % of image width/height
  w_pct / h_pct = width/height of the text element as % of image dimensions
  Bounding boxes must be TIGHT around each text element.

Translation rules:
  speech_bubble, thought_bubble, narration → provide full English translation
  sfx, title → set english_text to "" (we erase these without replacement)

Be thorough — do not skip any text.
Return ONLY the JSON array. No explanation."""


def _translate_with_pil(image_path, en_path, language):
    """
    Fallback: Groq vision locates bubbles, PIL erases and rewrites text.
    Returns True if the image was modified and saved to en_path.
    """
    if not GROQ_API_KEY:
        return False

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
            max_tokens=3000,
            temperature=0.0,
        )
        raw = resp.choices[0].message.content.strip()
    except Exception as e:
        print(f"  [BubbleTranslator/PIL] API error: {e}")
        return False

    try:
        s        = raw.find("[")
        e_       = raw.rfind("]") + 1
        elements = json.loads(raw[s:e_]) if s >= 0 and e_ > s else []
    except (json.JSONDecodeError, ValueError):
        return False

    if not elements:
        return False

    try:
        img      = Image.open(image_path).convert("RGB")
        iw, ih   = img.size
        draw     = ImageDraw.Draw(img)
        modified = False

        for el in elements:
            try:
                ttype   = str(el.get("text_type", "speech_bubble")).lower().strip()
                english = str(el.get("english_text", "")).strip()
                x_pct   = float(el.get("x_pct", 0))
                y_pct   = float(el.get("y_pct", 0))
                w_pct   = float(el.get("w_pct", 0))
                h_pct   = float(el.get("h_pct", 0))

                if w_pct < 1 or h_pct < 1 or w_pct > 98 or h_pct > 98:
                    continue

                x1 = max(0,  int(x_pct / 100 * iw))
                y1 = max(0,  int(y_pct / 100 * ih))
                x2 = min(iw, int((x_pct + w_pct) / 100 * iw))
                y2 = min(ih, int((y_pct + h_pct) / 100 * ih))
                bw, bh = x2 - x1, y2 - y1
                if bw < 8 or bh < 8:
                    continue

                draw.rectangle([x1, y1, x2, y2], fill="white")
                modified = True

                if ttype in ERASE_TYPES or not english:
                    continue

                draw.rectangle([x1, y1, x2, y2],
                                outline=BORDER_COLOR, width=BORDER_WIDTH)
                f, wrapped, lh, iw_, ih_ = _best_fit(english, bw, bh)
                _draw_centered(draw, x1, y1, bw, bh,
                                english, f, wrapped, lh, iw_, ih_)

            except Exception as ex:
                print(f"  [BubbleTranslator/PIL] Draw error: {ex}")
                continue

        if not modified:
            return False

        img.save(en_path, "PNG")
        return True

    except Exception as ex:
        print(f"  [BubbleTranslator/PIL] Image error: {ex}")
        return False


# ── Public API ────────────────────────────────────────────────────────────────

print(f"[BubbleTranslator] Device: {DEVICE} — "
      + ("MIT local (venv311)" if DEVICE == "ionos" else "MIT via SSH → IONOS"))


def translate_panel(image_path, language):
    """
    Translate one panel.
    On IONOS: runs manga-image-translator locally via venv311.
    On Pi: SSHes to IONOS, uploads panel, runs MIT, downloads result.
    Falls back to PIL+Groq if MIT fails.
    Returns _en.png path (new or cached), or original path if nothing changed.
    """
    base    = os.path.splitext(image_path)[0]
    en_path = base + "_en.png"

    if os.path.exists(en_path) and os.path.getsize(en_path) > 500:
        return en_path

    # Primary: manga-image-translator (local or SSH)
    label = "MIT local" if DEVICE == "ionos" else "MIT via SSH"
    print(f"  [BubbleTranslator] {label}...", end=" ", flush=True)
    ok = _translate_with_mit(image_path, en_path)
    if ok and os.path.exists(en_path) and os.path.getsize(en_path) > 500:
        print("done")
        return en_path
    print("fell back to PIL")

    # Fallback: PIL + Groq vision
    ok = _translate_with_pil(image_path, en_path, language)
    if ok and os.path.exists(en_path) and os.path.getsize(en_path) > 500:
        return en_path

    return image_path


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
                print("no text found")
        result.append(out)
    return result


# ── Tall panel scaling ────────────────────────────────────────────────────────

def split_tall_panels(panel_paths):
    """
    Handle very tall panels (aspect ratio < 0.3) by scaling to 1080 px wide
    and keeping the full height as ONE image. Shotstack scrolls through it.
    Only splits into 2 pieces (30% overlap) if scaled height > 15 000 px.
    """
    result = []
    for path in panel_paths:
        try:
            with Image.open(path) as chk:
                pw, ph = chk.size

            if ph == 0 or (pw / ph) >= 0.3:
                result.append(path)
                continue

            new_w = 1080
            new_h = int(ph * (new_w / pw))
            base  = os.path.splitext(path)[0]
            tag   = "_scaled_en" if base.endswith("_en") else "_scaled"
            out   = (base.rstrip("_en") + tag + ".png" if base.endswith("_en")
                     else base + tag + ".png")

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
                parts = _split_two(out, new_w, new_h)
                result.extend(parts)
                print(f"  [PanelSplit] Extremely tall → split into 2 parts")

        except Exception as ex:
            print(f"  [PanelSplit] Error {os.path.basename(path)}: {ex}")
            result.append(path)

    return result


def _split_two(image_path, pw, ph):
    """Split extremely tall image into 2 halves with 30% overlap."""
    overlap = int(ph * 0.15)
    mid     = ph // 2
    base    = os.path.splitext(image_path)[0]
    img     = Image.open(image_path)
    p1      = img.crop((0, 0,            pw, mid + overlap))
    p2      = img.crop((0, mid - overlap, pw, ph))
    img.close()
    o1, o2  = base + "_part1.png", base + "_part2.png"
    p1.save(o1, "PNG")
    p2.save(o2, "PNG")
    return [o1, o2]
