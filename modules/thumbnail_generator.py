"""
thumbnail_generator.py
Generates YouTube thumbnails (1280×720) using PIL only — zero API cost.

Layout:
  - Best panel (mid-size of top-3 by filesize) as background
  - Dark gradient at bottom 40%
  - Manhwa title: top-left, bold white 64pt
  - Ch.{N}: bottom-right, bold white 48pt
  - "FULL RECAP" badge: top-right, red background, white 36pt, rounded rect

Font: Roboto-Bold (downloaded once to assets/Roboto-Bold.ttf).
Falls back to PIL default if download fails.
"""

import os
import subprocess
from PIL import Image, ImageDraw, ImageFont

try:
    from modules.paths import ASSETS_DIR, THUMBNAILS_DIR
except ImportError:
    from paths import ASSETS_DIR, THUMBNAILS_DIR

FONT_PATH = os.path.join(ASSETS_DIR, "Roboto-Bold.ttf")
FONT_URL  = (
    "https://github.com/googlefonts/roboto/raw/main/src/hinted/Roboto-Bold.ttf"
)
THUMB_W = 1280
THUMB_H = 720


def _ensure_font():
    if not os.path.exists(FONT_PATH):
        try:
            r = subprocess.run(
                ["wget", "-q", FONT_URL, "-O", FONT_PATH],
                timeout=30, capture_output=True,
            )
            if r.returncode == 0 and os.path.exists(FONT_PATH):
                print("  [Thumbnail] Downloaded Roboto-Bold.ttf")
        except Exception as e:
            print(f"  [Thumbnail] Font download failed: {e} — using default")


def _font(size):
    try:
        if os.path.exists(FONT_PATH):
            return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        pass
    return ImageFont.load_default()


def _pick_panel(panels):
    """Sort by file size desc, take top 3, return the middle one."""
    valid = [p for p in (panels or []) if p and os.path.exists(p)]
    if not valid:
        return None
    ranked = sorted(valid, key=lambda p: os.path.getsize(p), reverse=True)
    top3   = ranked[:3]
    return top3[len(top3) // 2]


def _fit_and_pad(panel_path):
    """Resize panel to fit inside 1280×720, centre on black canvas."""
    img = Image.open(panel_path).convert("RGB")
    img.thumbnail((THUMB_W, THUMB_H), Image.LANCZOS)
    canvas = Image.new("RGB", (THUMB_W, THUMB_H), (0, 0, 0))
    x = (THUMB_W - img.width)  // 2
    y = (THUMB_H - img.height) // 2
    canvas.paste(img, (x, y))
    return canvas


def _add_gradient(img):
    """Blend a transparent → 80%-black gradient over the bottom 40%."""
    overlay    = Image.new("RGBA", (THUMB_W, THUMB_H), (0, 0, 0, 0))
    draw       = ImageDraw.Draw(overlay)
    grad_start = int(THUMB_H * 0.6)

    for y in range(grad_start, THUMB_H):
        alpha = int((y - grad_start) / (THUMB_H - grad_start) * 204)
        draw.line([(0, y), (THUMB_W, y)], fill=(0, 0, 0, alpha))

    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _text_size(draw, text, font):
    try:
        bb = draw.textbbox((0, 0), text, font=font)
        return bb[2] - bb[0], bb[3] - bb[1]
    except Exception:
        return len(text) * (getattr(font, "size", 12) // 2), getattr(font, "size", 12)


def _badge(img, text, font, x, y, bg=(210, 30, 30), pad=12, radius=10):
    """Rounded-rectangle badge with coloured background and white text."""
    draw    = ImageDraw.Draw(img)
    tw, th  = _text_size(draw, text, font)
    rx1, ry1 = x - pad, y - pad
    rx2, ry2 = x + tw + pad, y + th + pad
    draw.rounded_rectangle([rx1, ry1, rx2, ry2], radius=radius, fill=bg)
    draw.text((x, y), text, fill="white", font=font)
    return img


def generate_thumbnail(panels, scenes, manhwa_title, chapter_label, run_id):
    """
    Generate a 1280×720 JPEG thumbnail.
    Returns path on success, None on failure.
    """
    _ensure_font()
    os.makedirs(THUMBNAILS_DIR, exist_ok=True)

    panel = _pick_panel(panels)
    if not panel:
        print("  [Thumbnail] No valid panels — skipping")
        return None

    try:
        img  = _fit_and_pad(panel)
        img  = _add_gradient(img)
        draw = ImageDraw.Draw(img)

        # ── Title: top-left, 64pt ─────────────────────────────────────────────
        tf   = _font(64)
        draw.text((20, 20), manhwa_title[:30], fill="white", font=tf,
                  stroke_width=2, stroke_fill="black")

        # ── Chapter: bottom-right, 48pt ───────────────────────────────────────
        cf      = _font(48)
        cw, _   = _text_size(draw, chapter_label, cf)
        draw.text((THUMB_W - cw - 20, THUMB_H - 70), chapter_label,
                  fill="white", font=cf, stroke_width=2, stroke_fill="black")

        # ── FULL RECAP badge: top-right, 36pt ─────────────────────────────────
        bf       = _font(36)
        btext    = "FULL RECAP"
        bw, _    = _text_size(draw, btext, bf)
        badge_x  = THUMB_W - bw - 12 - 20
        _badge(img, btext, bf, badge_x, 20)

        out = os.path.join(THUMBNAILS_DIR, f"{run_id}_thumb.jpg")
        img.save(out, "JPEG", quality=95)
        print(f"  [Thumbnail] Saved: {os.path.basename(out)}")
        return out

    except Exception as e:
        print(f"  [Thumbnail] Error: {e}")
        return None
