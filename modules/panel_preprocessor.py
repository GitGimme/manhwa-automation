"""
panel_preprocessor.py

Pre-processes manhwa panels into landscape video clips before
sending to Shotstack. This gives much better results than
relying on Shotstack's fit/zoom logic.

For each panel:
- If portrait (tall): split into overlapping 16:9 crops, create
  a scrolling video that pans top to bottom
- If landscape (wide): single 16:9 crop of the full panel
- If square-ish: centered 16:9 crop with slight zoom

Output: .mp4 clip per panel, ready to upload as video asset
"""

import os
import subprocess
import tempfile


CANVAS_W = 1920
CANVAS_H = 1080
CANVAS_RATIO = CANVAS_W / CANVAS_H  # 1.777


def get_dimensions(path):
    """Get image width and height."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            return img.size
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


def make_panel_video(image_path, output_path, duration=8.0):
    """
    Convert a single panel image into a video clip that
    scrolls through the panel vertically (for portrait panels)
    or shows the full panel (for landscape panels).

    Args:
        image_path: path to the panel image
        output_path: where to save the .mp4
        duration: how long the clip should be in seconds

    Returns: output_path if successful, None otherwise
    """
    w, h = get_dimensions(image_path)
    if not w or not h:
        return None

    aspect = w / h

    if aspect < 0.75:
        # PORTRAIT panel — scroll from top to bottom
        # Scale width to canvas width, scroll height
        filter_str = _portrait_scroll_filter(w, h, duration)
    elif aspect > 1.5:
        # LANDSCAPE panel — zoom in from center
        filter_str = _landscape_filter(w, h, duration)
    else:
        # SQUARE-ISH — gentle zoom in
        filter_str = _square_filter(w, h, duration)

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-i", image_path,
        "-vf", filter_str,
        "-t", str(duration),
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        "-r", "30",
        output_path
    ]

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode == 0 and os.path.exists(output_path):
        return output_path
    else:
        print(f"  [Preprocess] ffmpeg error: {result.stderr[-200:]}")
        return None


def _portrait_scroll_filter(w, h, duration):
    """
    For tall portrait panels.
    Scale so width fills canvas, then scroll vertically from top to bottom.
    """
    fps     = 30
    frames  = int(duration * fps)

    # Scale width to CANVAS_W, keep aspect ratio
    scale_h = int(h * CANVAS_W / w)

    # Vertical scroll distance
    scroll  = max(0, scale_h - CANVAS_H)
    fps_str = str(fps)

    return (
        f"scale={CANVAS_W}:{scale_h}:flags=lanczos,"
        f"pad={CANVAS_W}:{max(scale_h, CANVAS_H)}:0:0:black,"
        f"crop={CANVAS_W}:{CANVAS_H}:0:'if(gte(t,0), min({scroll}*t/{duration}, {scroll}), 0)',"
        f"setsar=1"
    )


def _landscape_filter(w, h, duration):
    """
    For wide landscape panels.
    Scale height to canvas height, center crop to canvas width.
    """
    scale_w = int(w * CANVAS_H / h)

    if scale_w >= CANVAS_W:
        # Wide enough — center crop
        x_offset = (scale_w - CANVAS_W) // 2
        return (
            f"scale={scale_w}:{CANVAS_H}:flags=lanczos,"
            f"crop={CANVAS_W}:{CANVAS_H}:{x_offset}:0,"
            f"setsar=1"
        )
    else:
        # Not wide enough — scale to width and pad
        scale_h = int(h * CANVAS_W / w)
        y_offset = (scale_h - CANVAS_H) // 2 if scale_h > CANVAS_H else 0
        return (
            f"scale={CANVAS_W}:{scale_h}:flags=lanczos,"
            f"crop={CANVAS_W}:{CANVAS_H}:0:{y_offset},"
            f"setsar=1"
        )


def _square_filter(w, h, duration):
    """
    For square-ish panels.
    Scale to fill canvas then gentle zoom in.
    """
    fps    = 30
    frames = int(duration * fps)

    # Scale to cover canvas
    if w / h > CANVAS_RATIO:
        scale = f"scale={CANVAS_W}:-1:flags=lanczos"
        crop  = f"crop={CANVAS_W}:{CANVAS_H}:0:'(ih-{CANVAS_H})/2'"
    else:
        scale = f"scale=-1:{CANVAS_H}:flags=lanczos"
        crop  = f"crop={CANVAS_W}:{CANVAS_H}:'(iw-{CANVAS_W})/2':0"

    return f"{scale},{crop},setsar=1"


def preprocess_panels(panel_paths, output_dir, duration_map=None, verbose=True):
    """
    Convert a list of panel images to video clips.

    Args:
        panel_paths: list of image file paths
        output_dir: where to save video clips
        duration_map: dict mapping panel_path -> duration in seconds
                      if None, uses 8s per panel
        verbose: print progress

    Returns: list of output video paths (same order as input)
    """
    os.makedirs(output_dir, exist_ok=True)
    results = []

    for i, path in enumerate(panel_paths):
        w, h = get_dimensions(path)
        aspect = (w/h) if w and h else 1.0
        duration = (duration_map or {}).get(path, 8.0)

        base = os.path.splitext(os.path.basename(path))[0]
        out  = os.path.join(output_dir, f"{base}_clip.mp4")

        if verbose:
            orientation = "portrait" if aspect < 0.75 else "landscape" if aspect > 1.5 else "square"
            print(f"  [{i+1}/{len(panel_paths)}] {os.path.basename(path)} "
                  f"({w}x{h} {orientation} {duration:.1f}s)...", end=" ", flush=True)

        result = make_panel_video(path, out, duration)
        if result:
            if verbose:
                mb = os.path.getsize(result) / (1024*1024)
                print(f"OK ({mb:.1f}MB)")
            results.append(result)
        else:
            if verbose:
                print("FAILED — using original image")
            results.append(path)  # fallback to original

    return results
