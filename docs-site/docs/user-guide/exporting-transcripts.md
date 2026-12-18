---
title: "Exporting transcripts"
description: "Exporting transcripts"
---

Part of [user-guide/uploading-files](./uploading-files.md).

## Export Options

OpenTranscribe supports multiple export formats accessible from the **Export** dropdown on any completed transcript page: Plain Text (.txt), JSON Format (.json), CSV Format (.csv), SubRip Subtitles (.srt), WebVTT Subtitles (.vtt), Markdown (.md), Word Document (.docx) and PDF Document (.pdf). You can also bulk-export subtitles across multiple files.

Every format applies your content redaction settings and any administrator export floor, so a masked word is masked in the file too. See [Content Redaction](../features/content-redaction.md).

### TXT -- Plain Text

A configurable plain-text export. When you choose TXT, a dialog lets you toggle what to include:

- **Timestamps** -- Segment start/end times in `[MM:SS - MM:SS]` format
- **Speaker names** -- Speaker labels before each segment
- **Comments** -- User-added comments inline

Your preferences are remembered for future exports. Consecutive segments from the same speaker are automatically merged for readability. Overlapping speech is formatted as a special block:

```text
[02:15 - 02:20] OVERLAPPING SPEECH:
  Alice (02:15 - 02:18): That's a great idea but--
  Bob (02:16 - 02:20): I completely disagree!
```

### JSON -- Structured Data

Exports the full transcript as a JSON file containing:
- Every segment with `start_time`, `end_time`, `text`, and `speaker_id`
- Speaker metadata and display names
- Word-level timestamps (when available)

This is JSON schema version 2 (`"schema": "opentranscribe.transcript"`, `"schema_version": 2`): it adds the speaker table, word timings, the file's language and recording date and, when the file has one, the AI summary with its template. The old `filename`, `duration` and `segments[].speaker` fields are kept. The schema is published at `https://docs.opentranscribe.app/schemas/opentranscribe-transcript-v2.json`, and the file can be brought back with [Transcript import](../features/transcript-import.md). Over the API, `include_summary=false` leaves the summary out (Markdown and JSON only; the default is to include it, masked under the same redaction policy as the transcript, and the export is refused with `503` rather than written without masking if masking is unavailable).

Useful for programmatic analysis, importing into other tools, or building custom reports.

### CSV -- Spreadsheet Format

Exports segments as comma-separated values with columns for timestamp, speaker, and text. Open directly in Excel, Google Sheets, or any spreadsheet application for sorting, filtering, and analysis.

### SRT -- SubRip Subtitles

Industry-standard subtitle format compatible with virtually all video players (VLC, MPC, Plex, etc.). Features:
- Movie-style formatting with 42-character line wrapping
- Optimal display timing based on reading speed (200 WPM)
- Speaker labels included by default (toggle with the include speakers option)
- Overlapping speech merged into single cues with speaker attribution
- Long segments automatically split into readable subtitle blocks

### VTT -- WebVTT Subtitles

Web Video Text Tracks format for HTML5 video players and web applications. Same formatting as SRT but uses the WebVTT standard (dots instead of commas in timestamps, `WEBVTT` header).

### Markdown -- Notes and Knowledge Bases

Exports the transcript as a `.md` file for note-taking tools such as Obsidian or Logseq. The file starts with YAML front matter (title, language, participants, the export date and whether the text is redacted), followed by one block per speaker turn with the speaker name and a `[HH:MM:SS]` timestamp. Text that would otherwise be read as Markdown structure, such as a line starting with `#` or `---`, is escaped so it stays plain text. When the file has an AI summary, a `## Summary` section (and a `summary_template` front-matter entry) precedes the `## Transcript` section; the summary is masked like the transcript. Markdown downloads immediately, like TXT.

### Word and PDF -- Documents You Can Cite

**Word Document (.docx)** and **PDF Document (.pdf)** produce a printable transcript with numbered lines, for legal, research and compliance work where you need to point at "page 3, line 12".

Choosing either opens **Document Export Options**:

![Document Export Options dialog with timestamps, speaker names, line numbers and page size](/img/screenshots/transcript/12-document-export-dialog.png)

