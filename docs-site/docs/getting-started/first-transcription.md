---
title: Your First Transcription
---

# Your First Transcription

This guide walks you through creating your first transcription in OpenTranscribe, from upload to analysis.

## Step 1: Prepare Your Media File

OpenTranscribe supports a wide range of formats:

### Audio Formats
- **MP3** - Most common audio format
- **WAV** - Uncompressed audio (best quality)
- **FLAC** - Lossless compression
- **M4A** - Apple audio format
- **OGG** - Open-source audio format

### Video Formats
- **MP4** - Most common video format
- **MOV** - Apple video format
- **AVI** - Windows video format
- **MKV** - Matroska video container
- **WEBM** - Web-optimized video

### File Size Limits
- Maximum file size: **15 GB** (`MAX_UPLOAD_BYTES`)
- Recommended: Under 2GB for faster processing
- Long videos (3+ hours) supported

:::tip[Best Results]
For best transcription quality:
- Use **clear audio** with minimal background noise
- **Single speaker per channel** if possible
- **Good microphone** quality (not phone speaker recordings)
- **Volume normalized** - not too quiet or clipping
:::

## Step 2: Upload Your File

### Via Web Interface

1. **Click "Add Media"** in the gallery, then stay on the **Upload File** tab
2. **Drag and drop** your file onto the upload zone, or **click to browse**
3. **Select your file** from your computer
4. Watch the upload progress in the **floating upload manager**

![Drag and drop upload interface](/img/screenshots/upload/upload-file-drop.png)

### Via URL (YouTube)

OpenTranscribe can download and process YouTube videos:

1. **Click "Add Media"** in the gallery and open the **Media URL** tab
2. **Paste the YouTube URL** (supports playlists too!)
3. Click "**Process Video**"
4. The video will be downloaded and queued for transcription

![URL import - paste YouTube or video URL](/img/screenshots/upload/upload-url.png)

### Via Recording

Record audio directly in your browser:

1. **Click "Add Media"** in the gallery and open the **Record Audio** tab
2. **Select your microphone** device
3. **Click "Start Recording"**
4. **Monitor audio levels** to ensure good volume
5. **Pause/Resume** as needed
6. **Click "Stop"** when finished
7. The recording is **automatically uploaded** and processed

![Add Media dialog with the Record Audio tab](/img/screenshots/upload/03-add-media-modal-tabs-overview.png)

The dialog is a short stepper. After the file, you can add tags and collections, choose options and the expected speaker range, then check everything on the **Review** step before you click **Upload**.

![Add Media dialog on the Review step with a file chosen](/img/screenshots/upload/04-add-media-review-step.png)

## Step 3: Monitor Processing

### Processing Stages

```mermaid
flowchart LR
    A[Queued] --> B[Preparing Audio]
    B --> C[Transcribing]
    C --> D[Detecting Speakers]
    D --> E[Voiceprints & Indexing]
    E --> F[Complete]

    style A fill:#6b7280
    style B fill:#3b82f6
    style C fill:#8b5cf6
    style D fill:#ec4899
    style E fill:#f59e0b
    style F fill:#10b981
```

1. **Queued** - File is waiting in the processing queue
2. **Preparing audio** - Extracting the audio track (from video if needed) and converting it for transcription
3. **Transcribing** - Turning speech into text, either with the built-in model on this server or with the cloud provider chosen in **Settings → Transcription**
4. **Detecting speakers** - Working out who spoke when, as chosen in **Settings → Speaker Identification → Speaker Detection** (this server, your transcription provider, the pyannote.ai cloud service, or off). Depending on that choice this happens together with transcription or just after the transcript is saved
5. **Voiceprints and matching** - Computing a voiceprint for each speaker on this server and matching it against speakers in your other recordings
6. **Indexing** - Adding the transcript to the search index
7. **Complete** - Ready to view!

To see, before you upload, where each step will run for you (this server or a named cloud provider) and whether anything blocks it, open **Settings → Transcription & Speakers → Processing pipeline**.

