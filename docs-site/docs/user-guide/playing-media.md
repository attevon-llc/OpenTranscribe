---
description: How a recording plays in the browser, what happens to video a browser cannot play, and the player's transcript, caption and keyboard features
---

# Playing media

![/files/file: Player, waveform and transcript with named speakers](/img/screenshots/transcript/transcript-file-page.png)

## What plays, and how

OpenTranscribe plays the original file when your browser can. When it cannot (for example an
AVI, or a codec the browser lacks), the server converts the video **while you watch**, like Plex or
Jellyfin, and streams it to the player. **Preparing playback...** shows while the first part is
made. Nothing extra is stored by default: the converted pieces live in a temporary cache that is
purged when the file's media is deleted.

- A picture the browser already understands is re-wrapped (copied) rather than re-encoded, which is
  cheap; otherwise it is transcoded, on the graphics card's hardware encoder (NVENC) while one is
  free and on the CPU otherwise. A transcode that fails on the card is re-run on the CPU.
- If the server is busy converting other videos you see **The server is busy converting other
  videos. Try again in a moment.**
- If conversion is switched off, a video the browser cannot play plays its **audio track only**.
- If a video cannot be played at all, you can still download it: **This video can't be played here.**

Which upload formats are accepted, and which play directly, is listed in
[Uploading files](./uploading-files.md#supported-formats).

![/files/file: Player, waveform and transcript with named speakers](/img/screenshots/transcript/transcript-file-page.png)

## In the player and transcript

- **Follow playback** keeps the transcript scrolled to the spoken word; scrolling away pauses it
  and **Resume auto-scroll** brings it back.
- Click any word to jump to it. The spoken word is highlighted. If you edit a segment and its word
  timings cannot be recomputed, the segment says so and its word highlighting is off.
- **Show uncertain words** underlines words the model was unsure of.
- The **Speakers timeline** under the player shows each speaker's turns; the left and right arrow
  keys jump between turns, Home and End to the first and last.
- The **Captions** menu has a **Caption size** control. **Focus mode** switches the file page to a layout focused on the player and transcript.
- Single-key shortcuts control the player; the shortcuts dialog (**Keyboard shortcuts**) lists them
  and has a **Single-key shortcuts** switch to turn them off if they clash with speech input or
  assistive technology. Space and the arrow keys keep working.

## Redacted audio

If **Mask the audio too** is on for you (Settings, Privacy & Redaction, Content Redaction), or an
administrator has mandated audio masking, redacted passages are muted or replaced by a tone in the
audio you play and download. A redacted copy is prepared the first time you open such a file;
playback waits until it is ready, and the original is never served to a person whose audio is
masked.

![/settings > Data & Storage > Media Cache: Media playback settings](/img/screenshots/settings/settings-media-playback.png)

## For administrators

**Settings, Data & Storage, Media Cache**, in the **Media playback** card (a super admin), controls conversion for everyone:

| Setting | Options |
|---|---|
| **Videos the browser cannot play** | **Convert while watching** (default) or **Audio only** |
| **Maximum picture height** | Lower values use less CPU for each viewer |
| **Video encoder** | **Automatic (graphics card when free)** or **CPU only** |
| **Converted copies** | **Only while watching (temporary cache)** or **Ahead of time, and keep the copy**: each such video is converted once in the background and kept |
| **Existing videos** | **Convert existing videos** converts the library's videos a browser cannot play (needs the ahead-of-time mode saved first; can be run again) |

Changing the maximum height makes copies kept earlier stale and they are made again. The engine
refuses new playback work when the cache disk is below its free-space floor. GPU use is leased from
the same VRAM governor as transcription (see [Engine](../operations/engine-preview.md)); live
sessions have priority.
