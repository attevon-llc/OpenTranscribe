---
title: Your First Transcription
---

This guide walks you through creating your first transcription in OpenTranscribe, from upload to analysis.

## Step 1: Prepare Your Media File

Common audio (MP3, WAV, FLAC, M4A, OGG) and video (MP4, MOV, MKV, WebM, AVI) files work. The full
format list and the 15 GB size limit are in [Uploading Files](../user-guide/uploading-files.md#supported-formats).

:::tip[Best Results]
Use clear audio with minimal background noise, a decent microphone, and a volume that is neither too
quiet nor clipping.
:::

## Step 2: Upload Your File

### Via Web Interface

1. Click **Add Media** in the gallery, then stay on the **Upload File** tab
2. **Drag and drop** your file onto the upload zone, or **click to browse**
3. **Select your file** from your computer
4. Watch the upload progress in the **floating upload manager**

![Gallery > Add Media dialog, Upload File tab: Drop zone, no file chosen](/img/screenshots/upload/upload-add-media-file.png)
![Drag and drop upload interface](/img/screenshots/upload/upload-add-media-file.png)

### Via URL (YouTube)

OpenTranscribe can download and process YouTube videos:

1. Click **Add Media** in the gallery and open the **Media URL** tab
2. **Paste the YouTube URL** (supports playlists too!)
3. Click "**Process Video**"
4. The video will be downloaded and queued for transcription

![Add Media dialog, Media URL tab: A public-domain video URL filled in](/img/screenshots/upload/upload-add-media-url.png)
![URL import - paste YouTube or video URL](/img/screenshots/upload/upload-add-media-url.png)

### Via Recording

Open the **Record Audio** tab, choose your microphone, click **Start Recording**, watch the level
meter, then click **Stop**; the recording is uploaded and processed automatically.

![Add Media dialog, Record Audio tab: Microphone list and Start Recording](/img/screenshots/upload/upload-add-media-record.png)
![Add Media dialog with the Record Audio tab](/img/screenshots/upload/upload-add-media-file.png)

The dialog is a short stepper. After the file, you can add tags and collections, choose options, then check everything on the **Review** step before you click **Upload**.

![Add Media dialog, Review step: File chosen, upload consent notice, Upload button](/img/screenshots/upload/upload-add-media-review.png)
![Add Media dialog on the Review step with a file chosen](/img/screenshots/upload/upload-add-media-review.png)

## Step 3: Monitor Processing

### Processing Stages

1. **Queued** - File is waiting in the processing queue
2. **Preparing audio** - Extracting the audio track (from video if needed) and converting it for transcription
3. **Transcribing** - Turning speech into text, either with the built-in model on this server or with the cloud provider chosen in **Settings → Transcription**
4. **Detecting speakers** - Working out who spoke when, as chosen in **Settings → Speaker Identification → Speaker Detection** (this server, your transcription provider, the pyannote.ai cloud service, or off). Depending on that choice this happens together with transcription or just after the transcript is saved
5. **Voiceprints and matching** - Computing a voiceprint for each speaker on this server and matching it against speakers in your other recordings
6. **Indexing** - Adding the transcript to the search index
7. **Complete** - Ready to view!

To see, before you upload, where each step will run for you (this server or a named cloud provider) and whether anything blocks it, open **Settings → Transcription & Speakers → Processing pipeline**.

![/settings > Transcription & Speakers > Processing pipeline: Rows showing where each step runs](/img/screenshots/settings/settings-processing-pipeline.png)

If an AI provider is configured, summaries, topics and speaker name suggestions follow once the
transcript is ready. To see which provider and model handled each step of a finished file, open
the file and expand its **Processing** section. See
[How Your Files Are Processed](../user-guide/uploading-files.md#how-your-files-are-processed).

### Where to Watch Progress

The floating **Upload Manager** (bottom right), the **Notifications Panel** (bell icon in the navbar),
the processing badge on each file card, and the Flower dashboard (`http://localhost:5175/flower` by
default; `FLOWER_PORT` in `.env`).

![Gallery with the notifications panel open: A new file finishing processing, with its card and the upload manager](/img/screenshots/gallery/gallery-processing-notifications.png)
![Notifications panel showing transcription progress](/img/screenshots/info/notifications-panel.png)

:::info[Processing speed]
With a GPU and Whisper `large-v3-turbo` the full pipeline ran at roughly 80 to 130 times realtime on a 12 GB RTX 3080 Ti in a preliminary measurement (a 1-hour file in under a minute); on a CPU it is far slower (not measured yet). Your times depend on the hardware, model and file; see [Hardware Requirements](../installation/hardware-requirements.md).
:::

## Step 4: View Your Transcript

Once processing completes, click on the file to view the transcript.

### Transcript Features

![/files/file: Player, waveform and transcript with named speakers](/img/screenshots/transcript/transcript-file-page.png)
![File detail page with video player and synchronized transcript](/img/screenshots/transcript/transcript-file-page.png)

Click any word to jump to that moment; the waveform, speed control and shortcuts are described in
[Playing media](../user-guide/playing-media.md).

## Step 5: Edit Speaker Names

OpenTranscribe automatically detects speakers but labels them generically. You can edit names:

### Edit Speaker Names

1. **Click the "Edit Speakers" button** below the transcript
2. **Click on a speaker label** (e.g., "SPEAKER_00")
3. **Type the actual name** (e.g., "John Smith")
4. **Press Enter** or click outside to save
5. The name **updates throughout the transcript** instantly

![/files/file > Edit Speakers: One name being typed](/img/screenshots/speakers/speakers-editor-panel.png)
![Edit Speaker Names panel with the name Narrator being typed for one speaker](/img/screenshots/speakers/speakers-editor-panel.png)

![/files/file > Edit Speakers: One name being typed](/img/screenshots/speakers/speakers-editor-panel.png)
![Transcript > speaker menu: Matching speaker profiles listed as a name is typed](/img/screenshots/speakers/speakers-voice-match-suggestions.png)
![Speaker editor with identified speakers and voice match suggestions](/img/screenshots/speakers/speakers-editor-panel.png)

Naming a speaker also creates a global profile with a voiceprint, so that person can be suggested in
future recordings. See [Speaker Management](../user-guide/speaker-management.md).

## Step 6: Generate a Summary (Optional)

If you've configured an LLM provider, you can generate AI summaries:

Summaries need an LLM provider: configure one once under **Settings > LLM Provider Configuration**
([LLM Integration](../features/llm-integration.md)).

### Generate Summary

1. **Open a transcription**
2. Click the **"Summarize" button** at the top
3. Choose a **summary prompt**: the default is the **Universal Content Analyzer** (BLUF format). You can create your own; see [AI Summarization](../user-guide/ai-summarization.md).
4. Watch the **progress** (takes 10-60 seconds depending on length)
5. **View the summary** in the Summary tab

The default BLUF summary has an overview, key points, action items, decisions, follow-ups and speaker
analysis; see [AI Summarization](../user-guide/ai-summarization.md).

{/*shot: transcript-ai-summary*/}
![AI-generated BLUF summary with executive overview and action items](/img/screenshots/ai-features/ai-summary.png)

## Step 7: Explore further

- [Search & Filters](../user-guide/search-and-filters.md): keyword and semantic search
- [Export formats](../user-guide/exporting-transcripts.md#export-options): TXT, JSON, CSV, SRT, VTT, Markdown, Word and PDF from the **Export** menu on the transcript page
- [Collections](../user-guide/collections.md): group related files
- Comments: type in the Comments box under the transcript and press Enter (untick **Timestamp** for a comment on the whole file)

![/files/file > Export: Format list open](/img/screenshots/transcript/transcript-export-menu.png)
![Export format options dropdown](/img/screenshots/transcript/transcript-export-menu.png)

## Troubleshooting

Upload fails, a stuck file, poor quality or missing speakers: see
[Troubleshooting](../installation/troubleshooting.md). For missing speakers, first check **Settings >
Speaker Identification > Speaker Detection** is not **Off** and the file's **Processing** section.

## Next Steps

[Speaker Management](../user-guide/speaker-management.md), [AI Summarization](../user-guide/ai-summarization.md),
[Search & Filters](../user-guide/search-and-filters.md) and [Collections](../user-guide/collections.md).

## Need Help?

- **[FAQ](../faq.md)** - Common questions and answers
- **[GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues)** - Report bugs or request features
- **[GitHub Discussions](https://github.com/attevon-llc/OpenTranscribe/discussions)** - Ask questions and share tips
