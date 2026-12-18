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

Export Options, Document export (Word and PDF): see [Exporting transcripts](./exporting-transcripts.md).

File Management: see [Managing your files](./managing-files.md).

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

## YouTube cookie sign-in and ban recovery

### Why Cookie Authentication?

**Without cookies:** Can only download public videos
**With cookies:** Can download sign-in required, age-restricted, and members-only videos

**Anti-Bot Benefit:** Cookies make your downloads look like normal browser traffic, reducing bot detection risk.

---

### ⚠️ CRITICAL: Account Ban vs IP Ban

#### Two Types of Bans

**IP Ban (what you likely have):**
- Your machine's IP address is flagged
- Affects ALL activity from that IP
- Browser shows "Are you a bot?" challenge
- Temporary - usually clears after IP change + 24-48 hours

**Account Ban (much worse!):**
- Your Google account gets suspended
- Permanent - affects all Google services
- Can happen if you use cookies from a banned IP

#### The Risk of Cookies on a Banned IP

**DANGER:** If you use cookies from your Google account while your IP is banned, YouTube will associate your legitimate account with bot behavior and could ban your ACCOUNT permanently.

**Safe approach:**
1. Enable VPN → Get new IP
2. Clear all browser cookies
3. Wait 24-48 hours
4. THEN log into YouTube fresh (with new IP)
5. THEN set up cookie extraction

**Never use cookies from the banned IP period!**

---

### Do You Even Need Cookies?

**Most users don't!** Ask yourself:

❌ **Public videos only?** → Don't need cookies (90% of YouTube)
✅ **Age-restricted videos?** → Need cookies
✅ **Members-only content?** → Need cookies
✅ **Private/unlisted videos?** → Need cookies

**Recommendation:** Run WITHOUT cookies for 24-48 hours first. The anti-bot features (staggering, jitter, rate limits) work perfectly without cookies and keep your Google account safe.

---

### Setup Methods

#### Method A: Browser Extraction (Recommended for XRDP/GUI)

**Requirements:**
- Firefox installed in Docker container
- Browser profile directory accessible to container
- You logged into YouTube in that browser

**Step 1: Add Firefox to backend container**

Edit `backend/Dockerfile.prod`, add after other apt-get installs:

```dockerfile
RUN apt-get update && \
    apt-get install -y firefox-esr && \
    rm -rf /var/lib/apt/lists/*
```

**Step 2: Mount your Firefox profile**

Edit `docker-compose.yml`, add under backend service volumes:

```yaml
volumes:
  - ~/.mozilla/firefox:/home/appuser/.mozilla/firefox:ro
```

**Step 3: Enable in `.env`**

```bash
YOUTUBE_COOKIE_BROWSER=firefox
```

**Step 4: Rebuild and restart**

```bash
docker build -t davidamacey/opentranscribe-backend:latest -f backend/Dockerfile.prod backend/
./opentr.sh restart-backend
```

**Step 5: Log into YouTube**

Open Firefox on your Linux machine and log into YouTube. The cookies are automatically shared with the container.

---

#### Method B: Manual Cookie File (Headless Servers)

**Best for:** Servers without GUI/XRDP

**Step 1: Export cookies from your desktop browser**

1. Install browser extension "Get cookies.txt LOCALLY" (Firefox/Chrome)
2. Visit youtube.com while logged in
3. Click extension to export `cookies.txt`
4. Copy file to server

**Step 2: Mount cookies.txt to container**

Edit `docker-compose.yml`, add under backend service volumes:

```yaml
volumes:
  - /path/to/cookies.txt:/app/cookies.txt:ro
```

**Step 3: Enable in `.env`**

```bash
YOUTUBE_COOKIE_FILE=/app/cookies.txt
```

**Step 4: Restart**

```bash
./opentr.sh restart-backend
```

---


### Recovering from IP Ban

#### Signs You're Banned