- **Include timestamps** and **Include speaker names**, the same switches as TXT. Speaker names are unavailable for a file with no speaker data.
- **Include user comments**, shown only when the file has comments. Comments are printed inline where they were made.
- **Line numbers**: **Restart on each page** (the default, so a citation reads page and line), **Continue through the document**, or **No line numbers**.
- **Page size**: **A4** or **US Letter**.

Your choices are remembered in this browser. The file is built on the server by a background job, so the Export button reads **Preparing document...** and the download starts when it is ready. A long transcript takes longer, and a four-hour recording can take around a minute for the scripts that need the most layout work.

Both documents carry a header with the file title and export date, a **Redacted** marker when any text is masked, and **Page N of M** in the footer.

**Which to choose:**

| | PDF | Word |
|---|---|---|
| Page and line numbers | Fixed: every page has exactly 25 numbered lines, on A4 and Letter alike, so a citation means the same thing for everyone | Native Word line numbering, laid out by Word, so numbers can differ from the PDF |
| Editing | Not editable | Editable |
| Fonts | The needed Noto fonts are embedded (only the characters used) | Named, not embedded: the viewer's machine needs Noto fonts or Word substitutes another |
| Speaker header | A speaker's header line never ends a page on its own | Follows Word's pagination |

Cite from the PDF when the citation must be stable; use Word when you need to edit the text.

**Languages.** Arabic and Hebrew are laid out right to left, and the direction is chosen per turn from its text, not from the interface language, so an Arabic turn in an English session reads correctly. Arabic, Indic scripts and Thai are shaped properly. Chinese, Japanese, Korean and Thai lines can break between any two characters because OpenTranscribe has no dictionary for them, so a line may end mid-word and the usual rule that a line must not start with a closing mark is not applied. The Chinese, Japanese or Korean typeface follows the file's language, and Traditional Chinese is used for Traditional markers such as `zh-TW`.

**When it cannot be built.** A toast explains the reason:

| Message | Meaning |
|---|---|
| Content redaction has not finished for this file | Your policy masks text and the scan is still running. Try again when detection completes. |
| This transcript is too long to export as a document | The transcript lays out to more than 60,000 lines. Export TXT or split the recording. |
| The document export is temporarily unavailable | The redaction policy could not be read, so the export was withheld rather than risk leaking text. Try again shortly. |
| The fonts needed to build this document are not installed on this server | A PDF needs the Noto fonts shipped in the backend image. Ask your administrator. |
| The document could not be built | Any other failure. Try again; the server log has the cause. |

Administrators: see [Document export](#document-export-word-and-pdf) for the capability switch, fonts and licences.

### Bulk Export

Export subtitles for multiple files at once:
1. Click **Select Files** in the gallery and tick the files
2. Open the **Organize** menu
3. Choose **Export SRT**, **Export WebVTT** or **Export Text**
4. Files are bundled into a single **ZIP download**

Up to 100 files can be exported in a single bulk operation. Files that are not yet completed are automatically skipped.

Bulk subtitle export is **asynchronous**: the ZIP is built on the download worker while live progress streams to the browser over SSE, then delivered via a short-lived presigned URL -- rather than a synchronous download that blocks until the archive is ready.

### Video Download with Embedded Subtitles

When downloading a video file, OpenTranscribe automatically embeds subtitles using FFmpeg:
- Subtitles are added as a soft subtitle track in the downloaded MP4
- Speaker labels are included by default
- Open the **Download** menu on the transcript actions bar: **Video with subtitles**, **Original video** (without embedded subtitles), or audio as **MP3**, **WAV** or **Original**

---

## Document export (Word and PDF)

**Word Document (.docx)** and **PDF Document (.pdf)** turn a transcript into a printable document
with numbered lines, so a place in a recording can be cited as "page 3, line 12". Markdown
(.md) is the sibling format for note-taking tools. The user-facing options are in
[Uploading Files: Export Options](#export-options).

Choosing Word or PDF in the transcript's **Export** menu opens **Document Export Options**
(timestamps, speaker names, comments, line numbers, page size). The document is built on the server
by a background job and downloaded when ready. The other formats (`txt`, `json`, `csv`, `srt`, `vtt`
and `md`) are built immediately. How the job works is in
[Transcript document export internals](../developer-guide/transcript-documents.md).
