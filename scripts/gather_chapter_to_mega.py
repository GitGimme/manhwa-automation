"""Gather one MangaDex chapter and archive its original pages directly to MEGA."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.mangadex_mega_ingest import archive_mangadex_chapter


def main():
    parser = argparse.ArgumentParser(
        description="Stream MangaDex chapter originals directly into MEGA."
    )
    parser.add_argument("--title", required=True, help="Manga/manhwa title")
    parser.add_argument("--chapter", required=True, help="Exact chapter number")
    parser.add_argument("--manga-id", help="Optional exact MangaDex UUID")
    parser.add_argument("--language", help="Optional MangaDex language code, e.g. en, ko")
    parser.add_argument("--mega-remote", default="mega:ManhwaAutomation")
    args = parser.parse_args()

    result = archive_mangadex_chapter(
        args.title, args.chapter, manga_id=args.manga_id,
        language=args.language, remote_root=args.mega_remote,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
