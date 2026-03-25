"""
panel_filter.py

Filters non-story panels and determines zoom strategy based on dimensions.

Zoom logic:
- Tall panel (portrait): scale to fill width, pan down slowly
- Wide panel (landscape): scale to fill height, pan right slowly  
- Square panel: zoom in on center
- All panels use zoomIn effect — NO slide effects that rotate/flip panels
"""

import os
import subprocess


def get_image_dimensions(path):
    """Get width and height using PIL."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            return img.size  # (width, height)
    except Exception:
        pass
    try:
        r = subprocess.run([
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0", path
        ], capture_output=True, text=True, timeout=10)
        parts = r.stdout.strip().split(",")
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    except Exception:
        pass
    return None, None


def is_story_panel(path):
    """
    Returns True if this looks like actual story content.
    
    Blocks:
    - Files under 30KB (icons, tiny images)
    - Images that are mostly text/black/white (credit pages, title cards)
    - Images with very high black+white pixel ratio (LRD PROJECT style pages)
    """
    # Size check
    try:
        size_kb = os.path.getsize(path) / 1024
        if size_kb < 30:
            return False
    except Exception:
        return False

    try:
        from PIL import Image, ImageStat
        with Image.open(path) as img:
            w, h = img.size

            # Minimum dimensions
            if w < 150 or h < 150:
                return False

            img_rgb = img.convert("RGB")

            # Sample at reduced size for speed
            small = img_rgb.resize((80, 80))
            pixels = list(small.getdata())
            total  = len(pixels)

            # Count near-black and near-white pixels
            black = sum(1 for r,g,b in pixels if r < 40 and g < 40 and b < 40)
            white = sum(1 for r,g,b in pixels if r > 215 and g > 215 and b > 215)
            extreme = black + white

            # Credit/title pages are typically 80%+ black+white
            if extreme / total > 0.80:
                return False

            # Check overall brightness — blank pages are very dark or very bright
            stat = ImageStat.Stat(img_rgb)
            brightness = sum(stat.mean) / 3
            if brightness < 15 or brightness > 240:
                return False

            # Check color variance — solid color pages have near-zero stddev
            std = sum(stat.stddev) / 3
            if std < 10:
                return False

    except ImportError:
        # PIL not available — just check file size
        pass
    except Exception:
        pass

    return True


def get_zoom_strategy(width, height):
    """
    Determine zoom/pan strategy based on panel dimensions.
    
    Returns (effect, fit) where:
    - effect: Shotstack effect name
    - fit: "cover" always (we want panels to fill the frame)
    
    Logic:
    - Tall portrait panels: zoomIn (Shotstack will scale to fill width)
    - Wide landscape panels: zoomIn (scale to fill height)  
    - Square panels: zoomIn center
    
    We ONLY use zoomIn/zoomOut — slide effects cause rotation issues.
    The Ken Burns zoom naturally pans across the panel as it zooms.
    """
    if not width or not height:
        return "zoomIn", "cover"

    aspect = width / height

    if aspect < 0.6:
        # Very tall portrait (typical manhwa page)
        # zoomIn will start at top and zoom toward center
        return "zoomIn", "cover"
    elif aspect < 0.9:
        # Portrait
        return "zoomOut", "cover"
    elif aspect > 1.8:
        # Very wide landscape (action spread)
        return "zoomIn", "cover"
    elif aspect > 1.2:
        # Landscape
        return "zoomOut", "cover"
    else:
        # Square-ish
        return "zoomIn", "cover"


def filter_and_analyze_panels(panel_paths, verbose=True):
    """
    Filter story panels and analyze each for zoom strategy.

    Returns list of dicts:
    [{"path": str, "width": int, "height": int,
      "effect": str, "fit": str}]
    """
    results = []
    skipped = 0

    for path in panel_paths:
        if not is_story_panel(path):
            if verbose:
                print(f"  [Filter] Skipped: {os.path.basename(path)}")
            skipped += 1
            continue

        w, h          = get_image_dimensions(path)
        effect, fit   = get_zoom_strategy(w, h)
        aspect_str    = f"{w/h:.2f}" if w and h else "?"

        if verbose:
            print(f"  [Filter] Keep: {os.path.basename(path)} "
                  f"({w}x{h} aspect={aspect_str}) → {effect}")

        results.append({
            "path":   path,
            "width":  w,
            "height": h,
            "effect": effect,
            "fit":    fit,
        })

    if skipped and verbose:
        print(f"  [Filter] Removed {skipped} non-story panels, "
              f"kept {len(results)}")

    return results
