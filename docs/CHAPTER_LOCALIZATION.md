# Chapter localization pipeline

Use `modules.localization_pipeline.localize_and_adapt_chapter(...)` as the opt-in
entry point once panel files are available in reading order.

The function:
1. Runs chapter OCR, context construction, and chapter-wide translation.
2. Persists original OCR text, chapter context, and translation manifests.
3. Inpaints each detected text region into a separate cleaned image.
4. Typesets the English adaptation into a separate localized image.
5. Combines translation and visual QC states. Any review flag blocks approval.

The current visual backend uses rectangular text masks, OpenCV Telea inpainting,
and Pillow lettering. It is a baseline that requires visual review, especially for
artwork behind text, irregular sound effects, gradients, and complex backgrounds.
Do not connect it to automatic publishing until representative chapter samples
pass human quality review.

Existing per-panel video jobs remain unchanged in this milestone.
