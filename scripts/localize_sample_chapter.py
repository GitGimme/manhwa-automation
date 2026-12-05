"""Run the first-stage localization test on a local panel folder."""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.localization_pipeline import localize_and_adapt_chapter
from modules.mega_storage import upload_localization_outputs

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def natural_key(path):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", path.name)]


def main():
    parser = argparse.ArgumentParser(description="Localize a small sample manhwa chapter.")
    parser.add_argument("panel_directory", help="Folder containing original panels in reading order.")
    parser.add_argument("--title", required=True)
    parser.add_argument("--chapter", required=True, type=int)
    parser.add_argument("--language", required=True)
    parser.add_argument("--output-dir")
    parser.add_argument("--vision-model")
    parser.add_argument("--text-model")
    parser.add_argument("--upload", action="store_true",
                        help="Upload to MEGA and verify files; local files are retained.")
    parser.add_argument("--mega-remote", default="mega:ManhwaAutomation")
    args = parser.parse_args()

    panel_dir = Path(args.panel_directory).expanduser().resolve()
    if not panel_dir.is_dir():
        parser.error("Panel directory does not exist: " + str(panel_dir))
    panels = sorted((p for p in panel_dir.iterdir()
                     if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES),
                    key=natural_key)
    if not panels:
        parser.error("No supported panel images found in " + str(panel_dir))

    if args.output_dir:
        output_dir = Path(args.output_dir).expanduser().resolve()
    else:
        series_slug = re.sub(r"[^A-Za-z0-9_]", "_", args.title)
        output_dir = Path.home() / "manhwa-samples" / series_slug / ("ch%03d" % args.chapter)
    print("Panels found:", len(panels))
    print("Running chapter-wide OCR, context, translation and visual adaptation...")
    result = localize_and_adapt_chapter(
        panel_paths=[str(path) for path in panels],
        manhwa_title=args.title, chapter_number=args.chapter,
        language=args.language, output_dir=str(output_dir),
        vision_model=args.vision_model, text_model=args.text_model)
    print("Status:", result["status"])
    print("Originals:", panel_dir)
    print("Cleaned:", result["cleaned_dir"])
    print("English:", result["localized_dir"])
    print("QC report:", Path(result["localized_dir"]) / "visual_adaptation_report.json")

    if args.upload:
        print("Uploading to", args.mega_remote, "(local files retained)...")
        report = upload_localization_outputs(
            source_paths=panels, artifact_dir=Path(result["source_manifest"]).parent,
            cleaned_dir=result["cleaned_dir"], localized_dir=result["localized_dir"],
            manhwa_title=args.title, chapter_number=args.chapter,
            remote_root=args.mega_remote)
        print("MEGA upload verified:", report["verified_file_count"], "files")
    else:
        print("MEGA upload skipped. Inspect local images first; add --upload when ready.")
    return 0 if result["status"] == "adapted" else 2


if __name__ == "__main__":
    raise SystemExit(main())
