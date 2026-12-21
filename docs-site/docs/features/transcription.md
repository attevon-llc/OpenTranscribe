---
title: "Transcription engine"
description: "How local transcription works in OpenTranscribe: models, languages, word timestamps, audio preprocessing, cleanup and custom vocabulary."
---
![/settings > Transcription > Model: ASR engine selector](/img/screenshots/settings/settings-asr-engine.png)

OpenTranscribe transcribes with the **engine** (`ot-engine`), a Rust service that runs Whisper and NVIDIA Parakeet natively on your GPU (or on the CPU when there is none). The same engine detects speakers, times words and computes voiceprints. Cloud ASR providers are an alternative. See [Engine](../operations/engine-preview.md) for how it runs and [Local transcription models](./local-transcription-models.md) for the model list and the Whisper-or-Parakeet routing.

## How local transcription works

- **Whisper** (default `large-v3-turbo`) and **Parakeet** (TDT 0.6B v3, 25 European languages) are loaded by the engine through one VRAM governor; idle models are evicted to make room.
- **Voice activity detection** (Silero) finds the speech and splits long audio into windows that are decoded in parallel batches, so timing does not drift across a long file.
- **Word timestamps** come from the model itself: Whisper's cross-attention alignment heads, or Parakeet's token times. An optional per-language **forced alignment** pass (wav2vec2 CTC, off by default) re-times words more precisely; see [Word-level timestamps](#word-level-timestamps).
- **Speaker detection** runs in the same engine and its turns are matched to the words; see [Speaker diarization](./speaker-diarization.md).

## Models and speed

The default model is **large-v3-turbo**, much faster than large-v3 with excellent accuracy. Speed
depends on your GPU, the model and the file; the preliminary figures for the engine and the VRAM
floors per card are in [Hardware requirements](../installation/hardware-requirements.md).

## Model Selection

Choose the right Whisper model for your use case (the engine setting **Whisper**, the default, runs the size you choose for every file; with the opt-in **Auto**, Parakeet takes the languages it covers; see [Local transcription models](./local-transcription-models.md#choose-the-asr-engine)):

| Use Case | Model | Speed | Accuracy | Why |
|----------|-------|-------|----------|-----|
| **English audio** | `large-v3-turbo` | **Much faster** | Excellent | Default, fastest option |
| **Spanish/French/German/Japanese** | `large-v3-turbo` | **Much faster** | Excellent | Good accuracy, fast |
| **Thai/Cantonese/Vietnamese** | `large-v3` | Standard | Better | Turbo has reduced accuracy for these |
| **Translation to English** | `large-v3` | Standard | Excellent | **Turbo cannot translate** |
| **Maximum accuracy needed** | `large-v3` | Standard | **Best** | Slightly better than turbo |

**Critical Note**: The `large-v3-turbo` model cannot translate audio to English. If you enable "Translate to English" in settings, you must switch to `large-v3`.

**Configuration**:

Set the model in Settings → Transcription → Model library (super admin), or via environment variable:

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
   - Every language has word-level timestamps from the model itself (Whisper's cross-attention alignment heads; Parakeet's token times)
   - An optional forced-alignment model can refine them per language; see below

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

### Where word times come from

Local Whisper word times come from cross-attention Dynamic Time Warping (DTW) inside the model, covering all of Whisper's languages with no extra model; Parakeet's come from its token times (80 ms steps). A cloud model's times are whatever its provider returns, and speaker turns are matched to those (per word, or per segment when the model only returns segment times). Raw segments are validated (monotonic times, duration caps), split into sentences in every language the engine has a splitter for, deduplicated and clamped so adjacent segments do not overlap.

**Forced alignment (optional, off by default).** A super admin can list languages under **Settings → Speaker Identification → Speaker Engine → Word timing**. For a transcript in a listed language, the engine runs a wav2vec2 CTC model over each segment on the device and replaces the model's word times, keeping any chunk it cannot align on the model's own times. The file's **Processing** section records which method timed the words. When you edit a segment's text, its words are re-aligned in the same way; if they cannot be, the segment says that its word timings were not recomputed.

## Audio preprocessing

The engine decodes the media in a sandboxed FFmpeg child process to 16 kHz, mono PCM before transcription. Multi-channel
audio is mixed down to mono, and a chosen audio track is used when the file has several. No noise
reduction or volume normalization is applied; the audio is transcribed as recorded.

## Other local models

The full list of local models, with download state, licence and recommended picks, is in [Local transcription models](./local-transcription-models.md). Beyond `large-v3-turbo` (default) and `large-v3` (translation, maximum accuracy), the ones people choose between are `small` and `medium` for CPU or low-VRAM systems and **CrisperWhisper**.

CrisperWhisper is tuned for verbatim transcription: it preserves disfluencies and word-level timing precision rather than smoothing them out, which is useful for captioning or other work that needs tight word timing. Its words are timed the way its authors time them, not with the settings the other Whisper models share. It is offered for English and German, the languages its model card lists, does not support translation, and is published for non-commercial use (the download asks you to acknowledge its licence, and it is listed on self-hosted deployments only). Select it under Settings → Transcription → Model library (super admin).

:::info[Low-VRAM GPUs, CPU and macOS]
There is no hybrid mode. A card too small for Whisper is refused for transcription with the reason (see [Hardware requirements](../installation/hardware-requirements.md)); with no GPU at all, the engine runs Whisper on the CPU. The smaller multilingual Whisper models (tiny, base and small) make CPU transcription quicker at some cost in accuracy (see [the Whisper models](./whisper-models.md#the-whisper-models)).

On macOS (Apple Silicon), Docker Desktop has no Metal/GPU passthrough. The image that runs natively there is the lite image, which has no local Whisper and no local speaker detection: it transcribes and detects speakers with cloud providers (see [Deployment Variants](../installation/deployment-variants.md)).
:::

Cloud providers, formats and limits: see [Cloud transcription providers](./cloud-asr-providers.md).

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

Improve transcription accuracy for domain-specific terminology by adding custom vocabulary terms. These are passed to the engine's decode as hotwords (local transcription) and keyword boosting for cloud ASR providers that support it (Deepgram, AssemblyAI, Speechmatics).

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

Exports are covered in [Document export](../user-guide/exporting-transcripts.md#document-export-word-and-pdf) and
[Uploading Files: Export Options](../user-guide/exporting-transcripts.md#export-options). Everything in the
interface is also available through the REST API.


## Cloud speech-to-text providers

Instead of the local engine you can transcribe with a cloud provider. Which providers exist, what they return and how speakers are assigned is on [Cloud transcription providers](./cloud-asr-providers.md). Setup per provider: [API-key providers](./cloud-asr-setup-api-key.md) (Deepgram, AssemblyAI, Speechmatics, Gladia, pyannote.ai), [OpenAI](./cloud-asr-setup-openai.md), [Google, Azure and AWS](./cloud-asr-setup-platforms.md). Lite mode, custom vocabulary and testing a provider: [Cloud ASR testing](./cloud-asr-testing.md).
