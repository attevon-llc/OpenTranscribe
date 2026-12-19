---
title: "Cloud transcription providers"
description: "Cloud transcription providers"
---
![Settings > Transcription > Cloud providers: Cloud ASR provider list (none configured)](/img/screenshots/settings/settings-cloud-asr-providers.png)

Part of [Transcription](./transcription.md).

## Cloud providers, formats and limits

The processing stages are described in [Architecture](../developer-guide/architecture.md).

### Cloud ASR Providers

```mermaid
flowchart TD
    NewFile([New File Uploaded]) --> CheckMode{Check ASR\nProvider Config}

    CheckMode -->|Local engine| GPU["Engine job"]
    CheckMode -->|Cloud Provider| Cloud["cloud-asr Worker Queue"]

    GPU --> LocalWhisper[Engine transcription\nWhisper or Parakeet]
    LocalWhisper --> LocalDiarize[Speaker detection\non this server]
    LocalDiarize --> Segments[(Transcript Segments)]

    Cloud --> ProviderAPI[Cloud provider transcribes]
    ProviderAPI --> CloudSpeakers{Where are\nspeakers detected?}
    CloudSpeakers -->|The provider itself| CloudResult[Cloud Transcript]
    CloudSpeakers -->|pyannote.ai or another\nsaved provider| CloudResult
    CloudSpeakers -->|This server, after\ntranscription| CloudResult
    CloudResult --> LocalEmbed[Voiceprints computed\non this server's CPU]
    LocalEmbed --> Segments

    Segments --> Postprocess[Postprocess Stage\nSearch indexing, analytics]
```

In addition to local Whisper models, OpenTranscribe supports cloud ASR providers, which need no GPU and are what the lite (cloud-only) deployment uses:

| Provider | Status |
|----------|--------|
| **Deepgram** | Tested |
| **AssemblyAI** | Tested |
| **OpenAI** (`whisper-1`, `gpt-4o-transcribe`, `gpt-4o-transcribe-diarize`) | Experimental |
| **Google Speech-to-Text** | Experimental |
| **AWS Transcribe** | Tested |
| **Azure Speech** | Experimental |
| **Speechmatics** | Tested |
| **Gladia** | Tested |
| **pyannote.ai** | Tested |
| **OpenAI-compatible server** (your own `/v1/audio/transcriptions` endpoint; base URL required, API key optional, audio is sent to that server) | Experimental |