- Browser shows "Are you a bot?" challenge
- Downloads fail with "sign in to confirm you're not a bot" error
- Happens even with different YouTube accounts

#### ⚠️ CRITICAL: Clear Celery Queue First!

**BEFORE starting containers**, you must purge old failed tasks:

```bash
# Start Redis only
docker compose up -d redis

# Purge ALL queued tasks (old download attempts)
docker run --rm --network opentranscribe_default \
  -e REDIS_HOST=redis \
  -e REDIS_PORT=6379 \
  davidamacey/opentranscribe-backend:latest \
  celery -A app.core.celery purge -f

# Alternative: Use redis-cli to clear everything
docker exec -it opentranscribe-redis redis-cli FLUSHDB
```

**Why this matters:** Celery will auto-retry old failed downloads when backend starts. This will immediately trigger bot detection again!

#### Recovery Steps (MUST DO IN ORDER!)

##### 1. Enable VPN (CRITICAL!)

```bash
# Enable PIA VPN or any VPN service
# Verify new IP:
curl ifconfig.me
```

**DO NOT proceed without VPN!** Testing without VPN reinforces the ban.

##### 2. Clear Browser Cookies

- Firefox: Settings → Privacy → Clear Data → Cookies
- Chrome: Settings → Privacy → Clear Browsing Data → Cookies

This removes "tainted" cookies associated with the banned IP.

##### 3. Restart Browser with VPN Active

Open browser, verify YouTube doesn't show bot challenge. If it does, cycle VPN to a new IP.

##### 4. Log into YouTube Fresh

Log in with VPN active. These are "clean" cookies tied to the new IP.

##### 5. Set Up Cookie Authentication

Follow Method A or B above using the fresh cookies.

##### 6. Test Conservatively

**Start with anti-bot features but NO cookies:**

```bash
# Keep these in .env (default - already enabled):
YOUTUBE_PLAYLIST_STAGGER_ENABLED=true
YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED=true
YOUTUBE_USER_RATE_LIMIT_ENABLED=true

# Leave cookies disabled initially:
YOUTUBE_COOKIE_BROWSER=
YOUTUBE_COOKIE_FILE=
```

**Testing schedule:**

```bash
# Hour 0: Restart backend to pick up the .env changes above
./opentr.sh restart-backend

# Hour 0: Test ONE public video
# Submit single video, wait 15 minutes

# Hour 1: Test small playlist (2-3 videos)
# Check logs for staggering:
docker logs opentranscribe-celery-worker 2>&1 | grep "scheduled"

# Hour 2: 5 videos
# Hour 4: 10 videos
# Hour 8: 20 videos

# Day 2: Normal usage (50/hour, 500/day)
```

**Check logs during testing:**

```bash
# Verify jitter is working
docker logs opentranscribe-celery-worker 2>&1 | grep "jitter"
# Should see: "Applying pre-download jitter: X.Xs"

# Verify staggering is working
docker logs opentranscribe-celery-worker 2>&1 | grep "scheduled"
# Should see progressive delays

# Check for errors
docker logs opentranscribe-celery-worker 2>&1 | grep -i "error\|sign"
```

**If you see ANY errors: STOP immediately and wait 24 hours.**

##### 7. After 48 Hours: Consider Cookies (Optional)

If 48 hours pass with no errors AND you need sign-in required videos:

```bash
# Only NOW add cookies (with VPN still active)
YOUTUBE_COOKIE_BROWSER=firefox

# Your cookies are now tied to the clean VPN IP
```

---

### Configuration Reference

#### Cookie Authentication

```bash
# Browser extraction (auto-detects cookies)
YOUTUBE_COOKIE_BROWSER=firefox
# Options: firefox, chrome, chromium, edge, safari, opera

# Explicit cookie file (manual export)
YOUTUBE_COOKIE_FILE=/app/cookies.txt
```

#### Rate Limiting (Prevents Future Bans)

