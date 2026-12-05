# Direct MangaDex-to-MEGA chapter gathering

The first stage streams MangaDex chapter images directly into MEGA. The Raspberry
Pi runs the Python controller and rclone, but image bytes are never written as
chapter files to the Pi's filesystem.

## Data flow

1. Resolve a MangaDex series (prefer the known MangaDex UUID).
2. Find an exact chapter-number match. There is no chapter-index fallback.
3. Select the version with the most pages, optionally constrained by language.
4. Read the MangaDex At-Home page list in its supplied order.
5. Stream each image response into `rclone rcat`.
6. Compare the source stream's MD5 with the remote MEGA object's MD5.
7. Upload `chapter_manifest.json` only after every page is verified.

## Remote layout

```text
mega:ManhwaAutomation/source/<Series>/chNNN/<MangaDex-Chapter-UUID>/
  pages/panel_0001.jpg
  pages/panel_0002.jpg
  ...
  chapter_manifest.json
```

The chapter UUID keeps different MangaDex translation groups/versions separate.
Existing page files are never overwritten: if a page already exists, the incoming
source is streamed only for hashing and must match the remote MD5 or the operation
stops. A partial failure leaves already-verified pages in MEGA; rerunning resumes
by verifying those files and uploading missing ones.

## Run

Check that the Pi's existing rclone remote is connected:

```bash
rclone listremotes
rclone lsf mega:ManhwaAutomation
```

Then run:

```bash
python3 scripts/gather_chapter_to_mega.py \
  --title "Solo Leveling" --chapter 1 \
  --manga-id 32d76d19-8a05-4db0-9fc2-e0b0648fe9d0
```

Add `--language en` or `--language ko` to select a specific translation
language. If omitted, the version with the most pages is selected across languages.
The command prints the MEGA location and verified page count. It does not invoke
translation, OCR, image splitting, narration, or video rendering.

## Resource and safety behavior

- No local panel image files or chapter-sized temporary directories are created.
- One image is streamed at a time with a bounded 256 KiB HTTP chunk buffer.
- rclone credentials remain in the user's existing private rclone configuration.
- Uploads use `rcat`; verification uses MEGA's MD5 checksum.
- No remote delete, sync, purge, move, or local cleanup operation is used.
- If the remote cannot provide an MD5 checksum, the ingest fails closed.
- This workflow has automated mocked tests; a live MEGA transfer still needs to
  be tested on the Pi with its configured remote.
