---
---

# Uploading Files

Learn how to upload and process media files in OpenTranscribe.

## Supported Formats

Every format below is accepted and transcribed, and the original file is always kept for
download. What differs is how the file plays in the browser:

| Group | Formats | In the player |
|---|---|---|
| Plays in your browser | MP3, WAV, FLAC, OGG, Opus, AAC, M4A, WebM, MP4, MOV, MKV | The original plays as uploaded. |
| Plays after automatic conversion | AIFF, WMA, ALAC (in M4A), AMR, AC-3, MP2 | Browsers can't decode these, so a playable AAC copy is made in the background while the file transcribes. |
| Transcribed, audio-only preview | AVI, WMV, MPEG, MPEG-TS, FLV, 3GP | Browsers can't show the picture. The player plays the audio track and says the video preview is unavailable. |

"Plays in your browser" was measured in Firefox and Chromium: a format counts only if both
played it with sound and, for video, with a picture. A video in MP4, MOV or MKV whose
*picture codec* no browser decodes (for example MPEG-4 Part 2, ProRes or Theora) also gets
the audio-only preview.

Files uploaded before playback conversion existed get their playable copy the next time
they are reprocessed.

## Upload & Processing Workflow

```mermaid
flowchart LR
    A[Select Files] --> B{Upload Method}
    B --> C[Drag & Drop]
    B --> D[File Browser]
    B --> E[URL Import]
    B --> R[Record Audio]
    C & D & E & R --> F[Choose Tags, Collections & Options]
    F --> G[Upload to Storage]
    G --> H[Preprocess]
    H --> I[Transcribe]
    I --> J[Detect Speakers & Voiceprints]
    J --> K[Ready to View]
```

## How Your Files Are Processed

Every recording goes through the same steps: **transcription** (the words), **speaker
detection** (who spoke when), **voiceprints** (used to recognise the same voice in other
recordings) and, if an AI provider is set up, **AI features** such as summaries, topics and
speaker name suggestions. You choose who does the first two in Settings; voiceprints are always
computed on this server.

### Choosing who transcribes and who detects speakers

Open **Settings** and look under **Transcription & Speakers**:

- **Transcription → Model** ("Transcribe with") chooses who transcribes: the built-in model on this
  server, or a cloud provider you have configured. The other tabs (**Language**,
  **Vocabulary**, **Accuracy & Cleanup**) tune how it transcribes.
- **Speaker Identification → Speaker Detection** chooses who detects speakers. The
  **Speaker detection** list offers:

  | Option | What it does |
  |---|---|
  | **Automatic (recommended)** | With the built-in model, speakers are detected on this server. With a cloud provider, that provider detects speakers, or this server does when the model returns text only. |
  | **Always on this server's GPU** | Speakers are detected on this server whichever model transcribes. |
  | **pyannote.ai cloud service** | Audio is sent to pyannote.ai to detect speakers. It needs your own pyannote.ai API key, and pyannote.ai bills that key. |
  | **Another provider's speaker detection** | A saved provider that returns speakers labels who spoke. It transcribes every recording in full and receives the audio; only its speaker labels are used. |
  | **Off (one speaker for the whole recording)** | No speaker detection. Speaker profiles and cross-file speaker matching do not run. |

Some combinations cannot work, for example a cloud model that returns no timestamps together with
any speaker detection, or pyannote.ai without a saved key. OpenTranscribe refuses such a choice
when you save it and explains why, and a file that would hit one is stopped before processing
starts, with the same explanation as its error message.

:::info[Cloud-only (lite) deployments]
A lite deployment has no local transcription and no local speaker detection. Choose a cloud
provider for transcription, and either a cloud model that returns speakers or pyannote.ai for
speaker detection. Voiceprints are still computed on the server. See
[Deployment Variants](../installation/deployment-variants.md).
:::

### The processing pipeline summary

**Settings > Transcription & Speakers > Processing pipeline** is a read-only summary of how your
next recording will be processed. It lists the four steps (transcription, speaker detection, speaker identification
with voiceprints, and AI features), says where each one runs (this server or a named cloud
provider), and lists any problem with your current choices together with a link to the setting
that fixes it. It changes nothing; it reflects your settings.

![Processing pipeline summary listing transcription, speaker detection, speaker identification and AI features, each with where it runs](/img/screenshots/settings/21-processing-pipeline.png)

### What happened to a particular file

Each file records how it was actually processed. Open the file and expand the **Processing**
section (next to **File Details**), or open **My Files Status** and click **Details** on a file.
One row per step:

![Processing section of a file page listing the engine that ran each step](/img/screenshots/transcript/11-processing-details.png)

