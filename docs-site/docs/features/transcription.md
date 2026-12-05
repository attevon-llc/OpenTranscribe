---
---

# Transcription Engine

OpenTranscribe uses WhisperX 3.8.6 with the faster-whisper backend for state-of-the-art speech recognition. The pipeline separates CPU and GPU work (see [Architecture](../developer-guide/architecture.md)) and supports both local Whisper models and cloud ASR providers.

## WhisperX Technology

**WhisperX** combines multiple AI models for superior transcription:

- **Whisper**: OpenAI's robust speech recognition model
- **Faster-Whisper**: Optimized inference engine with BatchedInferencePipeline
- **Native Word Timestamps**: Cross-attention DTW for word-level timing (no separate alignment model needed)
- **Voice Activity Detection**: Silero VAD for precise speech detection

## Models and speed

The default model is **large-v3-turbo**, much faster than large-v3 with excellent accuracy. Speed
depends on your GPU and model; a measured benchmark of the pipeline (3.3-hour file on an RTX A6000)
is in [Pipeline optimization](./pipeline-optimization.md).

## Model Selection

Choose the right Whisper model for your use case:

| Use Case | Model | Speed | Accuracy | Why |
|----------|-------|-------|----------|-----|
| **English audio** | `large-v3-turbo` | **Much faster** | Excellent | Default, fastest option |
| **Spanish/French/German/Japanese** | `large-v3-turbo` | **Much faster** | Excellent | Good accuracy, fast |
| **Thai/Cantonese/Vietnamese** | `large-v3` | Standard | Better | Turbo has reduced accuracy for these |
| **Translation to English** | `large-v3` | Standard | Excellent | **Turbo cannot translate** |
| **Maximum accuracy needed** | `large-v3` | Standard | **Best** | Slightly better than turbo |

**Critical Note**: The `large-v3-turbo` model cannot translate audio to English. If you enable "Translate to English" in settings, you must switch to `large-v3`.

**Configuration**:

Set the model in Settings → Transcription → Provider & Model (super admin), or via environment variable:

```bash
WHISPER_MODEL=large-v3-turbo  # Default (much faster)
WHISPER_MODEL=large-v3        # For translation or maximum accuracy
```

## Multi-Language Support

**100+ Languages Supported**:

OpenTranscribe supports transcription in over 100 languages, including:

- English (US, UK, Australian, Indian)
- Spanish, French, German, Italian, Portuguese
- Russian, Japanese, Chinese (Simplified/Traditional)
- Arabic, Hindi, Korean, Vietnamese, Thai
- Dutch, Polish, Turkish, Swedish, Norwegian
- And 80+ more languages from the Whisper model

### Language settings

**User-Configurable Options**:

1. **Source Language**:
   - Auto-detect (default) - Whisper automatically identifies the language
   - Manual selection - Specify language for improved accuracy

2. **Translation to English**:
   - Toggle on/off - Choose to keep original language or translate
   - Default: Off (keeps original language)
   - Useful when you need English output from foreign audio

3. **Word-Level Timestamp Support**:
   - All 100+ languages support native word-level timestamps via faster-whisper cross-attention DTW
   - No separate alignment model (WAV2VEC2) required — timestamps are generated during transcription

**Language Settings Location**: Settings → Transcription → Language

## Word-Level Timestamps

Every word gets precise timing:

```json
{
  "word": "OpenTranscribe",
  "start": 1.24,
  "end": 1.89,
  "confidence": 0.98
}
```

**Benefits**:
- Click transcript to seek in media player
- Precise speaker segment boundaries
- Accurate subtitle generation
- Time-stamped comments

### Cross-attention DTW instead of forced alignment

