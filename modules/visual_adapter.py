"""Conservative, non-destructive panel cleanup and English lettering.

This is a deterministic baseline, not generative restoration: OpenCV inpainting
fills detected text masks, and Pillow typesets the translated text into the same
regions. Difficult artwork and any text-fit failures are explicitly flagged for
human review. Original panel files are never written.
"""
import json
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


class VisualAdaptationError(RuntimeError):
    """Raised when a panel cannot be safely adapted."""


def _bbox_pixels(bbox, width, height, padding_pct=1.0):
    """Convert percentage coordinates to a clipped pixel rectangle."""
    if not isinstance(bbox, dict):
        raise VisualAdaptationError("Text segment has no bounding box.")
    try:
        x = float(bbox["x_pct"])
        y = float(bbox["y_pct"])
        w = float(bbox["w_pct"])
        h = float(bbox["h_pct"])
    except (KeyError, TypeError, ValueError) as exc:
        raise VisualAdaptationError("Invalid text bounding box.") from exc
    if w <= 0 or h <= 0:
        raise VisualAdaptationError("Text bounding box has no area.")
    pad_x = width * padding_pct / 100.0
    pad_y = height * padding_pct / 100.0
    left = max(0, int((x / 100.0) * width - pad_x))
    top = max(0, int((y / 100.0) * height - pad_y))
    right = min(width, int(((x + w) / 100.0) * width + pad_x))
    bottom = min(height, int(((y + h) / 100.0) * height + pad_y))
    if right <= left or bottom <= top:
        raise VisualAdaptationError("Text bounding box is outside the panel.")
    return left, top, right, bottom


def _font(font_path, size):
    try:
        if font_path and Path(font_path).is_file():
            return ImageFont.truetype(font_path, size=size)
        project_font = Path(__file__).resolve().parent.parent / "assets" / "Roboto-Bold.ttf"
        if project_font.is_file():
            return ImageFont.truetype(str(project_font), size=size)
        return ImageFont.truetype("DejaVuSans.ttf", size=size)
    except OSError:
        return ImageFont.load_default()


def _wrap_text(draw, text, font, max_width):
    """Wrap text by measured glyph width while preserving explicit line breaks."""
    lines = []
    for paragraph in str(text).splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = current + " " + word
            if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def _layout_text(draw, text, box, font_path=None, min_size=9, max_size=None,
                 margin=4, spacing=2):
    left, top, right, bottom = box
    available_w = max(1, right - left - margin * 2)
    available_h = max(1, bottom - top - margin * 2)
    if max_size is None:
        max_size = max(min_size, min(64, int(available_h * 0.8)))
    for size in range(max_size, min_size - 1, -1):
        font = _font(font_path, size)
        lines = _wrap_text(draw, text, font, available_w)
        heights = []
        widths = []
        for line in lines:
            bounds = draw.textbbox((0, 0), line or " ", font=font)
            widths.append(bounds[2] - bounds[0])
            heights.append(bounds[3] - bounds[1])
        total_h = sum(heights) + spacing * max(0, len(lines) - 1)
        if max(widths or [0]) <= available_w and total_h <= available_h:
            return font, lines, total_h, True
    font = _font(font_path, min_size)
    lines = _wrap_text(draw, text, font, available_w)
    heights = [draw.textbbox((0, 0), line or " ", font=font)[3] -
               draw.textbbox((0, 0), line or " ", font=font)[1] for line in lines]
    return font, lines, sum(heights) + spacing * max(0, len(lines) - 1), False