| Row | Shows |
|---|---|
| **Transcription** | The provider and model, and whether it ran on **This server** or in the **Cloud** |
| **Speaker detection** | Who detected speakers and where (or **Off**) |
| **Voiceprints** | The voiceprint engine or model, always on **This server** |
| **Summary**, **Topics**, **Speaker name suggestions** | The AI provider and model used, and where it ran |

The transcription row also shows the timing the transcript has (**Word timing**, **Segment
timing** or **No timing**). A step that did not run says **Not run** or **Off**. Files processed
before OpenTranscribe started keeping this record show what the older records can say and
**Not recorded (processed before this was tracked)** for the rest, rather than a guess; where an
old record cannot tell whether speakers were detected on this server or by pyannote.ai, the row
says **Location not recorded**.

## Upload Methods

Click **Add Media** (top right of the gallery toolbar) to open the upload dialog. It is a short
stepper: **Media**, **Tags** and **Collections** (both optional), **Options** (transcription model and
the AI summary switch), **Speakers** (the voice-identification statement; skipped when speaker detection is
off or the Fast model is chosen) and **Review**. A large video adds an **Extract** step. Use **Review
with defaults** to skip ahead with your saved settings. The first step has three tabs, **Upload File**,
**Media URL** and **Record Audio**.

![Add Media dialog on the Review step listing source, tags, collections, speakers, model and AI summary choices](/img/screenshots/upload/04-add-media-review-step.png)

### Drag & Drop
1. Open **Add Media** and drag files onto the drop zone
2. Multiple files supported
3. Optionally add tags and collections (see below)
4. Click **Upload**; processing is queued automatically

![Drag and drop upload zone](/img/screenshots/upload/upload-file-drop.png)

### File Browser
1. Click **Add Media**, then click the drop zone to browse
2. Select file(s)
3. Optionally add tags and collections (see below)
4. Click **Upload**

### Files with more than one audio track

A video can carry several audio tracks, for example the original language and a dub. OpenTranscribe
reads the tracks when it processes a file and, if there is more than one, lists them on the file's
page under **Audio tracks**: the language the container tags the track with, its channels, codec and
title, with the transcribed one marked.

Until you choose otherwise, the **first** track is transcribed. To use another one, open the file's
page, click **Reprocess**, pick **Transcription & Diarization** (or **Re-diarize Only**), and choose
the track under **Audio track to transcribe** on the settings step. The transcript, the speaker
detection, the waveform and the audio you hear in the player all follow that track. Because a
browser cannot switch tracks inside a video itself, choosing a track other than the first gives the
file an audio-only preview of that track in place of the picture; choosing the first track again
brings the original back. A single-track file shows no picker and behaves as before.

If the language detected in the speech differs from the language the chosen track is tagged with,
a quiet notice on the file's page says so and offers **Choose another track or language** (**Choose a language** on a single-track file). The tag is only what
the person who made the file wrote down, so no action is needed when the transcript reads
correctly. A track with no language tag never triggers the notice. Files transcribed before this
version show their tracks the next time they are processed.

#### Forcing the transcription language

If auto-detection picks the wrong language, or the track's tag is wrong, you can name the language
yourself. Open the file's page, click **Reprocess**, pick **Transcription & Diarization**, and choose
the language under **Transcription language** on the settings step. The first option, **Default**,
keeps your saved language setting (Settings > Transcription), which may itself be auto-detect;
**Auto-detect** forces detection for this run even if you saved a language. The field is offered
for a single file only, and is highlighted when the language notice above is showing. The choice
applies to that run and is remembered with the file, so an automatic retry or a recovery of a stuck
file uses it too; a later reprocess that leaves **Default** selected clears it. It works with the
local engine and with every cloud ASR provider.

An unknown track index or language is refused and nothing changes.

### Large videos: audio extraction

When a video is larger than your threshold, the upload dialog adds an **Extract** step offering
**Extract Audio** (recommended) or **Upload Full Video**. Extraction runs in your browser before
anything is sent, so only the much smaller audio track is uploaded. Turn it on or off, set the
**File Size Threshold**, and choose whether to be asked each time under **Settings > Audio Extraction**.
The browser extracts the first audio track of the video. A video with several tracks where you
want another one should be uploaded in full (**Upload Full Video**) and then reprocessed with the
track you want.

### Media URL (1800+ Platforms)
1. In **Add Media**, open the **Media URL** tab and paste the video URL
2. Supported: YouTube, Dailymotion, Twitter/X, TikTok, Vimeo, and 1800+ more
3. Auto-downloads in web-compatible format and processes

![URL import with YouTube and platform support](/img/screenshots/upload/upload-url.png)

**Best supported platforms:**
- YouTube (including playlists)
- Dailymotion
- Twitter/X

