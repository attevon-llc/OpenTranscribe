---
title: Document export (Word and PDF)
description: What Word and PDF transcript export gives you, its page layout and limits, and how to troubleshoot it
---

# Document export (Word and PDF)

**Word Document (.docx)** and **PDF Document (.pdf)** turn a transcript into a printable document
with numbered lines, so a place in a recording can be cited as "page 3, line 12". Markdown
(.md) is the sibling format for note-taking tools. The user-facing options are in
[Uploading Files: Export Options](../user-guide/uploading-files.md#export-options).

Choosing Word or PDF in the transcript's **Export** menu opens **Document Export Options**
(timestamps, speaker names, comments, line numbers, page size). The document is built on the server
by a background job and downloaded when ready. The other formats (`txt`, `json`, `csv`, `srt`, `vtt`
and `md`) are built immediately. How the job works is in
[Transcript document export internals](../developer-guide/transcript-documents.md).

## Redaction and access

- The redaction policy is applied **when the job runs**, for the person who asked, so an
  administrator's mandated censored export wins over any reveal a user asks for.
- If the user's policy masks text and the file's redaction scan is unfinished, the export is refused
  with a message to try again; it never falls back to the original text. If the policy cannot be
  read, the export is withheld.
- A non-owner administrator's reveal is not offered for documents.
- A file quarantined after the request was accepted is refused like a deleted one, and document
  export is refused during a support-access session like every other export.

The feature is controlled by the `exports.documents` capability (on by default, enforced on the
server). With it off, the Word and PDF entries are hidden and the route answers `404`.

## Page layout

A PDF page is a fixed grid of **25 numbered lines** (A4 and US Letter alike), so page and line
numbers mean the same thing on every reader's copy. A speaker's header line is never left alone at
the bottom of a page. Line numbers can **restart on each page**, **continue through the document**,
or be omitted. A Word document uses Word's own line numbering and pagination, so its numbers can
differ from the PDF. The footer prints **Page N of M**.

A transcript that lays out to more than **60,000 lines** is refused (`too_long`). The render has a
300 second soft time limit.


## Fonts

PDF output needs fonts covering the transcript's scripts. The backend images ship a pinned set of
Noto fonts for Latin, Greek, Cyrillic, Arabic, Hebrew, Indic, Southeast Asian and CJK scripts. A
missing font is a loud error, never a PDF with blank boxes. A Word document **names** these fonts
and never embeds them; on a machine without Noto fonts Word substitutes another face, so install Noto
Sans, Noto Naskh Arabic and Noto Sans CJK for an identical look. Chinese, Japanese, Korean and Thai
text wraps between any two characters. The font list, licences and render times are in the
[internals](../developer-guide/transcript-documents.md#fonts-and-licences).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "The fonts needed to build this document are not installed on this server" | The backend image predates this feature, or a custom image dropped `/usr/share/fonts/opentranscribe/`. Rebuild or pull a current image. |
| "Content redaction has not finished for this file" | The user's policy masks text and the scan is still running. It clears when detection completes. |
| "The document export is temporarily unavailable" | The redaction policy could not be read. Check the database and the backend log. |
| The Export button stays on "Preparing document..." | The download-queue worker is not running or is busy. Check the `celery-download-worker` logs (`./opentranscribe.sh logs celery-download-worker`). |
| Word shows different page or line numbers than the PDF | Expected. Word paginates itself; cite from the PDF. |
