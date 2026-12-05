# Chapter-level localization

The complete chapter is the translation unit.

1. OCR scans panels in reading order and records verbatim source text, type, region
   geometry, lettering style, and confidence. OCR does not translate.
2. One context pass builds a story summary, character voice references, terminology
   glossary, continuity notes, and uncertain items.
3. One translation pass receives the complete ordered transcript and shared context.
   Segment IDs must match exactly; omissions fail the run.
4. Source panels remain untouched. Manifests are stored in the localization folder;
   cleaned/ and localized/ are reserved for later image stages.

Artifacts: source_text.json, chapter_context.json, translations.json, cleaned/, localized/.

Configuration: GROQ_API_KEY is required. LOCALIZATION_VISION_MODEL and
LOCALIZATION_TEXT_MODEL can override model names.

This milestone creates and validates chapter-wide localization data. It does not
yet inpaint artwork or typeset English lettering. The legacy per-panel translator
is not silently replaced until visual adaptation is integrated and validated.
