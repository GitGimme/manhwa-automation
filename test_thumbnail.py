"""
test_thumbnail.py

Generates a 1280x720 YouTube thumbnail.
- Claude picks the most dramatic panel
- Claude reads the panel and generates shock-value hook text
- Color grade, glow, and speed lines match the panel's vibe
- Focal point smart crop via OpenCV

Usage:
    python test_thumbnail.py
    python test_thumbnail.py --title "Solo Leveling" --chapters "1-5"
    python test_thumbnail.py --panel path/to/panel.png
"""

import os, sys, re, time, argparse, base64, math, random
from PIL import Image, ImageDraw, ImageFont, ImageStat, ImageFilter, ImageEnhance
from dotenv import load_dotenv
import anthropic

load_dotenv(os.path.join("config", ".env"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modules.panel_analyzer import get_focal_point

# ── Config ────────────────────────────────────────────────────────────────────
W, H              = 1280, 720
from modules.paths import THUMBNAILS_DIR as OUTPUT_DIR, PANELS_DIR
USED_PANELS_LOG = os.path.join(OUTPUT_DIR, "used_panels.txt")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
os.makedirs(OUTPUT_DIR, exist_ok=True)

DEFAULT_TITLE    = "Omniscient Reader's Viewpoint"
DEFAULT_CHAPTERS = "1-2"


# ── Font ──────────────────────────────────────────────────────────────────────
def get_font(size):
    paths = [
        # Windows
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/verdanab.ttf",
        # Ubuntu / Debian
        "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
        # macOS
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


# ── Panel utils ───────────────────────────────────────────────────────────────
def _encode(path):
    with open(path, "rb") as f: data = f.read()
    ext  = os.path.splitext(path)[1].lower().lstrip(".")
    mime = {"jpg":"image/jpeg","jpeg":"image/jpeg","png":"image/png","webp":"image/webp"}.get(ext,"image/jpeg")
    return base64.b64encode(data).decode(), mime

def _is_interesting(path, min_std=30):
    try:
        s = ImageStat.Stat(Image.open(path).convert("L").resize((64,64)))
        return 20 < s.mean[0] < 220 and s.stddev[0] > min_std
    except: return True

def _load_used():
    if not os.path.exists(USED_PANELS_LOG): return set()
    return set(l.strip() for l in open(USED_PANELS_LOG) if l.strip())

def _mark_used(path):
    with open(USED_PANELS_LOG, "a") as f: f.write(os.path.basename(path)+"\n")

def get_all_panels(chapter_dir=None):
    base = chapter_dir or os.path.join("assets", "panels")
    exts = {".png",".jpg",".jpeg",".webp"}
    out  = []
    for root, _, files in os.walk(base):
        for f in sorted(files):
            if os.path.splitext(f)[1].lower() in exts:
                p = os.path.join(root, f)
                if _is_interesting(p): out.append(p)
    return out

def _fallback_panel(panels):
    if not panels: return None
    start = max(0, int(len(panels)*0.65))
    return panels[start + len(panels[start:])//2]


# ── Claude: pick panel + analyze vibe ────────────────────────────────────────
def analyze_panel(panel_path, manhwa_title, chapters):
    """
    Single Claude call that:
    1. Picks nothing (panel already chosen) — reads the chosen panel
    2. Returns: hook text, vibe (dark/hype/shock/emotional), accent color
    """
    if not ANTHROPIC_API_KEY:
        return "EVERYTHING CHANGES NOW", "dark", (220,30,30)

    b64, mime = _encode(panel_path)
    client    = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    prompt = (
        f"You are creating a YouTube thumbnail for a manhwa recap channel.\n"
        f"Manhwa: {manhwa_title}\n"
        f"Chapters: {chapters}\n\n"
        f"Look at this panel and respond with EXACTLY this format (no other text):\n\n"
        f"HOOK: [5-8 word shock/hype line in ALL CAPS that makes someone stop scrolling. "
        f"Examples: 'HE READS THE FUTURE AND USES IT', 'THE WORLD ENDS AND ONLY HE KNOWS WHY', "
        f"'EVERYONE DIES EXCEPT THE ONE READER'. Make it specific to what's in the panel.]\n"
        f"VIBE: [one word: dark / hype / shock / emotional]\n"
        f"COLOR: [hex color that matches the dominant mood, e.g. #CC1E1E for danger, #1E6BCC for mystery]\n"
    )

    try:
        resp = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=120,
            messages=[{"role":"user","content":[
                {"type":"image","source":{"type":"base64","media_type":mime,"data":b64}},
                {"type":"text","text":prompt}
            ]}]
        )
        text = resp.content[0].text.strip()
        hook  = re.search(r"HOOK:\s*(.+)", text)
        vibe  = re.search(r"VIBE:\s*(\w+)", text)
        color = re.search(r"COLOR:\s*(#[0-9A-Fa-f]{6})", text)

        hook_text  = hook.group(1).strip() if hook else "EVERYTHING CHANGES NOW"
        vibe_str   = vibe.group(1).lower() if vibe else "dark"
        accent_hex = color.group(1) if color else "#CC1E1E"
        r = int(accent_hex[1:3],16); g = int(accent_hex[3:5],16); b = int(accent_hex[5:7],16)

        print(f"  🎬 Vibe: {vibe_str} | Color: {accent_hex}")
        print(f"  💥 Hook: {hook_text}")
        return hook_text, vibe_str, (r,g,b)

    except Exception as e:
        print(f"  ⚠️  Claude analysis failed: {e}")
        return "EVERYTHING CHANGES NOW", "dark", (220,30,30)


def pick_best_panel(panels, sample_every=3):
    if not ANTHROPIC_API_KEY:
        return _fallback_panel(panels)

    used  = _load_used()
    fresh = [p for p in panels if os.path.basename(p) not in used]
    pool  = fresh if fresh else panels
    if used and len(fresh) < len(panels):
        print(f"  ↩️  Skipping {len(panels)-len(fresh)} used panels")

    sampled    = pool[::sample_every]
    tail       = pool[max(0,len(pool)-10):]
    candidates = list(dict.fromkeys(sampled+tail))
    print(f"  Asking Claude to pick best panel ({len(candidates)} candidates)...")

    client  = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    content = []
    for i, path in enumerate(candidates):
        b64, mime = _encode(path)
        content += [
            {"type":"image","source":{"type":"base64","media_type":mime,"data":b64}},
            {"type":"text","text":f"Panel {i+1} ({os.path.basename(path)})"}
        ]
    content.append({"type":"text","text":(
        "Pick the ONE panel that makes the best YouTube thumbnail.\n"
        "Prioritize: intense emotion, action, dramatic reveal, clear faces.\n"
        "Reject: text-heavy, ads, blank, transition panels.\n"
        "Reply with ONLY the filename. Example: panel_036.png"
    )})

    try:
        resp = client.messages.create(model="claude-sonnet-4-5", max_tokens=50,
                                       messages=[{"role":"user","content":content}])
        name = resp.content[0].text.strip().lower()
        print(f"  Claude picked: {name}")
        for p in panels:
            if os.path.basename(p).lower() == name:
                _mark_used(p); return p
        for p in panels:
            if name in os.path.basename(p).lower():
                _mark_used(p); return p
        return _fallback_panel(pool)
    except Exception as e:
        print(f"  ⚠️  Panel pick failed: {e}")
        return _fallback_panel(pool)


# ── Effects ───────────────────────────────────────────────────────────────────

def apply_color_grade(img, vibe, accent):
    """Apply vibe-matched color grade to the panel."""
    arr = img.convert("RGB")

    if vibe == "dark":
        # Deep contrast, slight blue-teal shift
        arr = ImageEnhance.Contrast(arr).enhance(1.3)
        arr = ImageEnhance.Brightness(arr).enhance(0.85)
        arr = ImageEnhance.Color(arr).enhance(0.8)
        # Blue tint overlay
        tint = Image.new("RGB", arr.size, (10, 20, 60))
        arr  = Image.blend(arr, tint, 0.12)

    elif vibe == "hype":
        # High saturation, warm
        arr = ImageEnhance.Contrast(arr).enhance(1.2)
        arr = ImageEnhance.Color(arr).enhance(1.4)
        arr = ImageEnhance.Brightness(arr).enhance(1.05)

    elif vibe == "shock":
        # High contrast, slight red tint
        arr = ImageEnhance.Contrast(arr).enhance(1.5)
        arr = ImageEnhance.Brightness(arr).enhance(0.9)
        tint = Image.new("RGB", arr.size, (60, 0, 0))
        arr  = Image.blend(arr, tint, 0.15)

    elif vibe == "emotional":
        # Warm, soft, slightly desaturated
        arr = ImageEnhance.Color(arr).enhance(0.75)
        arr = ImageEnhance.Brightness(arr).enhance(1.1)
        tint = Image.new("RGB", arr.size, (40, 20, 10))
        arr  = Image.blend(arr, tint, 0.1)

    return arr


def draw_speed_lines(img, cx, cy, accent, vibe):
    """
    Draw radiating speed lines from the focal point.
    Uses accent color with low opacity for a dynamic energy effect.
    """
    ov   = Image.new("RGBA", (W, H), (0,0,0,0))
    draw = ImageDraw.Draw(ov)

    num_lines  = 48
    r, g, b    = accent
    max_alpha  = 60 if vibe == "hype" else 35

    for i in range(num_lines):
        angle  = (2 * math.pi * i) / num_lines
        # Vary line length slightly for organic feel
        length = random.uniform(0.85, 1.15) * max(W, H)
        width  = random.randint(1, 4) if vibe == "hype" else random.randint(1, 2)
        alpha  = random.randint(max_alpha//2, max_alpha)

        ex = cx + length * math.cos(angle)
        ey = cy + length * math.sin(angle)

        draw.line([(cx, cy), (ex, ey)], fill=(r, g, b, alpha), width=width)

    # Blend over panel
    return Image.alpha_composite(img.convert("RGBA"), ov)


def draw_glow(img, fx, fy, accent, vibe):
    """
    Add a soft radial glow centered on the focal subject.
    Simulates bloom/light emanating from the character.
    """
    r, g, b   = accent
    intensity = 180 if vibe in ("hype","shock") else 100
    radius    = int(min(W,H) * 0.45)

    glow = Image.new("RGBA", (W,H), (0,0,0,0))
    draw = ImageDraw.Draw(glow)

    cx = int(fx * W)
    cy = int(fy * H)

    # Draw concentric ellipses fading out
    steps = 30
    for s in range(steps, 0, -1):
        alpha = int(intensity * (s/steps) ** 2.5)
        rw    = int(radius * s / steps)
        rh    = int(radius * 0.7 * s / steps)
        bbox  = [cx-rw, cy-rh, cx+rw, cy+rh]
        draw.ellipse(bbox, fill=(r, g, b, alpha))

    blurred = glow.filter(ImageFilter.GaussianBlur(radius=40))
    return Image.alpha_composite(img.convert("RGBA"), blurred)


def draw_vignette(img, vibe):
    """Strong edge vignette to focus attention on center."""
    ov   = Image.new("RGBA", (W,H), (0,0,0,0))
    draw = ImageDraw.Draw(ov)
    strength = 200 if vibe in ("dark","shock") else 140
    steps    = 80
    for s in range(steps):
        t = s / steps
        alpha = int(strength * t**2.5)
        margin_x = int(W * 0.5 * t)
        margin_y = int(H * 0.5 * t)
        draw.rectangle(
            [margin_x, margin_y, W-margin_x, H-margin_y],
            outline=(0,0,0,alpha), width=4
        )
    return Image.alpha_composite(img.convert("RGBA"), ov)


# ── Main thumbnail composer ───────────────────────────────────────────────────

def generate_thumbnail(panel_path, title, chapters, hook, vibe, accent, output_path):
    """
    Full thumbnail pipeline:
    1. Smart focal crop
    2. Color grade matching vibe
    3. Speed lines from focal point
    4. Glow bloom on subject
    5. Vignette
    6. Gradient overlay
    7. Text + badges
    """
    print(f"  🎨 Compositing thumbnail ({vibe} vibe)...")

    # Load + focal crop
    img      = Image.open(panel_path).convert("RGB")
    sw, sh   = img.size
    try:
        fx, fy = get_focal_point(panel_path)
        print(f"  🎯 Focal: ({fx:.2f},{fy:.2f})")
    except: fx, fy = 0.5, 0.35

    if sw/sh > W/H:
        cw = int(sh*W/H)
        cx = int(fx*sw)
        x0 = max(0, min(cx-cw//2, sw-cw))
        img = img.crop((x0,0,x0+cw,sh))
    else:
        ch = int(sw*H/W)
        cy = int(fy*sh)
        y0 = max(0, min(cy-ch//2, sh-ch))
        img = img.crop((0,y0,sw,y0+ch))
    img = img.resize((W,H), Image.LANCZOS)

    # Color grade
    img = apply_color_grade(img, vibe, accent)

    # Speed lines — origin at focal point
    slx = int(fx * W)
    sly = int(fy * H)
    img = draw_speed_lines(img, slx, sly, accent, vibe)

    # Glow bloom
    img = draw_glow(img, fx, fy, accent, vibe)

    # Vignette
    img = draw_vignette(img, vibe)

    # Gradient overlay (bottom heavy so text is always readable)
    ov  = Image.new("RGBA", (W,H), (0,0,0,0))
    ovd = ImageDraw.Draw(ov)
    for i in range(H):
        ovd.line([(0,i),(W,i)], fill=(0,0,0, int(210*(i/H)**1.3)))
    for i in range(int(H*0.35)):
        ovd.line([(0,i),(W,i)], fill=(0,0,0, int(120*(1-i/(H*0.35)))))
    img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")

    draw   = ImageDraw.Draw(img)
    r,g,b  = accent

    # Fonts
    f_sm    = get_font(24)
    f_hook  = get_font(36)
    f_title = get_font(80)

    # ── Chapter badge (top left) ──────────────────────────────────────────────
    badge = f"CH. {chapters}"
    bb    = draw.textbbox((0,0), badge, font=f_sm)
    bw    = bb[2]-bb[0]+28
    draw.rounded_rectangle([(30,30),(30+bw,72)], radius=5, fill=(r,g,b))
    draw.text((44,40), badge, font=f_sm, fill=(255,255,255))

    # ── Hook text (top right) — two lines ────────────────────────────────────
    # Split hook into two roughly equal lines
    hw    = hook.split()
    mid   = max(1, len(hw)//2)
    h1    = " ".join(hw[:mid])
    h2    = " ".join(hw[mid:])
    for li, line in enumerate([h1, h2]):
        if not line: continue
        lb  = draw.textbbox((0,0), line, font=f_hook)
        lw  = lb[2]-lb[0]
        xp  = W - lw - 30
        yp  = 30 + li*46
        # Glow behind hook text
        for blur in [6,3]:
            for dx,dy in [(-blur,0),(blur,0),(0,-blur),(0,blur)]:
                draw.text((xp+dx,yp+dy), line, font=f_hook,
                          fill=(r,g,b,180), stroke_width=0)
        draw.text((xp,yp), line, font=f_hook,
                  fill=(255,230,50), stroke_width=2, stroke_fill=(0,0,0))

    # ── Accent bar ────────────────────────────────────────────────────────────
    # Title block first so bar is positioned correctly
    words, tlines, cur = title.split(), [], ""
    for w in words:
        test = (cur+" "+w).strip()
        if draw.textbbox((0,0), test, font=f_title)[2] > 880 and cur:
            tlines.append(cur); cur = w
        else: cur = test
    if cur: tlines.append(cur)

    line_h  = 88
    title_y = H - 28 - len(tlines)*line_h
    bar_y   = max(title_y - 14, H - 230)

    # Bar with glow
    draw.rectangle([(0, bar_y),(W, bar_y+6)], fill=(r,g,b))
    draw.rectangle([(0, bar_y-2),(W, bar_y+8)], fill=(r,g,b,60))

    # ── Title text ────────────────────────────────────────────────────────────
    for i, line in enumerate(tlines):
        y = title_y + i*line_h
        # Deep shadow
        draw.text((44,y+4), line, font=f_title,
                  fill=(0,0,0), stroke_width=7, stroke_fill=(0,0,0))
        # Accent color glow behind
        draw.text((40,y), line, font=f_title,
                  fill=(r,g,b,80), stroke_width=8, stroke_fill=(r,g,b,40))
        # White main text
        draw.text((40,y), line, font=f_title,
                  fill=(255,255,255), stroke_width=2, stroke_fill=(0,0,0))

    img.save(output_path, "JPEG", quality=95)
    kb = os.path.getsize(output_path)//1024
    print(f"✅ Thumbnail saved: {output_path} ({kb}KB)")
    return output_path


# ── Output path ───────────────────────────────────────────────────────────────
def build_output_path(title, chapters):
    safe = re.sub(r"[^a-z0-9]+","_",title.lower()).strip("_")
    ts   = time.strftime("%Y%m%d_%H%M%S")
    return os.path.join(OUTPUT_DIR, f"thumbnail_{safe}_ch{chapters}_{ts}.jpg")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--panel",       default=None)
    parser.add_argument("--chapter-dir", default=None)
    parser.add_argument("--title",       default=DEFAULT_TITLE)
    parser.add_argument("--chapters",    default=DEFAULT_CHAPTERS)
    parser.add_argument("--hook",        default=None, help="Override hook text")
    parser.add_argument("--output",      default=None)
    args = parser.parse_args()

    # Pick panel
    if args.panel:
        panel = args.panel
        print(f"🖼️  Using: {panel}")
    else:
        all_panels = get_all_panels(args.chapter_dir)
        if not all_panels:
            print("❌ No panels found in assets/panels/"); sys.exit(1)
        print(f"🔍 Found {len(all_panels)} interesting panels...")
        panel = pick_best_panel(all_panels)
        print(f"✅ Selected: {os.path.basename(panel)}")

    if not os.path.exists(panel):
        print(f"❌ Panel not found: {panel}"); sys.exit(1)

    # Analyze panel with Claude → hook + vibe + accent color
    print(f"\n🤖 Analyzing panel vibe...")
    hook, vibe, accent = analyze_panel(panel, args.title, args.chapters)

    # Allow manual hook override
    if args.hook:
        hook = args.hook
        print(f"  Hook overridden: {hook}")

    out = args.output or build_output_path(args.title, args.chapters)

    print(f"\n📖 {args.title} | Ch.{args.chapters}")
    print(f"💥 Hook:   {hook}")
    print(f"🎬 Vibe:   {vibe}")
    print(f"🎨 Accent: rgb{accent}")
    print(f"💾 Output: {out}\n")

    generate_thumbnail(panel, args.title, args.chapters, hook, vibe, accent, out)


if __name__ == "__main__":
    main()
