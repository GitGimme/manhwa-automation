import unittest

from modules.visual_adapter import _bbox_pixels, _layout_text
from PIL import Image, ImageDraw


class VisualAdapterTests(unittest.TestCase):
    def test_bbox_clips_to_panel_edges(self):
        self.assertEqual(
            _bbox_pixels({"x_pct": 95, "y_pct": 95, "w_pct": 10, "h_pct": 10},
                         100, 100, padding_pct=0),
            (95, 95, 100, 100),
        )

    def test_bbox_rejects_zero_area(self):
        with self.assertRaises(Exception):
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


if __name__ == "__main__":
    unittest.main()
