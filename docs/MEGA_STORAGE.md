# MEGA storage for localization samples

MEGA is the persistent store; the Raspberry Pi performs the initial orchestration
and panel processing. Uploads use the existing rclone remote
mega:ManhwaAutomation. No MEGA credentials are stored in the repository.

## Remote layout

~~~text
mega:ManhwaAutomation/
  source/<Series>/chNNN/                 original panels, unchanged
  panels/<Series>/chNNN/
    cleaned/                             original lettering removed
    localized/                           English-lettered panels
    manifests/                            OCR, context, translation and QC JSON
~~~

## First sample test

1. Put a small sample (start with 3–5 panels) in a local folder, in reading order.
2. Configure GROQ_API_KEY in the Pi's private environment; never commit it.
3. Confirm rclone listremotes includes mega: and that rclone lsf mega:ManhwaAutomation works.
4. Install the lightweight image dependencies and Groq SDK in the project's active Python environment.
5. Run locally first:

~~~bash
python scripts/localize_sample_chapter.py /path/to/sample_panels \
  --title "Sample Series" --chapter 1 --language Korean
~~~

6. Inspect the original, cleaned/, and localized/ images plus
   visual_adaptation_report.json.
7. Only after the local results look acceptable, repeat with --upload:

~~~bash
python scripts/localize_sample_chapter.py /path/to/sample_panels \
  --title "Sample Series" --chapter 1 --language Korean --upload
~~~

## Upload safety

- Upload is opt-in; without --upload, no MEGA writes occur.
- Each file is uploaded with rclone copyto and verified with
  rclone check --one-way --download.
- Original, cleaned, localized and manifest files are kept locally.
- No remote delete, sync, purge, move, or local cleanup command is used.
- Upload fails closed if a required manifest is missing or any verification fails.
- mega_upload_manifest.json records remote paths and verification results.

## Scope and limitations

This is an early-stage visual quality test, not a production release. OCR and
translation calls require GROQ_API_KEY. Classical OpenCV inpainting can visibly
damage complex artwork, and the current lettering baseline is not yet art-directed
for every bubble or SFX. Review real sample outputs before YouTube composition,
narration, audio, or broader automation is developed.
