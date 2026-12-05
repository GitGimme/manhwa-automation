import json
import tempfile
import unittest
from pathlib import Path

from modules.chapter_localizer import (
    LocalizationError, _atomic_json, _json_from_response,
    translate_chapter_segments,
)


class ChapterLocalizerTests(unittest.TestCase):
    def test_parses_json_fence(self):
        fenced = chr(96) * 3 + "json" + chr(10) + '{"segments": []}' + chr(10) + chr(96) * 3
        self.assertEqual(_json_from_response(fenced), {"segments": []})

    def test_rejects_non_json(self):
        with self.assertRaises(LocalizationError):
            _json_from_response("not json")

    def test_atomic_json_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "manifest.json"
            _atomic_json(path, {"text": "こんにちは", "items": [1, 2]})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                             {"text": "こんにちは", "items": [1, 2]})

    def test_translation_rejects_missing_segment(self):
        class FakeClient:
            class Chat:
                class Completions:
                    @staticmethod
                    def create(**kwargs):
                        class Message:
                            content = '{"translations":[{"id":"P001_T001","translated_text":"Hello"}]}'
                        class Choice:
                            message = Message()
                        class Response:
                            choices = [Choice()]
                        return Response()
                completions = Completions()
            chat = Chat()

        segments = [
            {"id":"P001_T001","panel_index":0,"text_type":"dialogue","source_text":"Hola","confidence":0.9},
            {"id":"P001_T002","panel_index":0,"text_type":"dialogue","source_text":"Adiós","confidence":0.9},
        ]
        context = {"chapter_summary":"","characters":[],"glossary":[],
                   "continuity_notes":[],"uncertain_items":[]}
        with self.assertRaises(LocalizationError):
            translate_chapter_segments(FakeClient(),"Test",1,"es",segments,context)


if __name__ == "__main__":
    unittest.main()
