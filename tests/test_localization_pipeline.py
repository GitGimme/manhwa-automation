import unittest
from unittest.mock import patch

from modules.localization_pipeline import localize_and_adapt_chapter


class LocalizationPipelineTests(unittest.TestCase):
    @patch("modules.localization_pipeline.adapt_chapter")
    @patch("modules.localization_pipeline.process_chapter")
    def test_runs_visual_stage_after_chapter_localization(self, process, adapt):
        process.return_value = {
            "status": "translated",
            "artifact_dir": "/tmp/chapter/localization",
            "cleaned_dir": "/tmp/chapter/localization/cleaned",
            "localized_dir": "/tmp/chapter/localization/localized",
        }
        adapt.return_value = {"status": "adapted", "review_required": []}
        result = localize_and_adapt_chapter(["panel.png"], "Example", 1, "ko")
        self.assertEqual(result["status"], "adapted")
        process.assert_called_once()
        adapt.assert_called_once()

    @patch("modules.localization_pipeline.adapt_chapter")
    @patch("modules.localization_pipeline.process_chapter")
    def test_translation_review_blocks_approval(self, process, adapt):
        process.return_value = {
            "status": "review_required",
            "artifact_dir": "/tmp/chapter/localization",
            "cleaned_dir": "/tmp/chapter/localization/cleaned",
            "localized_dir": "/tmp/chapter/localization/localized",
        }
        adapt.return_value = {"status": "adapted", "review_required": []}
        result = localize_and_adapt_chapter(["panel.png"], "Example", 1, "ko")
        self.assertEqual(result["status"], "review_required")


if __name__ == "__main__":
    unittest.main()