Word timestamps come from **cross-attention Dynamic Time Warping (DTW)** inside Whisper, not from a
WAV2VEC2 forced-alignment model. **No forced alignment and no wav2vec2 alignment model runs at any
point in the pipeline**, for local or cloud transcription. Local Whisper word times come from
cross-attention DTW; a cloud model's times are whatever its provider returns, and speaker turns are
matched to those (per word, or per segment when the model only returns segment times). This covers all
100+ Whisper languages with no extra model. Silero VAD splits audio into independent chunks that are
transcribed in parallel, so timestamps do not drift cumulatively across a long file. Raw segments are
then validated (monotonic times, duration caps, interpolation for low-confidence words), split into
sentences with NLTK, deduplicated and clamped so adjacent segments do not overlap. Benchmark numbers
and the comparison with forced alignment are in
[Pipeline optimization](./pipeline-optimization.md).

## Audio preprocessing

Audio is converted to 16 kHz, mono, 16-bit PCM WAV with FFmpeg before transcription. Multi-channel
audio is mixed down to mono, and a chosen audio track is used when the file has several. No noise
reduction or volume normalization is applied; the audio is transcribed as recorded.

## Other local models

Thirteen local Whisper models are offered; the full list with download state is in
[Local transcription models](./local-transcription-models.md). Beyond `large-v3-turbo` (default) and
`large-v3` (translation, maximum accuracy), the ones people choose between are `small` and `medium`
for CPU or low-VRAM systems and **CrisperWhisper**.

CrisperWhisper (`nyrahealth/faster_CrisperWhisper`) is a local model tuned for verbatim
transcription — it preserves disfluencies and word-level timing precision rather than
smoothing them out, which is useful for captioning or other work that needs tight word timing. It is
English-only and does not support translation. Select it via Settings → Transcription →
Provider & Model (super admin) or `WHISPER_MODEL=nyrahealth/faster_CrisperWhisper`.

:::info[Hybrid Mode (Low-VRAM NVIDIA GPU)]
When the GPU cannot fit the transcription model, OpenTranscribe automatically switches to **hybrid mode**: the `small` model runs on CPU (int8) while speaker detection stays on the GPU. You still get speaker-separated transcripts — just at CPU transcription speeds (slower than GPU transcription; not benchmarked).

This is a Linux/WSL2-with-NVIDIA-GPU feature. **macOS is not a hybrid-mode platform**: Docker Desktop has no Metal/GPU passthrough, so a container on Apple Silicon has no MPS device to put speaker detection on. The image that runs natively there is the lite image, which has no local Whisper and no local speaker detection: it transcribes and detects speakers with cloud providers (see [Deployment Variants](../installation/deployment-variants.md)).

Override with `WHISPER_HYBRID_MODE=true/false/auto` and `WHISPER_HYBRID_CPU_MODEL=small|medium|base`.
:::

## Cloud providers, formats and limits

The processing stages (preprocess on CPU, transcribe and detect speakers on GPU, postprocess on CPU) are described in [Architecture](../developer-guide/architecture.md).

### Cloud ASR Providers

