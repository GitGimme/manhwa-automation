import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from modules.visual_adapter import (
    VisualAdaptationError, _bbox_pixels, _layout_text, adapt_panel
)


class VisualAdapterTests(unittest.TestCase):
    def test_bbox_clips_to_panel_edges(self):
        self.assertEqual(
            _bbox_pixels({"x_pct": 95, "y_pct": 95, "w_pct": 10, "h_pct": 10},
                         100, 100, padding_pct=0),
            (95, 95, 100, 100),
        )

    def test_bbox_rejects_zero_area(self):
        with self.assertRaises(VisualAdaptationError):
            _bbox_pixels({"x_pct": 10, "y_pct": 10, "w_pct": 0, "h_pct": 10},
                         100, 100)

    def test_layout_fits_short_text(self):
        image = Image.new("RGB", (300, 100), "white")
        draw = ImageDraw.Draw(image)
        _, _, _, fits = _layout_text(draw, "Hello", (0, 0, 300, 100))
        self.assertTrue(fits)

    def test_layout_flags_overflow(self):
        image = Image.new("RGB", (40, 20), "white")
        draw = ImageDraw.Draw(image)
        _, _, _, fits = _layout_text(
            draw, "A very long sentence that cannot fit", (0, 0, 40, 20),
            min_size=12, max_size=12
        )
        self.assertFalse(fits)

    def test_adaptation_writes_copies_without_modifying_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            cleaned = root / "cleaned.png"
            localized = root / "localized.png"
            original = Image.new("RGB", (240, 120), "white")
            draw = ImageDraw.Draw(original)
            draw.text((80, 48), "TEXT", fill="black")
            original.save(source)
            before = Image.open(source).copy()

            result = adapt_panel(
                source,
                [{
                    "id": "P001_T001",
                    "bbox_pct": {"x_pct": 32, "y_pct": 38, "w_pct": 28, "h_pct": 18},
                    "layout_bbox_pct": {"x_pct": 20, "y_pct": 20, "w_pct": 60, "h_pct": 60},
                    "translated_text": "Hello there",
                }],
                cleaned,
                localized,
            )

            self.assertTrue(cleaned.is_file())
            self.assertTrue(localized.is_file())
            self.assertEqual(result["status"], "adapted")
            with Image.open(source) as after:
                self.assertEqual(list(before.getdata()), list(after.getdata()))


if __name__ == "__main__":
    unittest.main()