If an AI provider is configured, summaries, topics and speaker name suggestions follow once the
transcript is ready. To see which provider and model handled each step of a finished file, open
the file and expand its **Processing** section. See
[How Your Files Are Processed](../user-guide/uploading-files.md#how-your-files-are-processed).

### Where to Watch Progress

**Real-Time Updates:**
- **Upload Manager** (bottom-right floating panel)
- **Notifications Panel** (bell icon in navbar)
- **File Library** (processing badge on file cards)
- **Flower Dashboard** (http://localhost:5175/flower)

![Notifications panel showing transcription progress](/img/screenshots/workflow/notifications-multiple.png)

:::info[Processing speed]
With a GPU and the default `large-v3-turbo` model the full pipeline runs at about 40x realtime on a high-end card (a 1-hour file in roughly 1.5 minutes); on a CPU it is near or below realtime. Your times depend on the hardware, model and file; see [Hardware Requirements](../installation/hardware-requirements.md).
:::

## Step 4: View Your Transcript

Once processing completes, click on the file to view the transcript.

### Transcript Features

![File detail page with video player and synchronized transcript](/img/screenshots/transcript/file-detail-video.png)

**Interactive Transcript:**
- **Click any word** to jump to that moment in the audio
- **Speaker labels** automatically assigned (SPEAKER_00, SPEAKER_01, etc.)
- **Timestamps** show when each speaker talks
- **Word-level highlighting** follows audio playback

**Waveform Player:**
- **Click anywhere** on the waveform to seek to that time
- **Visual representation** of audio amplitude
- **Zoom controls** for detailed view
- **Speaker segments** color-coded

**Playback Controls:**
- **Play/Pause** audio playback
- **Speed control** (0.5x to 2x speed)
- **Volume control**
- **Keyboard shortcuts** (Space to play/pause, arrow keys to seek)

## Step 5: Edit Speaker Names

OpenTranscribe automatically detects speakers but labels them generically. You can edit names:

### Edit Speaker Names

1. **Click the "Edit Speakers" button** below the transcript
2. **Click on a speaker label** (e.g., "SPEAKER_00")
3. **Type the actual name** (e.g., "John Smith")
4. **Press Enter** or click outside to save
5. The name **updates throughout the transcript** instantly

![Edit Speaker Names panel with the name Narrator being typed for one speaker](/img/screenshots/speakers/07-edit-speaker-name.png)

![Speaker editor with identified speakers and voice match suggestions](/img/screenshots/speakers/speaker-editor-panel.png)

### Create Speaker Profiles

When you name a speaker, OpenTranscribe can:

1. **Create a global profile** for that speaker
2. **Generate a voice fingerprint** using their audio
3. **Suggest that speaker** in future transcriptions
4. **Track their appearances** across multiple files

See [Speaker Management](../user-guide/speaker-management.md) for advanced features.

## Step 6: Generate a Summary (Optional)

If you've configured an LLM provider, you can generate AI summaries:

### Configure LLM (One-Time)

1. Open **Settings** from the user menu
2. Under **AI & Chat**, choose **LLM Provider Configuration**
3. Select a **provider** (OpenAI, Anthropic, Amazon Bedrock, vLLM, Ollama, OpenRouter)
4. Enter your **API key** or endpoint
5. **Test the connection**
6. Click **"Save"**

### Generate Summary

1. **Open a transcription**
2. Click the **"Summarize" button** at the top
3. Choose a **summary prompt**: the default is the **Universal Content Analyzer** (BLUF format). You can create your own; see [AI Summarization](../user-guide/ai-summarization.md).
4. Watch the **progress** (takes 10-60 seconds depending on length)
5. **View the summary** in the Summary tab

### Summary Features

The default BLUF summary includes:

- **Overview** - High-level summary in 2-3 sentences
- **Key Points** - Bullet points of main topics discussed
- **Action Items** - Tasks and assignments with priorities
- **Decisions Made** - Key decisions and outcomes
- **Follow-up Items** - Things to revisit or research
- **Speaker Analysis** - Who spoke most, key contributions

![AI-generated BLUF summary with executive overview and action items](/img/screenshots/ai-features/ai-summary.png)

## Step 7: Explore further

- [Search & Filters](../user-guide/search-and-filters.md): keyword and semantic search
- [Export formats](../user-guide/uploading-files.md#export-options): TXT, JSON, CSV, SRT, VTT, Markdown, Word and PDF from the **Export** menu on the transcript page
- [Collections](../user-guide/collections.md): group related files
- Comments: type in the Comments box under the transcript and press Enter (untick **Timestamp** for a comment on the whole file)

![Export format options dropdown](/img/screenshots/transcript/export-options.png)

## Troubleshooting

### Upload Fails

- **Check file size** (must be under 15 GB)
- **Check format** (must be supported audio/video)
- **Check disk space** (need enough storage)
- **Try again** - network errors can be temporary

### Processing Stuck

- **Check logs**: `./opentranscribe.sh logs celery-worker`
- **Check Flower**: http://localhost:5175/flower
- **Restart workers**: `./opentranscribe.sh restart`
- **Check GPU memory**: `nvidia-smi`

### Poor Transcription Quality

- **Improve audio** - re-record with better microphone
- **Reduce background noise** - use noise cancellation
- **Larger model** - switch to `large-v3` for better accuracy
- **Language setting** - ensure correct language selected

### Speakers Not Detected

- **Check your Speaker detection choice** - under **Settings → Speaker Identification → Speaker Detection**, make sure it is not **Off**, then look at the file's **Processing** section to see who detected speakers
- **Check the transcription model** - some cloud models return text only or segment timing only; a speaker change inside a segment is then not detected
- **Check the engine's models** - when speakers are detected on this server (the full image), the engine needs its model sets; run `./scripts/download-models.sh` if they are missing
- **Clear audio** - speakers need distinct voices
- **Adjust MIN/MAX speakers** - honoured by pyannote.ai, the PyAnnote engine and some cloud providers; this server's default engine counts speakers itself and ignores them
- **Manual editing** - edit speaker labels manually if needed

## Next Steps

Now that you've created your first transcription, explore:

- **[Speaker Management](../user-guide/speaker-management.md)** - Advanced speaker features
- **[AI Summarization](../user-guide/ai-summarization.md)** - Generate insights from transcripts
- **[Search & Filters](../user-guide/search-and-filters.md)** - Find content across all files
- **[Collections](../user-guide/collections.md)** - Organize your media library

## Need Help?

- **[FAQ](../faq.md)** - Common questions and answers
- **[GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues)** - Report bugs or request features
- **[GitHub Discussions](https://github.com/attevon-llc/OpenTranscribe/discussions)** - Ask questions and share tips

Happy transcribing!
