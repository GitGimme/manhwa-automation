import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.mega_storage import MegaStorageError, safe_remote_component, upload_localization_outputs


class MegaStorageTests(unittest.TestCase):
    def _fixture(self, root):
        source = root / "input"
        source.mkdir()
        (source / "panel_001.png").write_bytes(b"original")
        artifact = root / "localization"
        artifact.mkdir()
        for name in ("source_text.json", "chapter_context.json", "translations.json",
                     "visual_adaptation_report.json"):
            (artifact / name).write_text("{}", encoding="utf-8")
        cleaned, localized = root / "cleaned", root / "localized"
        cleaned.mkdir()
        localized.mkdir()
        (cleaned / "panel_001_cleaned.png").write_bytes(b"cleaned")
        (localized / "panel_001_en.png").write_bytes(b"localized")
        return source, artifact, cleaned, localized

    def test_remote_component_is_safe(self):
        self.assertEqual(safe_remote_component("../A title"), ".._A_title")
        with self.assertRaises(MegaStorageError):
            safe_remote_component("...")

    @patch("modules.mega_storage._upload_and_verify")
    def test_uploads_all_output_types_and_retains_local_files(self, upload):
        upload.side_effect = lambda local, remote: {
            "local_path": str(local), "remote_path": remote,
            "size_bytes": Path(local).stat().st_size, "verified": True}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, artifact, cleaned, localized = self._fixture(root)
            result = upload_localization_outputs(
                [source / "panel_001.png"], artifact, cleaned, localized,
                "Example Series", 7)
            remotes = [call.args[1] for call in upload.call_args_list]
            self.assertTrue(any("/source/Example_Series/ch007/" in p for p in remotes))
            self.assertTrue(any("/cleaned/" in p for p in remotes))
            self.assertTrue(any("/localized/" in p for p in remotes))
            self.assertTrue(any("/manifests/" in p for p in remotes))
            self.assertEqual(result["verified_file_count"], result["file_count"])
            self.assertTrue((source / "panel_001.png").is_file())
            saved = json.loads((artifact / "mega_upload_manifest.json").read_text())
            self.assertTrue(saved["local_files_retained"])

    @patch("modules.mega_storage._upload_and_verify")
    def test_refuses_incomplete_visual_report(self, upload):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, artifact, cleaned, localized = self._fixture(root)
            (artifact / "visual_adaptation_report.json").unlink()
            with self.assertRaises(MegaStorageError):
                upload_localization_outputs([source / "panel_001.png"], artifact,
                    cleaned, localized, "Example", 1)
            upload.assert_not_called()

    def test_rejects_duplicate_original_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, artifact, cleaned, localized = self._fixture(root)
            duplicate = root / "other"
            duplicate.mkdir()
            (duplicate / "PANEL_001.PNG").write_bytes(b"duplicate")
            with patch("modules.mega_storage._upload_and_verify") as upload:
                with self.assertRaises(MegaStorageError):
                    upload_localization_outputs(
                        [source / "panel_001.png", duplicate / "PANEL_001.PNG"],
                        artifact, cleaned, localized, "Example", 1)
                upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
