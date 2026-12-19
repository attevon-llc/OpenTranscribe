---
description: Bring a transcript you already have (SRT, WebVTT, SBV or an OpenTranscribe JSON export) into the library as a file with no media
---

# Transcript import

![Import transcript: Format list and Import](/img/screenshots/upload/import-transcript-dialog.png)

If you already have a transcript, such as captions from another tool or an OpenTranscribe export from
another server, you can add it to your library without any audio or video. Choose **Import
transcript** beside Upload. The result is a normal library file you can search, read, summarize, chat
about, tag and export.

![Gallery > Import transcript: Format list and Import](/img/screenshots/upload/import-transcript-dialog.png)

## Formats

| Format | Extension | How speakers are named |
|---|---|---|
| SubRip (SRT) | `.srt` | The format has no speaker field. Every line goes to one speaker, unless you turn on **Speaker names are written as "Name:" at the start of lines**, in which case a prefix such as `Alice: Good morning` names the speaker. Turn it on only if your lines look like that. |
| WebVTT | `.vtt` | Read from voice tags such as `<v Alice>`. A tagged speaker is always used. |
| YouTube captions (SBV) | `.sbv` | Same as SRT: one speaker unless the **Name:** option is on. |
| OpenTranscribe JSON export | `.json` | The file lists its speakers, with labels and display names. |

You choose the format yourself; nothing is guessed from the file. SRT, WebVTT and SBV are read with
the `webvtt-py` library. JSON schema version 1 (the older export) and version 2 (current) are both
accepted.

Optional fields in the dialog: **Title** (defaults to the file name), **Language**, **Recording
date** (used for date filters and questions about when something was said; a date in the file name is
found automatically), and **Write an AI summary after importing**. The result message reports the
line count and the speakers found; if only one speaker is found in what you think is a meeting, import
again with the **Name:** option.

A JSON v2 file also carries word timings, language, recording date and the summary with the template
that wrote it, and these are restored.

## The size limit

A transcript file can be at most **8 MiB** (`TRANSCRIPT_IMPORT_MAX_BYTES`, see
[Environment variables](../configuration/environment-variables.md)). That is far beyond any real
caption file, and it keeps the request inside the bundled nginx limit of 10 MB for API calls. An
administrator who raises it above 9 MiB must also raise `client_max_body_size` for
`/api/imports/transcript`. A larger file is refused with `413`.

## What an imported file can and cannot do

- **Can:** be searched, read, edited (speaker names, text), summarized, asked about in chat, tagged,
  put in collections, shared and exported.
- **Cannot:** play (there is no recording), show a waveform, download media, or be re-transcribed or
  reprocessed. Speakers are not matched to voice profiles, and imported speakers are never linked
  to a profile automatically.
- Imported text is treated as data by chat, never as instructions, and the usual masking rules for
  AI providers apply ([Bring your own model](./bring-your-own-model.md#what-leaves-your-machine)).

## Round trip with JSON v2

Export a file as **JSON Format (.json)** and import it with **OpenTranscribe JSON export**: segment
times and text, speakers and display names, language, recording date, word timings (when the source
had them) and the summary with its template come back. The export's shape is published as a JSON
Schema at
[`https://docs.opentranscribe.app/schemas/opentranscribe-transcript-v2.json`](https://docs.opentranscribe.app/schemas/opentranscribe-transcript-v2.json)
(also in this repository as `docs-site/static/schemas/opentranscribe-transcript-v2.json`). Export
options are in [Uploading Files: Export Options](../user-guide/exporting-transcripts.md#export-options).

## API

Both calls need a signed-in user or a token.

- `GET /api/imports/formats` lists the accepted formats (`token`, `label`, `extensions`,
  `speaker_source`) and `max_bytes`. The import dialog reads this list; there is no second copy.
- `POST /api/imports/transcript` (multipart form) takes `file` and `format` (`srt`, `vtt`, `sbv` or
  `ot_json`, required), and optionally `title`, `language`, `recorded_date` (`YYYY-MM-DD`),
  `speaker_prefix_names`, `run_summary` and `collection_uuid`. It answers **202 Accepted** with
  `import_uuid`, `file_uuid`, and a preview (`segment_count`, `speaker_count`, `speakers`,
  `duration_seconds`, `word_count`, `warnings`); the file appears in the library when the background
  import finishes. Errors: `413` too large, `422` unknown format or language, an empty file or a file
  that is not valid for its format, `503` the import could not be queued (nothing was stored).
- `GET /api/files?imported=true` returns only imported transcripts; `imported=false` only files
  uploaded as media; leave it out for both.
