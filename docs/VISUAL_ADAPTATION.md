# Visual adaptation stage

The visual adapter consumes the OCR geometry and chapter translation manifest.

## Processing

- Builds a mask from each detected text bounding box, with configurable padding.
- Uses OpenCV Telea inpainting to create a separate cleaned panel.
- Uses Pillow to typeset the English adaptation into the corresponding region.
- Writes cleaned and English-localized copies; original source panels are read-only.
- Flags invalid regions, missing translations, and text that cannot fit at the minimum
  readable font size. A chapter with any such flags remains review-required.

## API

Use `adapt_chapter(source_text.json, translations.json, cleaned_dir, localized_dir)`
after chapter OCR/contextual translation completes.

Optional settings: `font_path`, `inpaint_radius`, `mask_padding_pct`,
and `min_font_size`. `LOCALIZATION_FONT_PATH` can set a default font.

## Limitations

This is a deterministic baseline, not semantic image restoration. Rectangular masks
and classical inpainting can damage complex line art, gradients, faces, overlapping
artwork, and stylized sound effects. Inspect the cleaned image before accepting the
English-lettered version. Difficult regions need a stronger inpainting backend or
manual correction. Text-fit failures are not silently approved.


## Separate mask and lettering geometry

The OCR manifest carries `bbox_pct` for the original text mask and
`layout_bbox_pct` for the usable interior of its speech bubble or caption.
Only the tight source-text mask is inpainted; the English text is fitted into the
larger layout region. If OCR cannot identify a usable layout region, it falls back
to the source-text box and the result may be flagged for review.
