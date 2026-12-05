import json
import tempfile
import unittest
from pathlib import Path

from modules.chapter_localizer import LocalizationError, _atomic_json, _json_from_response


class ChapterLocalizerTests(unittest.TestCase):
    def test_parses_json_fence(self):
        self.assertEqual(_json_from_response('{"segments": []}'), {"segments": []})

    def test_rejects_non_json(self):
        with self.assertRaises(LocalizationError):
            _json_from_response("not json")

    def test_atomic_json_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "manifest.json"
            _atomic_json(path, {"text": "こんにちは", "items": [1, 2]})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                             {"text": "こんにちは", "items": [1, 2]})


if __name__ == "__main__":
    unittest.main()
