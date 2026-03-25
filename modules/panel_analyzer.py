"""
panel_analyzer.py
Detects the main subject of a manhwa panel using OpenCV.
Returns a focal point (x%, y%) — where the camera should start.

Strategy:
  1. Face detection (Haar cascade) — most reliable for character panels
  2. Upper-body detection fallback
  3. Saliency map fallback — finds visually busy region
  4. Default to top-center if all else fails (manhwa action is usually top half)

Requires: pip install opencv-python numpy
"""

import cv2
import numpy as np


def get_focal_point(image_path):
    """
    Returns (fx, fy) as fractions of image width/height (0.0 to 1.0).
    fx=0.5, fy=0.25 means focus on top-center of the image.
    """
    img = cv2.imread(image_path)
    if img is None:
        return (0.5, 0.25)  # default top-center

    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # ── 1. Face detection ─────────────────────────────────────────────────────
    face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))

    if len(faces) > 0:
        # Use the largest face found
        largest = max(faces, key=lambda f: f[2] * f[3])
        fx_px = largest[0] + largest[2] // 2
        fy_px = largest[1] + largest[3] // 2
        return (fx_px / w, fy_px / h)

    # ── 2. Upper-body detection ───────────────────────────────────────────────
    upper_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_upperbody.xml")
    bodies = upper_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=3, minSize=(60, 60))

    if len(bodies) > 0:
        largest = max(bodies, key=lambda b: b[2] * b[3])
        fx_px = largest[0] + largest[2] // 2
        fy_px = largest[1] + largest[3] // 2
        return (fx_px / w, fy_px / h)

    # ── 3. Saliency map — find visually active region ─────────────────────────
    try:
        saliency = cv2.saliency.StaticSaliencySpectralResidual_create()
        _, sal_map = saliency.computeSaliency(img)
        sal_map = (sal_map * 255).astype(np.uint8)

        # Find the region with highest saliency
        _, _, _, max_loc = cv2.minMaxLoc(sal_map)
        fx_px, fy_px = max_loc
        return (fx_px / w, fy_px / h)
    except Exception:
        pass

    # ── 4. Default: top-center ────────────────────────────────────────────────
    # Manhwa panels almost always have the main subject in the top half
    return (0.5, 0.25)
