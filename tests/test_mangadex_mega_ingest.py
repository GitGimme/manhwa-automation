import unittest
from unittest.mock import patch

from modules.mangadex_mega_ingest import (
    MangaDexIngestError, _chapter_formats, _safe_extension,
    _stream_response_to_mega,
)


class FakeResponse:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size):
        yield from self.chunks

    def close(self):
        self.closed = True


class MangaDexMegaIngestTests(unittest.TestCase):
    def test_chapter_formats_are_unique(self):
        self.assertEqual(_chapter_formats("7"), ["7", "7.0", "07"])

    def test_only_supported_image_types_are_accepted(self):
        self.assertEqual(_safe_extension("page.PNG"), ".png")
        with self.assertRaises(MangaDexIngestError):
            _safe_extension("page.svg")

    @patch("modules.mangadex_mega_ingest._remote_md5")
    @patch("modules.mangadex_mega_ingest.shutil.which", return_value="/usr/bin/rclone")
    @patch("modules.mangadex_mega_ingest.subprocess.Popen")
    def test_streams_bytes_without_local_file_and_verifies_hash(
        self, popen, which, remote_md5
    ):
        import hashlib
        class Process:
            def __init__(self, *args, **kwargs):
                self.stdin = self
                self.stderr = FakePipe()
            def write(self, data):
                written.append(data)
            def close(self):
                pass
            def wait(self, timeout=None):
                return 0
        class FakePipe:
            def read(self):
                return b""
            def decode(self, *args, **kwargs):
                return ""
        written = []
        popen.side_effect = Process
        payload = b"x" * 1024
        remote_md5.return_value = hashlib.md5(payload).hexdigest()
        response = FakeResponse([payload[:400], payload[400:]])
        result = _stream_response_to_mega(response, "mega:archive/panel.png")
        self.assertEqual(b"".join(written), payload)
        self.assertTrue(response.closed)
        self.assertTrue(result["verified"])
        self.assertFalse(result["already_archived"])

    @patch("modules.mangadex_mega_ingest.shutil.which", return_value="/usr/bin/rclone")
    def test_rejects_small_downloads(self, which):
        response = FakeResponse([b"tiny"])
        with self.assertRaises(MangaDexIngestError):
            _stream_response_to_mega(response, "mega:archive/panel.png",
                                     already_exists=True)
        self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
