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

A video in MP4, MOV or MKV whose *picture codec* no browser decodes (for example MPEG-4 Part 2,
ProRes or Theora) also gets the audio-only preview. Files uploaded before playback conversion existed
get their playable copy when next reprocessed.

**Size limit:** 15 GB per file by default (`MAX_UPLOAD_BYTES`, 16106127360 bytes). Larger videos can be audio-extracted in the browser first (see below).

## How Your Files Are Processed

Every recording gets transcription, speaker detection, voiceprints and, if an AI provider is set up,
AI features. Who transcribes and who detects speakers is chosen under **Settings > Transcription & Speakers**
(**Transcription > Model** and **Speaker Identification > Speaker Detection**). The options,
the combinations that are refused and cloud-only (lite) deployments are described in
[Speaker diarization](../features/speaker-diarization.md) and
[Transcription](../features/transcription.md); lite is covered in
[Deployment Variants](../installation/deployment-variants.md).

**Settings > Transcription & Speakers > Processing pipeline** is a read-only summary of how your
next recording will be processed: the four steps (transcription, speaker detection, speaker
identification with voiceprints, AI features), where each runs (this server or a named cloud
provider), and any problem with your choices with a link to the setting that fixes it.

![/settings > Transcription & Speakers > Processing pipeline: Rows showing where each step runs](/img/screenshots/settings/settings-processing-pipeline.png)
![Processing pipeline summary listing transcription, speaker detection, speaker identification and AI features, each with where it runs](/img/screenshots/settings/settings-processing-pipeline.png)

### What happened to a particular file

Each file records how it was actually processed. Open the file and expand the **Processing**
section (next to **File Details**), or open **My Files Status** and click **Details** on a file.
One row per step:

![/files/<id> > Processing: Steps with where each ran, a forced-alignment note](/img/screenshots/processing/file-processing-details.png)
![Processing section of a file page listing the engine that ran each step](/img/screenshots/processing/file-processing-details.png)

| Row | Shows |
|---|---|
| **Transcription** | The provider and model, and whether it ran on **This server** or in the **Cloud** |
| **Speaker detection** | Who detected speakers and where (or **Off**) |
| **Voiceprints** | The voiceprint engine or model, always on **This server** |
| **Summary**, **Topics**, **Speaker name suggestions** | The AI provider and model used, and where it ran |

The transcription row also shows the timing the transcript has (**Word timing**, **Segment timing** or
**No timing**). A step that did not run says **Not run** or **Off**; files processed before this record
existed say **Not recorded (processed before this was tracked)**.

## Upload Methods

Click **Add Media** (top right of the gallery toolbar) to open the upload dialog. It is a short
stepper: **Media**, **Tags** and **Collections** (both optional), **Options** (transcription model and
the AI summary switch), **Speakers** (the voice-identification statement; skipped when speaker detection is
off or the Fast model is chosen) and **Review**. A large video adds an **Extract** step. Use **Review
with defaults** to skip ahead with your saved settings. The first step has three tabs, **Upload File**,
**Media URL** and **Record Audio**.

![Gallery > Add Media dialog, Upload File tab: Drop zone, no file chosen](/img/screenshots/upload/upload-add-media-file.png)
![Add Media dialog on the Review step listing source, tags, collections, speakers, model and AI summary choices](/img/screenshots/upload/upload-add-media-review.png)

### Drag and drop, or browse

Drag files onto the **Add Media** drop zone, or click it to browse, then click **Upload**.

### Files with more than one audio track

A video can carry several audio tracks, for example the original and a dub. When there is more than
one, the file's page lists them under **Audio tracks** (language tag, channels, codec, title), with the
transcribed one marked. The **first** track is transcribed by default. To use another, click
**Reprocess**, pick **Transcription & Diarization** (or **Re-diarize Only**) and choose it under
**Audio track to transcribe**. Transcript, speakers, waveform and player audio then follow that track;
since a browser cannot switch tracks in a video, the file gets an audio-only preview of it.

#### Forcing the transcription language

If auto-detection picks the wrong language, open the file's page, click **Reprocess**, pick
**Transcription & Diarization**, and choose the language under **Transcription language**.
**Default** keeps your saved setting (Settings > Transcription); **Auto-detect** forces detection for
this run. It applies to one file, is remembered with it (retries use it too), and works with the local
engine and every cloud ASR provider.

### Large videos: audio extraction

When a video is larger than your threshold, the dialog adds an **Extract** step: **Extract Audio**
(recommended) or **Upload Full Video**. Extraction runs in your browser, so only the smaller audio
track is uploaded (always the first track; upload the full video to use another). Turn it on or off,
set the **File Size Threshold** and choose whether to be asked each time under **Settings > Audio Extraction**.

### Media URL (1800+ platforms)

In **Add Media**, open the **Media URL** tab and paste the link. Anything yt-dlp supports works
(YouTube including playlists, Dailymotion, Twitter/X, TikTok, Vimeo and more). Vimeo, Instagram,
Facebook and TikTok often need a sign-in and may fail. A failed download shows a platform-specific
reason, such as authentication required, geo/age restriction or premium content.

