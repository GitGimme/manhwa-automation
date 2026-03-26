"""
check_panels.py — inspect panels before sending to Railway

Usage:
    python check_panels.py                        # current chapter from session
    python check_panels.py "Solo Leveling" 1      # specific manhwa + chapter
    python check_panels.py "Solo Leveling" 1 --all  # show passing panels too
"""

import os
import sys
import argparse

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "config", ".env"))

from modules.paths import chapter_panels_dir, safe_name
from modules.chapter_tracker import get_current_manhwa_and_chapter

EXTS = (".jpg", ".jpeg", ".png", ".webp")


def analyse_panel(path):
    """
    Return a dict with size_kb, width, height, pass_new, pass_old, reject_reason.
    pass_new  = what render.py does now (size + dimensions only)
    pass_old  = what render.py did before (+ black/white ratio + stddev)
    """
    info = {
        "path":           path,
        "name":           os.path.basename(path),
        "size_kb":        os.path.getsize(path) / 1024,
        "width":          None,
        "height":         None,
        "bw_ratio":       None,
        "stddev":         None,
        "pass_new":       False,
        "pass_old":       False,
        "reject_reason":  "",
    }

    if info["size_kb"] < 30:
        info["reject_reason"] = "too small (<30 KB)"
        return info

    try:
        from PIL import Image, ImageStat
        with Image.open(path) as img:
            w, h = img.size
            info["width"]  = w
            info["height"] = h

            if w < 150 or h < 150:
                info["reject_reason"] = f"tiny image ({w}x{h})"
                return info

            # New filter passes here
            info["pass_new"] = True

            # Old filter: black/white ratio + stddev
            rgb = img.convert("RGB")
            pixels = list(rgb.resize((80, 80)).getdata())
            black  = sum(1 for r, g, b in pixels if r < 40  and g < 40  and b < 40)
            white  = sum(1 for r, g, b in pixels if r > 215 and g > 215 and b > 215)
            bw     = (black + white) / len(pixels)
            info["bw_ratio"] = bw

            stddev = sum(ImageStat.Stat(rgb).stddev) / 3
            info["stddev"] = stddev

            if bw > 0.80:
                info["reject_reason"] = f"old: b/w ratio {bw:.0%} > 80%"
            elif stddev < 10:
                info["reject_reason"] = f"old: stddev {stddev:.1f} < 10"
            else:
                info["pass_old"] = True

    except Exception as e:
        info["pass_new"]      = True   # render.py treats PIL errors as pass
        info["pass_old"]      = True
        info["reject_reason"] = f"PIL error (treated as pass): {e}"

    return info


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manhwa",  nargs="?", help="Manhwa title")
    parser.add_argument("chapter", nargs="?", type=int, help="Chapter number")
    parser.add_argument("--all",   action="store_true",
                        help="Show passing panels too (default: only show rejects)")
    args = parser.parse_args()

    if args.manhwa and args.chapter:
        title   = args.manhwa
        chapter = args.chapter
    else:
        manhwa, chapter, _ = get_current_manhwa_and_chapter()
        title = manhwa["title"]
        print(f"Using current chapter: {title} Ch.{chapter}\n")

    panel_dir = chapter_panels_dir(title, chapter)
    if not os.path.isdir(panel_dir):
        print(f"Panel directory not found: {panel_dir}")
        sys.exit(1)

    panels = sorted([
        os.path.join(panel_dir, f)
        for f in os.listdir(panel_dir)
        if f.lower().endswith(EXTS)
    ])

    if not panels:
        print(f"No panels found in {panel_dir}")
        sys.exit(1)

    print(f"Scanning {len(panels)} panels in {panel_dir}/\n")

    results        = [analyse_panel(p) for p in panels]
    pass_new       = [r for r in results if r["pass_new"]]
    old_rejects    = [r for r in results if r["pass_new"] and not r["pass_old"]]
    size_rejects   = [r for r in results if not r["pass_new"]]
    total_size_mb  = sum(r["size_kb"] for r in pass_new) / 1024

    # ── Summary ──────────────────────────────────────────────────────────────
    print(f"{'─'*64}")
    print(f"  SUMMARY")
    print(f"{'─'*64}")
    print(f"  Total panels       : {len(results)}")
    print(f"  Pass (current)     : {len(pass_new)}  ← these go to Railway")
    print(f"  Rejected (size/dim): {len(size_rejects)}")
    print(f"  Old filter would   : reject {len(old_rejects)} extra panels that now pass")
    print(f"  Payload size est.  : {total_size_mb:.1f} MB (panels only)")
    print()

    # ── Panels rejected by both old and new ──────────────────────────────────
    if size_rejects:
        print(f"{'─'*64}")
        print(f"  REJECTED (too small / tiny dimensions)")
        print(f"{'─'*64}")
        for r in size_rejects:
            dim = f"{r['width']}x{r['height']}" if r['width'] else "?"
            print(f"  {r['name']:<28}  {r['size_kb']:6.1f} KB  {dim:<10}  {r['reject_reason']}")
        print()

    # ── Panels that old filter killed but new filter keeps ───────────────────
    if old_rejects:
        print(f"{'─'*64}")
        print(f"  WOULD HAVE BEEN WRONGLY REJECTED by old render.py")
        print(f"{'─'*64}")
        for r in old_rejects:
            dim = f"{r['width']}x{r['height']}"
            bw  = f"{r['bw_ratio']:.0%}" if r["bw_ratio"] is not None else "?"
            sd  = f"{r['stddev']:.1f}"   if r["stddev"]   is not None else "?"
            print(f"  {r['name']:<28}  {r['size_kb']:6.1f} KB  {dim:<12}  "
                  f"b/w={bw}  stddev={sd}  ← {r['reject_reason']}")
        print()

    # ── Passing panels (only with --all) ─────────────────────────────────────
    if args.all and pass_new:
        print(f"{'─'*64}")
        print(f"  PASSING PANELS")
        print(f"{'─'*64}")
        for r in pass_new:
            dim  = f"{r['width']}x{r['height']}" if r['width'] else "?"
            flag = "  [would have failed old]" if not r["pass_old"] else ""
            print(f"  {r['name']:<28}  {r['size_kb']:6.1f} KB  {dim}{flag}")
        print()


if __name__ == "__main__":
    main()
