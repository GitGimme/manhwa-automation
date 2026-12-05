# MEGA storage for chapter gathering and localization

MEGA is the persistent archive. Chapter gathering now streams MangaDex image
responses directly into MEGA with `rclone rcat`; the Raspberry Pi coordinates
requests and verification but does not store chapter image files. See
[Direct MangaDex-to-MEGA chapter gathering](MANGADEX_MEGA_INGEST.md).

## Remote layout

~~~text
mega:ManhwaAutomation/
  source/<Series>/chNNN/<MangaDex-Chapter-UUID>/
    pages/                              untouched original pages
    chapter_manifest.json               source IDs, order, language and checksums
  panels/<Series>/chNNN/
    cleaned/                             original lettering removed
    localized/                           English-lettered panels
    manifests/                           OCR, context, translation and QC JSON
~~~

Different MangaDex chapter UUIDs are kept in separate archive folders so
translation groups and language versions cannot silently overwrite one another.

## First-stage gathering

1. Confirm the Pi's existing `rclone` remote is connected:
   `rclone listremotes` and `rclone lsf mega:ManhwaAutomation`.
2. Run `scripts/gather_chapter_to_mega.py` with a title, exact chapter number,
   and preferably the known MangaDex UUID.
3. Optionally specify `--language en` or another MangaDex language code.
4. Confirm the command reports every page verified and prints the remote manifest
   path. A failed transfer does not write a completed chapter manifest.

Example:

~~~bash
python3 scripts/gather_chapter_to_mega.py \
  --title "Solo Leveling" --chapter 1 \
  --manga-id 32d76d19-8a05-4db0-9fc2-e0b0648fe9d0
~~~

No panel images are saved to the Pi during this step.

## Localization sample workflow

The existing local sample CLI remains available for visual-quality testing when
you already have a small panel sample locally. It is not the chapter-gathering
path and should not be used to download whole chapters onto the Pi.

1. Put 3–5 sample panels in a local folder, in reading order.
2. Configure `GROQ_API_KEY` in the private environment; never commit it.
3. Run the local-only sample:

~~~bash
python scripts/localize_sample_chapter.py /path/to/sample_panels \
  --title "Sample Series" --chapter 1 --language Korean
~~~

4. Inspect original, cleaned, and localized images plus the QC report.
5. Add `--upload` only after the visual result is acceptable.

## Upload safety

- Direct gathering uses bounded streaming buffers and creates no local chapter
  image files.
- Each original page is checked against the MEGA object's MD5.
- Existing original objects are not overwritten; they must match the incoming
  source checksum or gathering stops.
- The chapter manifest is uploaded only after every page has verified.
- The separate localization-output uploader remains opt-in and verifies each
  output. It never deletes local or remote files.
- No sync, purge, move, or cleanup operation is used.
- rclone credentials remain in the user's private rclone configuration.

## Scope and limitations

Automated tests mock HTTP and rclone; a live MEGA transfer must still be tested
on the Pi. Localization still requires Groq API access. Classical OpenCV inpainting
can visibly damage complex artwork, so inspect cleaned and localized panels before
accepting them. The production video pipeline is not switched over yet; the next
integration step is to retrieve only the panels needed for processing from MEGA.