![Add Media dialog, Media URL tab: A public-domain video URL filled in](/img/screenshots/upload/upload-add-media-url.png)
![URL import with YouTube and platform support](/img/screenshots/upload/upload-add-media-url.png)

Defaults for resolution, audio-only and audio bitrate are under **Settings > URL Import Quality**.
Override them per download with **Download Options** on the **Media URL** tab.

### Voice identification for this recording

The Speakers step has an unchecked box: "I state that the speakers in this recording agreed to voice
identification". Checking it records your statement and the time (it is not verified). You can turn voice
identification off later from the speaker panel, which deletes the voiceprints already made. See
[Privacy controls](../features/privacy-controls.md#per-recording-voice-identification-a-fifth-narrower-control).

## Organizing During Upload

Assign **tags** and **collections** on the **Tags** and **Collections** steps of the upload dialog
(pick existing ones, type new tag names, or click **Create collection**). Both steps are optional, and
both can be managed later from the file page. With auto-labeling on (Settings > AI & Chat >
Auto-Labeling), tags and collections can also be suggested after transcription; see
[AI Summarization](./ai-summarization.md#auto-labeling).

## Selective Reprocessing

Open a file's page and click **Reprocess** (or select several files in the gallery and use bulk
reprocess), then choose the stages to re-run:

- **Transcription & Diarization**: full re-transcription with speaker detection under your current settings. Replaces all transcript data.
- **Re-diarize Only**: re-run speaker detection on the existing text. Needs word-level timestamps. When your **Speaker detection** choice is the provider's own speakers (or Off), speakers are detected on this server instead.
- **Search Indexing**, **Analytics**, **Speaker Identification (AI)**, **AI Summary**, **Topic & Tag Extraction**: rebuild just that stage, for example a new summary prompt without re-transcribing.

A re-run that cannot work with your settings is refused before anything is deleted.

Exporting: [Exporting transcripts](./exporting-transcripts.md). File management:
[Managing your files](./managing-files.md). Per-speaker talk time and turns:
[Speaker Management](./speaker-management.md#speaker-analytics).

## Recording Audio

Click **Add Media**, open **Record Audio**, grant microphone permission, pick a **Microphone Device**
if you have several, and click **Start Recording**. A level meter and duration counter show progress,
and you can pause and resume. Click **Stop** to upload the recording (WebM/Opus) and start
processing. Quality (**Standard**, **High**, **Maximum**), the maximum duration and auto-stop are under
**Settings > Microphone Recording**.

![Add Media dialog, Record Audio tab: Microphone list and Start Recording](/img/screenshots/upload/upload-add-media-record.png)

## YouTube cookie sign-in and ban recovery

Public videos need no cookies. Cookies are only for age-restricted, members-only and private videos;
the staggering, jitter and rate limits below are on by default and work without them.

:::danger[Never use cookies from a banned IP]
If YouTube flags your server's IP ("Are you a bot?"), using your Google account's cookies from
that IP can get the **account** banned permanently. Recover first: stop all downloads, clear the
queue, change IP (VPN), clear browser cookies, wait 24-48 hours, then log in fresh.
:::

### Set up cookies

Export `cookies.txt` from a logged-in browser (for example with the "Get cookies.txt LOCALLY"
extension), mount it read-only into the backend and worker containers, and set it in `.env`:

```bash
YOUTUBE_COOKIE_FILE=/app/cookies.txt        # mounted file
# or read a browser profile mounted into the container
YOUTUBE_COOKIE_BROWSER=firefox              # firefox, chrome, chromium, edge, safari, opera
```

Then `./opentr.sh restart-backend`. Only session cookies are used. Sessions expire after about two
weeks idle: re-export. To go back to anonymous downloads, empty both variables and restart.

### Rate limiting and staggering

| Setting | Default | Effect |
|---|---|---|
| `YOUTUBE_PLAYLIST_STAGGER_ENABLED` | `true` | Delays successive playlist videos |
| `YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS` / `_MAX_SECONDS` / `_INCREMENT` | 5 / 30 / 5 | First delay, cap, and growth per video |
| `YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED` | `true` | Random delay before each download |
| `YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS` / `_MAX_SECONDS` | 2 / 15 | Jitter range |
| `YOUTUBE_DOWNLOAD_RATE_LIMIT` | `30/h` | Overall download rate |
| `YOUTUBE_USER_RATE_LIMIT_PER_HOUR` / `_PER_DAY` | 50 / 500 | Per-user quotas |

### If downloads start failing

1. Stop downloads, wait an hour, then try one video. A second error within 24 hours: stop for 24-48 hours and change IP.
2. Purge queued download tasks before restarting (start only Redis and flush the queue), or workers retry them at once.
3. Ramp up slowly afterwards: one video, then 2-3, 5, 10 and 20 over a day. Add cookies only after the new IP has been clean for 48 hours.

For sign-in errors with cookies set, check `./opentr.sh logs celery-worker` for cookie messages. Other download problems: [Troubleshooting](../installation/troubleshooting.md).
