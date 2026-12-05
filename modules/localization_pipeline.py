"""Public orchestration entry point for chapter localization and visual adaptation.

This API is deliberately opt-in. Existing video jobs are not switched over until
the output has been reviewed against real chapter artwork.
"""
from pathlib import Path

from modules.chapter_localizer import process_chapter
from modules.visual_adapter import adapt_chapter


def localize_and_adapt_chapter(
    panel_paths,
    manhwa_title,
    chapter_number,
    language,
    output_dir=None,
    vision_model=None,
    text_model=None,
    font_path=None,
    inpaint_radius=3,
    mask_padding_pct=0.8,
    min_font_size=9,
):
    """Run chapter-context OCR/translation, then generate cleaned and English panels.

    Returns a combined report. Any translation or visual QC flag keeps the
    chapter in review_required state; callers must not publish it automatically.
    """
    localization = process_chapter(
        panel_paths=panel_paths,
        manhwa_title=manhwa_title,
        chapter_number=chapter_number,
        language=language,
        output_dir=output_dir,
        vision_model=vision_model,
        text_model=text_model,
    )
    root = Path(localization["artifact_dir"])
    visual = adapt_chapter(
        source_manifest_path=root / "source_text.json",
        translation_manifest_path=root / "translations.json",
        cleaned_dir=localization["cleaned_dir"],
        localized_dir=localization["localized_dir"],
        font_path=font_path,
        inpaint_radius=inpaint_radius,
        mask_padding_pct=mask_padding_pct,
        min_font_size=min_font_size,
    )
    status = (
        "review_required"
        if localization["status"] == "review_required"
        or visual["status"] == "review_required"
        else "adapted"
    )
    return {
        "status": status,
        "localization": localization,
        "visual_adaptation": visual,
        "source_manifest": str(root / "source_text.json"),
        "context_manifest": str(root / "chapter_context.json"),
        "translation_manifest": str(root / "translations.json"),
        "cleaned_dir": localization["cleaned_dir"],
        "localized_dir": localization["localized_dir"],
    }