**Limited support** (may require authentication):
- Vimeo, Instagram, Facebook, TikTok

:::tip[Platform Guidance]
If a video fails to download, OpenTranscribe provides helpful error messages with platform-specific suggestions. Common issues include:
- **Authentication required** - Video requires login (try YouTube or Dailymotion instead)
- **Age/geo-restricted** - Content blocked in your region
- **Premium content** - Requires subscription on source platform
:::

### URL Download Quality Settings

You can configure download quality preferences in **Settings → URL Import Quality**:

- **Video Quality**: Choose resolution (e.g., 1080p, 720p, 480p, or best available)
- **Audio Only**: Download only the audio track (faster, saves storage)
- **Audio Quality**: Select audio bitrate when downloading audio only

You can also override these defaults per-download with **Download Options** in the **Media URL** tab.

### Voice identification for this recording

On the Speakers step an unchecked box reads "I state that the speakers in this recording agreed to
voice identification". Checking it records your statement, the time and that you made it; OpenTranscribe
does not verify it, and leaving it unchecked records nothing. You can turn voice identification off for
a recording later from its speaker panel, which deletes the voiceprints already made from it. See
[Privacy controls](../features/privacy-controls.md#per-recording-voice-identification-a-fifth-narrower-control).

## Organizing During Upload

When uploading files, you can assign them to **tags** and **collections** directly in the upload dialog:

1. On the **Tags** step, select existing tags or type new tag names
2. On the **Collections** step, select one or more existing collections or click **Create collection**
3. Both steps are optional and can be skipped
4. Upload the file -- it will be organized automatically

This saves time compared to organizing files after upload. Tags and collections can also be managed later from the file detail page.

:::tip[Auto-Labeling]
If auto-labeling is enabled (Settings → AI & Chat → Auto-Labeling), OpenTranscribe can automatically suggest tags and collections based on AI topic analysis after transcription completes. See [AI Summarization](./ai-summarization.md#auto-labeling) for details.
:::

## Selective Reprocessing

Already-transcribed files can be reprocessed with a stage picker that lets you run only specific stages:

1. Open a file's detail page
2. Click **Reprocess** (or select multiple files in the gallery and use bulk reprocess)
3. Choose which stages to re-run:
   - **Transcription & Diarization** -- Full re-transcription with speaker detection, using your current transcription and speaker detection settings. Replaces all transcript data.
   - **Re-diarize Only (v4)** -- Re-run speaker detection on the existing transcript text without re-transcribing. It uses your current **Speaker detection** choice; when that choice is the transcription provider's own speakers (or Off), speakers are detected on this server instead, because a provider's speakers cannot be re-run without transcribing again. Needs word-level timestamps.
   - **Search Indexing** -- Rebuild the search index entry
   - **Analytics** -- Recalculate speaker analytics
   - **Speaker Identification (AI)** -- Re-run AI speaker name suggestions
   - **AI Summary** -- Regenerate AI summary
   - **Topic & Tag Extraction** -- Re-run AI topic analysis
4. Confirm and process

This is useful when you want to update just the summary with a new prompt without re-transcribing, or re-detect speakers.

If a re-run cannot work with your current settings (for example, re-detecting speakers on this
server in a cloud-only deployment), it is refused before anything is deleted, with an
explanation.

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

## File Management

### Editing File Metadata

After upload, you can update a file's metadata from the detail page:

1. Click on a file to open the detail view
2. Click the **title** at the top to edit it inline
3. Press **Enter** (or click the save icon) to save, or **Escape** to cancel

The **title** is the display name shown in the gallery and search results (it also updates the search index).

### File Status Tracking

Each file has a status indicating its current state:

| Status | Description |
|--------|-------------|
| `pending` | File uploaded, waiting to be queued |
| `queued` | In the processing queue |
| `downloading` | URL-sourced file is being downloaded |
| `processing` | Transcription or speaker detection in progress |
| `completed` | Processing finished successfully |
| `error` | Processing failed (check the error message for details) |
| `cancelling` | Cancellation requested, waiting for worker |
| `cancelled` | Processing was cancelled by the user |
| `orphaned` | Processing appears stuck with no active worker |

Each file card in the gallery shows its status inline. For a summary of everything that is
processing, open **Settings → System → File status** (counts, the files that need attention and
the last 24 hours of uploads); **Open full screen** there opens the full **My Files Status** page
(`/file-status`) with the task list, filters and per-file details. There is no File Status button in
the main navigation.

You can view detailed status information -- including active task ID, last error message, and retry count -- via the **status detail** panel on the file page. **My Files Status** → **Details** also shows how the file was processed; see [What happened to a particular file](#what-happened-to-a-particular-file).

A file whose processing could not work with your settings (for example a choice this deployment
cannot run) goes straight to `error` with a plain explanation of which setting to change. Fix
the setting under **Settings → Transcription** or **Settings → Speaker Identification**, then
retry.

### Bulk Operations

Click **Select Files** in the gallery toolbar, tick files (or **Select all**), then use the selection toolbar. It groups actions into a **Process** menu, an **Organize** menu and a **Delete** button:

| Menu | Action | Description |
|------|--------|-------------|
| **Process** | **Reprocess** | Re-run processing; opens the stage picker so you can choose which stages to re-run |
| **Process** | **AI chat with N** | Start a chat scoped to the selected completed recordings (see [Chatting with Your Transcripts](./chatting-with-transcripts.md)) |
| **Process** | **Summarize** | Generate AI summaries for the selected files |
| **Process** | **Redact** | Run content-redaction detection on the selected completed files |
| **Process** | **Retry Failed** | Retry files that failed processing |
| **Process** | **Speaker ID** | Run AI speaker identification on the selected completed files |
| **Process** | **Cancel Processing** | Cancel active transcription tasks |
| **Organize** | **Add to Collection** | Add the files to a collection |
| **Organize** | **Add or Edit Tags** | Apply a tag to all selected files (see [Tags](./tags.md)) |
| **Organize** | **Export SRT / Export WebVTT / Export Text** | Bulk export transcripts as a ZIP |
| (button) | **Delete N selected** | Move the files to the [Trash](./trash.md), where they can be restored until their time ends; only a file's owner or an organization admin can delete a file |

Administrators also see **Quarantine** in the Organize menu (see the [Admin Panel](./admin-panel.md)). All bulk operations report per-file success/failure results.

### Recovering Stuck or Failed Files

If a file is stuck in `processing` status or has failed:

1. **Check the status detail** -- Open the file, or open **Settings > System > File status** and click **Details**, and read the error message and recommendations
2. **Retry** -- Click **Retry** on a file listed under **Files That Need Attention** in **My Files Status**, or select failed files in the gallery and choose **Retry Failed** from the **Process** menu
3. **Cancel and retry** -- For stuck processing files, select them and choose **Cancel Processing** from the **Process** menu, then **Retry Failed**
4. **Recover** -- Click **Request Recovery for All** in **My Files Status** to attempt automatic recovery of stuck files
5. **Delete** -- Deleting a file that is still processing cancels its processing and moves it to the [Trash](./trash.md); restored, it comes back as cancelled and can be reprocessed

The system automatically detects stuck files (processing longer than the threshold, default 2 hours) and provides recovery recommendations.

:::info[Admin Tools]
Administrators have access to additional file management capabilities:
- **Stuck files report** -- View all files stuck in processing beyond a configurable threshold
- **Cleanup orphaned files** -- Bulk recover or mark files that lost their worker connection
- **Reset retry count** -- Allow re-processing beyond the normal retry limit
:::

---

## Speaker Analytics

When a file finishes processing, the **Analytics Overview** section of the file page shows per-speaker talk time, word count, interruptions, turns and questions. If you edit speaker names or segments, choose **Analytics** as a stage when you **Reprocess** the file to recalculate. See [Speaker Management](./speaker-management.md#speaker-analytics).

---

## Recording Audio

Record audio directly in your browser without any external software:

### Starting a Recording

1. Click **Add Media** and open the **Record Audio** tab
2. Grant microphone permission when prompted by your browser
3. **Select your microphone** from the **Microphone Device** dropdown (if you have multiple)
4. Click **Start Recording**

### During Recording

- **Audio level meter** shows real-time volume so you can verify your microphone is working
- **Duration counter** displays elapsed recording time
- **Pause/Resume** the recording at any time without losing progress
- Recording format: WebM with the Opus codec. Quality (**Standard**, **High** or **Maximum**), the maximum duration and auto-stop are set under **Settings > Microphone Recording**

### Finishing a Recording

1. Click **"Stop"** when you are finished
2. The recorded audio is automatically uploaded to OpenTranscribe
3. Standard transcription processing begins immediately

:::tip[Recording Quality]
For best results, use an external microphone rather than a built-in laptop mic. Ensure your environment is quiet and speak clearly. Monitor the audio level indicator to confirm your voice is being captured.
:::

:::note[Browser Support]
Recording requires a modern browser with MediaRecorder API support (Chrome, Firefox, Edge, Safari 14.1+). Your browser must have permission to access the microphone.
:::

## Next Steps

- [First Transcription](../getting-started/first-transcription.md)
- [Speaker Management](./speaker-management.md)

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