```bash
# Enable rate limiting
YOUTUBE_USER_RATE_LIMIT_ENABLED=true

# Quotas per user
YOUTUBE_USER_RATE_LIMIT_PER_HOUR=50    # Downloads per hour
YOUTUBE_USER_RATE_LIMIT_PER_DAY=500    # Downloads per day
```

#### Playlist Staggering (Prevents Simultaneous Requests)

```bash
# Enable staggering
YOUTUBE_PLAYLIST_STAGGER_ENABLED=true

# Delay settings
YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS=5    # Min delay between videos
YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS=30   # Max delay (caps here)
YOUTUBE_PLAYLIST_STAGGER_INCREMENT=5      # Delay increases per video
```

#### Pre-Download Jitter (Adds Randomness)

```bash
# Enable jitter
YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED=true

# Random delay range
YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS=2
YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS=15
```

---

### Best Practices Going Forward

#### Conservative Usage Patterns

**Good patterns (low risk):**
- Single videos throughout the day
- Small playlists (&lt;10 videos) with default staggering
- Total: 20-30 videos/day spread over 8+ hours

**Moderate patterns (medium risk):**
- Medium playlists (10-30 videos) with staggering
- Total: 50-100 videos/day spread over full day

**Aggressive patterns (high risk):**
- Large playlists (50+ videos) back-to-back
- Total: 500 videos/day at rate limit max
- May work, but increases detection risk

#### If Errors Occur

**First error:**
- STOP all downloads immediately
- Wait 1 hour
- Test with single video

**Second error within 24 hours:**
- STOP completely
- Wait 24-48 hours
- May need to cycle VPN IP

**Third error:**
- Consider IP/account is flagged
- Switch VPN server/region
- Wait 48 hours minimum
- Consider reducing limits by 50%

---

### Troubleshooting

#### "Containers auto-retry old failed tasks!"

**Problem:** Celery recovers failed tasks when backend starts, immediately triggering bot detection again.

**Solution:** Purge queue BEFORE starting:

```bash
# Start Redis only
docker compose up -d redis

# Purge ALL queued tasks
docker run --rm --network opentranscribe_default \
  -e REDIS_HOST=redis \
  davidamacey/opentranscribe-backend:latest \
  celery -A app.core.celery purge -f

# Or use redis-cli
docker exec -it opentranscribe-redis redis-cli FLUSHDB

# NOW restart backend
./opentr.sh restart-backend
```

#### "Still getting sign-in errors after enabling cookies"

**Check 1:** Is Firefox installed in the container?

```bash
docker exec opentranscribe-backend firefox --version
```

**Check 2:** Is the profile directory mounted?

```bash
docker exec opentranscribe-backend ls -la /home/appuser/.mozilla/firefox/
```

**Check 3:** Are you using VPN consistently?

Make sure VPN was active when you logged into browser AND when testing downloads.

**Check 4:** Check logs for cookie extraction

```bash
docker logs opentranscribe-celery-worker 2>&1 | grep -i cookie
```

#### "Videos work individually but playlists trigger bans"

**Solution:** Increase stagger delays temporarily

```bash
# Add to .env:
YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS=30
YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS=120

# Test with small playlists (2-3 videos) first
```

#### "Cookies expire or stop working"

**Cause:** YouTube sessions expire after ~2 weeks of inactivity

**Solution:** Log into YouTube in browser again to refresh cookies. No config changes needed.

---


### Security Notes

- **Your Google password is NEVER stored** - only session cookies are used
- Cookies are read-only from browser database files
- Container only has read access to your browser profile
- Cookies are only used for yt-dlp downloads, not stored anywhere else

---

### Disabling Cookie Authentication

To go back to non-authenticated downloads:

```bash
# Remove or comment out in .env:
# YOUTUBE_COOKIE_BROWSER=
# YOUTUBE_COOKIE_FILE=

# Restart backend
./opentr.sh restart-backend
```

Anti-bot features (staggering, jitter, rate limits) still work without cookies.