def _render_segment(draw, text, box, font_path=None, min_size=9,
                    max_size=None, text_color=(20, 20, 20),
                    outline_color=(255, 255, 255), outline_width=1):
    left, top, right, bottom = box
    font, lines, total_h, fits = _layout_text(
        draw, text, box, font_path=font_path,
        min_size=min_size, max_size=max_size
    )
    if not fits:
        return False
    y = top + max(2, (bottom - top - total_h) // 2)
    spacing = max(1, int(getattr(font, "size", min_size) * 0.12))
    for line in lines:
        bounds = draw.textbbox((0, 0), line or " ", font=font)
        line_w = bounds[2] - bounds[0]
        x = left + max(2, (right - left - line_w) // 2)
        draw.text((x, y), line, font=font, fill=text_color,
                  stroke_width=outline_width, stroke_fill=outline_color)
        y += bounds[3] - bounds[1] + spacing
    return True


def adapt_panel(source_path, segments, cleaned_path, localized_path,
                inpaint_radius=3, mask_padding_pct=0.8,
                font_path=None, min_font_size=9):
    """Create cleaned and English-lettered copies; never modify source_path."""
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise VisualAdaptationError(
            "OpenCV and NumPy are required for inpainting."
        ) from exc

    source_path = Path(source_path)
    if not source_path.is_file():
        raise VisualAdaptationError("Source panel does not exist: " + str(source_path))
    with Image.open(source_path) as original:
        rgb = original.convert("RGB")
    width, height = rgb.size
    mask = np.zeros((height, width), dtype=np.uint8)
    layout_boxes = {}
    review = []
    for segment in segments:
        segment_id = str(segment.get("id", "unknown"))
        try:
            mask_box = _bbox_pixels(segment.get("bbox_pct"), width, height,
                                    padding_pct=mask_padding_pct)
            layout_box = _bbox_pixels(
                segment.get("layout_bbox_pct") or segment.get("bbox_pct"),
                width, height, padding_pct=0
            )
            layout_boxes[segment_id] = layout_box
            left, top, right, bottom = mask_box
            cv2.rectangle(mask, (left, top), (right - 1, bottom - 1), 255, -1)
        except VisualAdaptationError as exc:
            review.append({"id": segment_id, "reason": str(exc)})

    image_array = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
    if mask.any():
        restored = cv2.inpaint(image_array, mask, float(inpaint_radius),
                               cv2.INPAINT_TELEA)
    else:
        restored = image_array
    cleaned = Image.fromarray(cv2.cvtColor(restored, cv2.COLOR_BGR2RGB))

    cleaned_path = Path(cleaned_path)
    localized_path = Path(localized_path)
    cleaned_path.parent.mkdir(parents=True, exist_ok=True)
    localized_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned.save(cleaned_path, quality=95)

    localized = cleaned.copy()
    draw = ImageDraw.Draw(localized)
    rendered_ids = []
    for segment in segments:
        segment_id = str(segment.get("id", "unknown"))
        box = layout_boxes.get(segment_id)
        translated = str(segment.get("translated_text", "")).strip()
        if not box:
            continue
        if not translated:
            review.append({"id": segment_id, "reason": "Missing English translation."})
            continue
        if _render_segment(draw, translated, box, font_path=font_path,
                           min_size=min_font_size):
            rendered_ids.append(segment_id)
            if str(segment.get("text_type", "")).lower() == "sfx":
                review.append({
                    "id": segment_id,
                    "reason": "Stylized sound effects need art-directed lettering review."
                })
        else:
            review.append({
                "id": segment_id,
                "reason": "English text does not fit at the minimum readable font size."
            })
    localized.save(localized_path, quality=95)
    return {
        "source_path": str(source_path),
        "cleaned_path": str(cleaned_path),
        "localized_path": str(localized_path),
        "segments_rendered": rendered_ids,
        "review_required": review,
        "status": "review_required" if review else "adapted",
        "warning": (
            "OpenCV Telea inpainting is a conservative baseline. Inspect complex "
            "line art, gradients, faces, and overlapping effects before publication."
        ),
    }


def adapt_chapter(source_manifest_path, translation_manifest_path,
                  cleaned_dir, localized_dir, font_path=None,
                  inpaint_radius=3, mask_padding_pct=0.8,
                  min_font_size=9):
    """Adapt every panel using the matching OCR geometry and English segment IDs."""
    with Path(source_manifest_path).open(encoding="utf-8") as stream:
        source_data = json.load(stream)
    with Path(translation_manifest_path).open(encoding="utf-8") as stream:
        translation_data = json.load(stream)

    translations = {
        item["id"]: item for item in translation_data.get("translations", [])
        if isinstance(item, dict) and item.get("id")
    }
    segments_by_panel = {}
    for segment in source_data.get("segments", []):
        item = dict(segment)
        translated = translations.get(item.get("id"))
        if translated:
            item["translated_text"] = translated.get("translated_text", "")
            item["translation_confidence"] = translated.get("translation_confidence", 0.0)
        segments_by_panel.setdefault(item.get("panel_index"), []).append(item)

    cleaned_dir, localized_dir = Path(cleaned_dir), Path(localized_dir)
    cleaned_dir.mkdir(parents=True, exist_ok=True)
    localized_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for panel in source_data.get("panels", []):
        index = panel["panel_index"]
        source = Path(panel["source_path"])
        suffix = source.suffix.lower() or ".png"
        cleaned_path = cleaned_dir / ("panel_%04d_cleaned%s" % (index + 1, suffix))
        localized_path = localized_dir / ("panel_%04d_en%s" % (index + 1, suffix))
        result = adapt_panel(
            source, segments_by_panel.get(index, []), cleaned_path, localized_path,
            inpaint_radius=inpaint_radius, mask_padding_pct=mask_padding_pct,
            font_path=font_path or os.getenv("LOCALIZATION_FONT_PATH"),
            min_font_size=min_font_size,
        )
        results.append(result)

    review = []
    for panel_index, result in enumerate(results):
        for item in result["review_required"]:
            review.append({"panel_index": panel_index, **item})
    report = {
        "schema_version": 1,
        "manhwa": source_data.get("manhwa"),
        "chapter": source_data.get("chapter"),
        "panel_results": results,
        "review_required": review,
        "status": "review_required" if review else "adapted",
    }
    report_path = localized_dir / "visual_adaptation_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    return report