```mermaid
flowchart TD
    NewFile([New File Uploaded]) --> CheckMode{Check ASR\nProvider Config}

    CheckMode -->|Local Whisper| GPU["GPU Worker Queue"]
    CheckMode -->|Cloud Provider| Cloud["cloud-asr Worker Queue"]

    GPU --> LocalWhisper[WhisperX Transcription]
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

You see these labels in Settings → Transcription → Provider & Model (this server's model, the transcription now in use with a one-line explanation, each saved provider, and the model and provider lists when you add one), in the upload wizard's Options and Review steps, in the reprocess dialog, and in the Speaker Detection card's list of saved providers. Where a plain dropdown cannot show badges, the labels are part of each option's text.

**A model with no timestamps cannot receive speakers from any detector.** `gpt-4o-transcribe` returns text with no times, so there is nothing to line speaker turns up against. With that model, any speaker-detection choice other than Off is refused before the file is queued; pick a model with word or segment timing, or turn speaker detection off. A model with segment timing only (for example `whisper-1`) gets speakers per segment, so a speaker change inside a segment is not detected.

**Configuration**: Set the ASR provider per-user in Settings, or via environment variables. The pipeline routes transcription to the matching queue: `gpu` for local Whisper, `cloud-asr` for cloud providers. Speaker detection by a cloud service also runs on `cloud-asr`.

**A cloud plan never falls back to local Whisper.** If your chosen cloud provider cannot be set up when the file is processed (for example a saved key that no longer decrypts, or a configuration that was removed), the file fails with a configuration error instead of being transcribed on this server against your choice. A failure returned by the provider itself also fails the file; it is not retried automatically.

### Provider Caveats

Cloud providers have vendor-specific quirks that are easy to trip over:

- **Azure Speech** — diarization only works through the `ConversationTranscriber` API. If a config ends up routed through the plain `SpeechRecognizer` endpoint instead, it silently returns **no speakers at all** rather than an error.
- **OpenAI** — a hard **25 MB** file size limit. Only `gpt-4o-transcribe-diarize` returns speakers, and `gpt-4o-transcribe` returns no timestamps (see above). Translation to English only works on the `whisper-1` model.
- **pyannote.ai** — polls for job completion with a **300-second timeout**, far shorter than other cloud providers (30–120 minutes). Long files can fail here first even though the job itself would have finished with more time.
- **AssemblyAI** — model selection is sent as a `speech_models` list, and only `universal-3-pro` and `universal-2` are currently accepted by the API.
- **Google Cloud Speech and Azure** — `validate_connection()` makes no network call for either provider, so a bad credential still "validates" successfully; you only find out it's wrong when a real transcription job fails.

**Lite mode (cloud only)**: Cloud providers require no GPU — the lite deployment runs on CPU-only hardware and does transcription and speaker detection with cloud providers only (no local Whisper and no local speaker detection). Speakers come from a transcription provider that returns them, from pyannote.ai, or from another saved provider configuration. Voiceprints are still computed on this server's CPU (the same WeSpeaker model), never taken from a vendor, so cross-file speaker matching works the same for local and cloud-transcribed files. See [Deployment Variants](../installation/deployment-variants.md) for what each image can do.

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

## Advanced Features

### Auto-Cleanup Garbage Segments

Automatically detects and removes erroneous transcription artifacts:

**What It Cleans**:
- Random special characters and symbols
- Gibberish text from audio noise
- Extremely short nonsense segments
- Repeated characters/patterns

**Configuration** (Settings → Transcription → Accuracy & Cleanup):
- **Enable/Disable**: Toggle garbage cleanup on/off
- **Threshold**: Maximum word length for detection (default 50)

**Default**: Enabled

:::tip
Enable this feature for cleaner transcripts, especially with noisy audio or music in the background.
:::

### Custom Vocabulary

Improve transcription accuracy for domain-specific terminology by adding custom vocabulary terms. These are used as hotwords for faster-whisper (local transcription) and keyword boosting for cloud ASR providers that support it (Deepgram, AssemblyAI, Speechmatics).

**Supported Domains**: medical, legal, corporate, government, technical, general

**Managing Vocabulary** (Settings → Transcription → Vocabulary):

- **Add terms** one at a time with a domain and optional category
- **Bulk import** up to 1,000 terms at once via JSON
- **Export** your vocabulary as a JSON file for backup or sharing
- **Activate/deactivate** individual terms without deleting them
- **System terms** are shared read-only entries visible to all users; user terms are private

**Example use cases**:
- Medical: drug names, procedures, anatomical terms
- Legal: case citations, legal Latin phrases, statute numbers
- Corporate: product names, internal project codenames, acronyms
- Technical: API names, programming terms, hardware model numbers

**Per-user scope**: Each user manages their own vocabulary. Terms are applied automatically during transcription when the corresponding domain is active

## Export and API

Exports are covered in [Document export](./document-export.md) and
[Uploading Files: Export Options](../user-guide/uploading-files.md#export-options). Everything in the
interface is also available through the REST API.

## Next Steps

- [GPU Setup](../installation/gpu-setup.md) - Enable GPU acceleration
- [First Transcription](../getting-started/first-transcription.md) - Try it out
- [Speaker Diarization](./speaker-diarization.md) - Add speaker detection