"Experimental" means the provider has not been fully tested against a live account with real API keys — it should work, but results may vary. See [Provider Caveats](#provider-caveats) below before relying on a specific provider for diarization or large files.

**Which models return speakers and timestamps** is not repeated here, because it changes per model and a hand-copied list goes stale. The table in [Which cloud providers return speakers](../installation/deployment-variants.md#which-cloud-providers-return-speakers) is generated from the same provider catalog the app uses to plan each run.

**Translation to English** among the cloud providers is available only with OpenAI's `whisper-1` model; every other cloud provider transcribes in the source language.

**A text-only model can still get speakers.** If your transcription model returns no speakers of its own, choose where speakers are detected under Settings → Speaker Identification → Speaker detection:

- **Automatic** (the default) detects speakers on this server after the cloud transcription, on the full image. On the lite image this server cannot detect speakers, so Automatic is refused for a text-only model there; choose the pyannote.ai cloud service or another provider that returns speakers instead.
- **pyannote.ai cloud service** runs speaker detection in the cloud alongside the transcription, billed to your pyannote.ai key.
- **Off** assigns every segment to one speaker.

Another saved provider configuration that returns speakers can also be the speaker detector. That provider bills a full transcription of every recording and receives the audio, even though only its speakers are used, and the app warns you about it before you save. If it is the provider that already transcribes, its own speakers are used and nothing is billed twice.

#### What the model labels mean

Every place that picks a transcription model labels it the same way, taken from the same provider catalog the pipeline plans with:

- **Speakers included** (the model labels who spoke, so no separate speaker detection is needed) or **Text only** (speakers come from this server or from another provider, chosen under Speaker Identification).
- **Word timing**, **Segment timing** or **No timing**. A model with no timing cannot be combined with speaker detection; with segment timing, a speaker change inside one segment is missed when a different detector adds the speakers.

You see these labels in Settings → Transcription → Model (this server's model and the transcription now in use, with a one-line explanation) and Cloud providers (each saved provider, and the model and provider lists when you add one), in the upload wizard's Options and Review steps, in the reprocess dialog, and in the Speaker Detection card's list of saved providers. Where a plain dropdown cannot show badges, the labels are part of each option's text.

**A model with no timestamps cannot receive speakers from any detector.** `gpt-4o-transcribe` returns text with no times, so there is nothing to line speaker turns up against. With that model, any speaker-detection choice other than Off is refused before the file is queued; pick a model with word or segment timing, or turn speaker detection off. A model with segment timing only (for example `whisper-1`) gets speakers per segment, so a speaker change inside a segment is not detected.

**Configuration**: Set the ASR provider per-user in Settings, or via environment variables. The pipeline routes a local file to the engine and a cloud file to the `cloud-asr` queue. Speaker detection by a cloud service also runs on `cloud-asr`.

**A cloud plan never falls back to local Whisper.** If your chosen cloud provider cannot be set up when the file is processed (for example a saved key that no longer decrypts, or a configuration that was removed), the file fails with a configuration error instead of being transcribed on this server against your choice. A failure returned by the provider itself also fails the file; it is not retried automatically.

### Provider Caveats

Cloud providers have vendor-specific quirks that are easy to trip over:

- **Azure Speech** — diarization only works through the `ConversationTranscriber` API. If a config ends up routed through the plain `SpeechRecognizer` endpoint instead, it silently returns **no speakers at all** rather than an error.
- **OpenAI** — a hard **25 MB** file size limit. Only `gpt-4o-transcribe-diarize` returns speakers, and `gpt-4o-transcribe` returns no timestamps (see above). Translation to English only works on the `whisper-1` model.
- **pyannote.ai** — polls for job completion with a **300-second timeout**, far shorter than other cloud providers (30–120 minutes). Long files can fail here first even though the job itself would have finished with more time.
- **AssemblyAI** — model selection is sent as a `speech_models` list, and only `universal-3-pro` and `universal-2` are currently accepted by the API.
- **Google Cloud Speech and Azure** — `validate_connection()` makes no network call for either provider, so a bad credential still "validates" successfully; you only find out it's wrong when a real transcription job fails.

**Lite mode (cloud only)**: Cloud providers require no GPU — the lite deployment runs on CPU-only hardware and does transcription and speaker detection with cloud providers only (no local transcription and no local speaker detection). Speakers come from a transcription provider that returns them, from pyannote.ai, or from another saved provider configuration. Voiceprints are still computed on this server (by the engine's `Embed`, the same speaker model), never taken from a vendor, so cross-file speaker matching works the same for local and cloud-transcribed files. See [Deployment Variants](../installation/deployment-variants.md) for what each image can do.

### Supported Formats

**Audio**:
- MP3, WAV, FLAC, M4A, OGG, Opus, AAC, WMA, AIFF and more
- Any format FFmpeg can decode

**Video**:
- MP4, MOV, AVI, MKV, WebM, FLV, MPEG, 3GP and more
- Audio extracted automatically

Which formats play in the browser, which are converted for playback and which get an audio-only preview is listed in [Uploading Files: Supported Formats](../user-guide/uploading-files.md#supported-formats).

### File Size Limits

- Maximum upload: **15 GB** by default (an administrator can change it with `MAX_UPLOAD_BYTES`)
- Suitable for GoPro and high-quality recordings
- No duration limits
- Handles multi-hour recordings
