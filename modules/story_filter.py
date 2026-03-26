"""
story_filter.py — detect non-story panels before sending to Railway

Non-story panels include:
  - Dark chapter-title / splash pages   (high black ratio, very little else)
  - Blank / credits / author-note pages (very high white ratio)
  - Solid uniform-fill pages            (near-zero stddev)

Designed to be conservative: only the clearest non-story panels are rejected.
Everything ambiguous passes through.
"""

import os

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False


def is_story_panel(path, panel_index=None):
    """
    Returns (is_story: bool, reason: str).

    Rejects a panel only if it clearly matches a non-story pattern:
      1. Solid fill   — stddev < 8 across whole image
      2. Dark title   — black > 65 %, white < 10 %  (chapter-title splash)
      3. White filler — white > 85 %                (credits / blank page)

    panel_index is accepted but not currently used in the heuristic
    (future: stricter rules for index 0-1).
    """
    try:
        from PIL import Image

        with Image.open(path) as img:
            rgb = img.convert("RGB").resize((80, 80))

        if _HAS_NUMPY:
            arr = __import__("numpy").array(rgb).reshape(-1, 3).astype(float)
            n      = len(arr)
            white  = ((arr[:, 0] > 210) & (arr[:, 1] > 210) & (arr[:, 2] > 210)).sum() / n
            black  = ((arr[:, 0] < 40)  & (arr[:, 1] < 40)  & (arr[:, 2] < 40)).sum()  / n
            stddev = arr.std()
        else:
            pixels = list(rgb.getdata())
            n      = len(pixels)
            white  = sum(1 for r, g, b in pixels if r > 210 and g > 210 and b > 210) / n
            black  = sum(1 for r, g, b in pixels if r < 40  and g < 40  and b < 40)  / n
            # approximate stddev via mean deviation
            mean   = sum(v for rgb_t in pixels for v in rgb_t) / (n * 3)
            stddev = (sum((v - mean) ** 2 for rgb_t in pixels for v in rgb_t) / (n * 3)) ** 0.5

        # 1. Solid fill — nearly single colour
        if stddev < 8:
            return False, f"solid fill (stddev={stddev:.1f})"

        # 2. Dark chapter-title or black transition page
        if black > 0.65 and white < 0.10:
            return False, f"dark title page (black={black:.0%})"

        # 3. Blank / credits / author-note page
        if white > 0.85:
            return False, f"blank/white page (white={white:.0%})"

        return True, "ok"

    except Exception:
        # Unreadable image — let downstream tools decide
        return True, "ok (PIL error)"


def filter_story_panels(paths):
    """
    Given a list of validated panel paths, return (story, skipped).

    story   — list of paths that pass the story filter
    skipped — list of (path, reason) tuples that were filtered out
    """
    story, skipped = [], []
    for i, p in enumerate(paths):
        ok, reason = is_story_panel(p, panel_index=i)
        if ok:
            story.append(p)
        else:
            skipped.append((p, reason))
    return story, skipped
