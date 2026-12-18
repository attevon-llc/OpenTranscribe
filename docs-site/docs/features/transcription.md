---
---

# Transcription Engine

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

Choose the right Whisper model for your use case (with the engine setting **Auto**, Parakeet takes the languages it covers; see [Local transcription models](./local-transcription-models.md#choose-the-asr-engine)):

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

## Next Steps

- [GPU Setup](../installation/gpu-setup.md) - Enable GPU acceleration
- [First Transcription](../getting-started/first-transcription.md) - Try it out
- [Speaker Diarization](./speaker-diarization.md) - Add speaker detection

## Cloud speech-to-text providers: setup and checks

### Deployment Mode: API-Lite (`DEPLOYMENT_MODE=lite`)

OpenTranscribe v0.4.0 introduces a lightweight deployment mode that removes the GPU worker entirely and routes all transcription through cloud ASR providers.

```bash
# .env
DEPLOYMENT_MODE=lite          # Disables GPU worker, enables cloud-only mode
ASR_PROVIDER=deepgram         # Required: set a cloud provider as default
```

**How it differs from full mode:**

| Aspect | `full` (default) | `lite` |
|--------|-----------------|--------|
| GPU worker | Required | Not started |
| Local (GPU) ASR | Yes | No |
| Cloud ASR | Optional | Required |
| PyAnnote diarization | Yes | Depends on provider |
| WhisperX models | Downloaded | Not downloaded |
| Min RAM for transcription | ~6GB VRAM | 0 (host RAM only) |
| Docker image size | ~12GB | ~3GB |

**Use cases for `lite` mode:**
- Deploying on CPU-only servers without GPU hardware
- Cost-optimized cloud deployments where GPU instances are too expensive
- Edge deployments with limited resources
- Development/testing without a GPU

**Limitations of `lite` mode:**
- No local fallback if cloud provider fails
- Speaker diarization depends entirely on the chosen provider's capabilities
- Translation to English requires a provider that supports it (only `whisper-1` via OpenAI)
- pyannote.ai provider (`transcribe()`) is not yet implemented (Phase A stub)

### Custom Vocabulary

Several providers support custom vocabulary to improve accuracy for domain-specific terms, proper nouns, and jargon.

| Provider | Feature Name | Max Terms | Format |
|----------|-------------|-----------|--------|
| Local | `initial_prompt` | Unlimited | Free-text hint to Whisper |
| Deepgram | Keywords | 100 per request | List of strings with optional weight |
| AssemblyAI | `word_boost` | Unlimited | List of strings |
| AWS | Custom Vocabulary | 256 terms | S3-uploaded vocab file |
| Speechmatics | `additional_vocab` | Unlimited | List of strings |
| Gladia | `custom_vocabulary` | Unlimited | List of strings |
| OpenAI | No vocabulary support | — | — |
| Google | No vocabulary support | — | — |
| Azure | No vocabulary support | — | — |
| pyannote.ai | No vocabulary support | — | Phase A stub only |

**Configuration via Settings UI:** Settings → Transcription → Provider & Model → Edit Config → Custom Vocabulary field accepts comma-separated terms, stored per-provider config in the database.

**Custom vocabulary is passed to the provider at transcription time.** The local provider passes vocabulary as an `initial_prompt` to Whisper (e.g., `"Vocabulary: PyAnnote, WhisperX, CTranslate2"`), which biases the model toward those spellings.

---

### Local Provider

No keys, no network. Requires a CUDA-capable GPU.

| Item | Value |
|------|-------|
| Provider ID | `local` |
| Default model | `large-v3-turbo` |
| Diarization | Yes (PyAnnote) |
| Translation | `large-v3` and `large-v2` only (`large-v3-turbo` cannot translate) |
| Vocabulary | Yes |

**.env configuration:**
```bash
ASR_PROVIDER=local          # default
WHISPER_MODEL=large-v3-turbo
```

**Quick validation:**
```bash
# Check GPU is visible inside the container
docker exec opentranscribe-celery-worker nvidia-smi

# Upload any short audio file via the UI -- should process without errors
```

---

### Deepgram

| Item | Value |
|------|-------|
| Provider ID | `deepgram` |
| Console | https://console.deepgram.com |
| Key format | `dg_*` |
| Default model | `nova-3` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes (up to 100 keywords) |
| SDK | `deepgram-sdk>=3.0.0` |

**.env variables:**
```bash
ASR_PROVIDER=deepgram
DEEPGRAM_API_KEY=dg_xxxxxxxxxxxxxxxx
DEEPGRAM_MODEL=nova-3          # or nova-3-medical, nova-2
```

**UI configuration:** Settings > Transcription > Provider & Model > Add Config > Deepgram > paste API key > select model > Test Connection.

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `nova-3` | 36 | $0.0043 | Default, best accuracy |
| `nova-3-medical` | 1 (English) | $0.0043 | Medical terminology |
| `nova-2` | 36 | $0.0043 | Legacy |

**Expected behavior:**
- `validate_connection()` calls `client.manage.v("1").get_projects()` -- succeeds if the key has any project access.
- Diarization uses Deepgram's native utterance-based speaker labels (0-indexed integers normalized to `SPEAKER_XX`).
- `language: "auto"` sends `language=None` to Deepgram for auto-detection.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Invalid or expired key | Regenerate key in Deepgram console |
| `deepgram-sdk not installed` | Missing SDK in container | Included in full image; check `DEPLOYMENT_MODE` |
| Empty transcript | Audio format not supported | Convert to WAV/MP3 first |

**Free tier:** $200 credit on signup.

---

### AssemblyAI

| Item | Value |
|------|-------|
| Provider ID | `assemblyai` |
| Console | https://www.assemblyai.com/dashboard |
| Key format | Starts with `aai_` (some legacy keys don't) |
| Default model | `universal` |
| Diarization | Yes (all models) |
| Translation | No |
| Vocabulary | Yes (`word_boost`) |
| SDK | `assemblyai>=0.30.0` |

**.env variables:**
```bash
ASR_PROVIDER=assemblyai
ASSEMBLYAI_API_KEY=aai_xxxxxxxxxxxxxxxx
ASSEMBLYAI_MODEL=universal      # or universal-multilingual, slam-1, nano
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `universal` | 1 (English) | $0.0025 | Default |
| `universal-multilingual` | 99 | $0.0045 | Auto language detection |
| `slam-1` | 1 (English) | $0.0062 | Highest accuracy |
| `nano` | 1 (English) | $0.0020 | Budget-friendly |

**Expected behavior:**
- `validate_connection()` does a lightweight `GET /v2/transcript?limit=1` with the API key in the `authorization` header.
- Speaker labels are single letters (`"A"`, `"B"`, ...) normalized to `SPEAKER_00`, `SPEAKER_01`, etc.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Bad API key | Check key in AssemblyAI dashboard |
| `402 Payment Required` | Exhausted free tier | Add payment method |
| Timeout on long files | Large audio + `slam-1` | Use `universal` for faster turnaround |

**Free tier:** Available (limited hours/month).

---

### OpenAI

| Item | Value |
|------|-------|
| Provider ID | `openai` |
| Console | https://platform.openai.com/api-keys |
| Key format | `sk-*` |
| Default model | `gpt-4o-transcribe` |
| Diarization | No (neither model supports it) |
| Translation | `whisper-1` only |
| Vocabulary | No |
| File limit | **25 MB maximum** |
| SDK | `openai>=1.0.0` |

**.env variables:**
```bash
ASR_PROVIDER=openai
OPENAI_API_KEY=sk-xxxxxxxxxxxxxxxx    # shared with LLM provider if also using OpenAI
OPENAI_ASR_MODEL=gpt-4o-transcribe   # or whisper-1
```

**Models:**

| Model | Languages | Price/min | Translation | Notes |
|-------|-----------|-----------|-------------|-------|
| `gpt-4o-transcribe` | — | $0.006 | No | Higher accuracy, default |
| `whisper-1` | 99 | $0.006 | Yes | Supports translate to English |

**Expected behavior:**
- `validate_connection()` calls `client.models.list()` to verify the API key.
- No diarization at all. If diarization is needed, use a different provider.
- Files over 25 MB are rejected before upload.
- `whisper-1` returns `avg_logprob` per segment, converted to confidence via `exp()`.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `413 / file too large` | Audio exceeds 25 MB | Compress audio or use a different provider |
| `401 invalid_api_key` | Bad or revoked key | Regenerate at platform.openai.com |
| `429 rate_limit_exceeded` | Too many concurrent requests | Wait and retry, or upgrade plan |
| No speaker labels | Expected behavior | OpenAI does not support diarization |

**Free tier:** None (pay-as-you-go). New accounts may have usage limits.

---

### Google Cloud Speech

| Item | Value |
|------|-------|
| Provider ID | `google` |
| Console | https://console.cloud.google.com/speech |
| Authentication | Service account JSON (not API key) |
| Default model | `chirp-3` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | No |
| SDK | `google-cloud-speech>=2.24.0` |

**.env variables:**
```bash
ASR_PROVIDER=google
GOOGLE_CLOUD_CREDENTIALS=/path/to/service-account.json
GOOGLE_ASR_MODEL=chirp-3        # or long, short
```

**Setup steps:**
1. Create a GCP project at https://console.cloud.google.com
2. Enable the Speech-to-Text API
3. Create a service account with the "Cloud Speech Client" role
4. Download the JSON key file
5. Mount/copy the JSON file into the backend container
6. Set `GOOGLE_CLOUD_CREDENTIALS` to the path inside the container (or pass via UI config)

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `chirp-3` | 100+ | $0.024 | Default, best multilingual |
| `long` | 100+ | $0.024 | Optimized for long recordings |
| `short` | 100+ | $0.024 | Optimized for short clips |

**Expected behavior:**
- `validate_connection()` instantiates a `SpeechClient` -- succeeds if `GOOGLE_APPLICATION_CREDENTIALS` is valid.
- Speaker tags are 1-indexed integers from Google (1, 2, 3...) converted to 0-indexed `SPEAKER_XX` labels.
- `language: "auto"` defaults to `"en-US"` (Google requires an explicit language code).
- Uses `long_running_recognize` with a 1-hour timeout.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `DefaultCredentialsError` | No credentials file found | Set `GOOGLE_CLOUD_CREDENTIALS` or `GOOGLE_APPLICATION_CREDENTIALS` |
| `403 permission denied` | Service account lacks Speech API role | Add "Cloud Speech Client" role in IAM |
| `400 invalid encoding` | Audio format mismatch | Google expects LINEAR16; provider handles conversion |

**Free tier:** $300 credit on signup (90 days).

---

### Azure Speech

| Item | Value |
|------|-------|
| Provider ID | `azure` |
| Console | https://portal.azure.com/#view/Microsoft_Azure_ProjectOxford/CognitiveServicesHub/~/SpeechServices |
| Key format | 32-character hex string |
| Region | **Required** (27 supported regions) |
| Default model | `whisper` |
| Diarization | Yes (via `ConversationTranscriber`) |
| Translation | No |
| Vocabulary | No |
| SDK | `azure-cognitiveservices-speech>=1.35.0` |

**.env variables:**
```bash
ASR_PROVIDER=azure
AZURE_SPEECH_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
AZURE_SPEECH_REGION=eastus       # must match your resource's region
AZURE_ASR_MODEL=whisper          # or standard
```

**Supported regions:**
`westus`, `westus2`, `eastus`, `eastus2`, `centralus`, `northcentralus`, `southcentralus`, `westeurope`, `northeurope`, `uksouth`, `ukwest`, `francecentral`, `germanywestcentral`, `switzerlandnorth`, `australiaeast`, `australiasoutheast`, `southeastasia`, `eastasia`, `japaneast`, `japanwest`, `koreacentral`, `koreasouth`, `canadacentral`, `canadaeast`, `brazilsouth`, `southafricanorth`, `uaenorth`

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `whisper` | 99 | $0.017 | Default, Whisper via Azure |
| `standard` | 100+ | $0.017 | Azure's own model |

**Expected behavior:**
- `validate_connection()` constructs a `SpeechConfig` object (lightweight, no audio processing).
- Diarization uses `ConversationTranscriber` (the only Azure SDK class with speaker IDs). Speaker labels are `"Guest-1"`, `"Guest-2"`, etc., normalized to `SPEAKER_00`, `SPEAKER_01`.
- Non-diarization path uses `SpeechRecognizer` with continuous recognition.
- Timestamps are in 100-nanosecond ticks, converted to seconds internally.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 PermissionDenied` | Invalid key or wrong region | Verify key+region match your Azure resource |
| `CancellationReason.Error` | Network issue or unsupported format | Check Azure Speech service health; verify audio format |
| Region validation error | Typo or unsupported region | Use one of the 27 regions listed above |

**Free tier:** $200 Azure credit on signup; Speech Services has a free tier of 5 hours/month.

---

### Amazon Transcribe (AWS)

| Item | Value |
|------|-------|
| Provider ID | `aws` |
| Console | https://console.aws.amazon.com/transcribe |
| Authentication | IAM role (preferred) or access key + secret |
| Region | **Required** (23 supported regions) |
| Default model | `standard` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes (custom vocabulary) |
| SDK | `boto3>=1.26.0` |

**.env variables:**
```bash
ASR_PROVIDER=aws
AWS_REGION=us-east-1

# Option A: IAM role (leave blank -- uses instance profile / task role)
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=

# Option B: Explicit credentials
AWS_ACCESS_KEY_ID=AKIAxxxxxxxxxxxxxxxx
AWS_SECRET_ACCESS_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

AWS_ASR_MODEL=standard           # or medical
AWS_TRANSCRIBE_BUCKET=my-transcribe-bucket  # REQUIRED, no default: a private bucket you own
```

**Supported regions:**
`us-east-1`, `us-east-2`, `us-west-1`, `us-west-2`, `ca-central-1`, `ca-west-1`, `eu-west-1`, `eu-west-2`, `eu-west-3`, `eu-central-1`, `eu-north-1`, `eu-south-1`, `ap-southeast-1`, `ap-southeast-2`, `ap-southeast-3`, `ap-northeast-1`, `ap-northeast-2`, `ap-northeast-3`, `ap-south-1`, `ap-east-1`, `sa-east-1`, `me-south-1`, `af-south-1`

**Models:**

| Model | Price/min | Notes |
|-------|-----------|-------|
| `standard` | $0.024 | Default, general purpose |
| `medical` | $0.075 | HIPAA-eligible, medical vocabulary |

**Expected behavior:**
- `validate_connection()` calls `list_transcription_jobs(MaxResults=1)` to verify credentials and region.
- Audio is uploaded to a temporary S3 bucket, transcribed, and cleaned up after completion (even on failure).
- Speaker labels use `"spk_0"`, `"spk_1"`, etc. (0-indexed), normalized to `SPEAKER_XX`.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `AccessDeniedException` | IAM policy missing `transcribe:*` permissions | Attach `AmazonTranscribeFullAccess` policy |
| `NoSuchBucket` | S3 bucket doesn't exist or wrong region | Create bucket in the same region as `AWS_REGION` |
| `InvalidClientTokenId` | Bad access key | Verify credentials in IAM console |
| Region validation error | Unsupported region string | Use one of the 23 regions listed above |

**Free tier:** 60 minutes/month for the first 12 months.

---

### Speechmatics

| Item | Value |
|------|-------|
| Provider ID | `speechmatics` |
| Console | https://portal.speechmatics.com |
| Key format | Bearer token |
| Default model | `standard` |
| Diarization | Yes (3 modes: speaker / channel / none) |
| Translation | No |
| Vocabulary | Yes |
| SDK | `speechmatics-python>=1.11.0` |

**.env variables:**
```bash
ASR_PROVIDER=speechmatics
SPEECHMATICS_API_KEY=xxxxxxxxxxxxxxxx
SPEECHMATICS_MODEL=standard
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `standard` | 55+ | $0.004 | Only model; all features included |

**Expected behavior:**
- `validate_connection()` calls `GET /v2/jobs?limit=1` with the Bearer token.
- Speaker labels use `"S1"`, `"S2"`, etc. (1-indexed), normalized to `SPEAKER_00`, `SPEAKER_01`.
- Batch API with polling (10s intervals, 2-hour hard cap).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Invalid API key | Regenerate key in Speechmatics portal |
| `speechmatics-python not installed` | Missing SDK | Included in full image |
| Job timeout | Very long audio + slow processing | Increase timeout or split audio |

**Free tier:** Free trial available.

---

### Gladia

| Item | Value |
|------|-------|
| Provider ID | `gladia` |
| Console | https://app.gladia.io |
| Key format | Passed via `x-gladia-key` header |
| Default model | `standard` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes |
| SDK | None (REST API via `requests`) |

**.env variables:**
```bash
ASR_PROVIDER=gladia
GLADIA_API_KEY=xxxxxxxxxxxxxxxx
GLADIA_MODEL=standard
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `standard` | 100+ | $0.010 | All features bundled |

**Expected behavior:**
- `validate_connection()` calls `GET /v2/live` with the API key header.
- Speaker labels use `"speaker_0"`, `"speaker_1"`, etc. (0-indexed), normalized to `SPEAKER_XX`.
- Uses Gladia REST API v2 directly (no dedicated Python SDK required).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401` from `/v2/live` | Invalid API key | Regenerate key at app.gladia.io |
| `requests not installed` | Missing dependency | Should be pre-installed; check container |
| Polling timeout | Long audio, slow processing | Audio is processed asynchronously; wait for webhook/poll |

**Free tier:** Available.

---

### pyannote.ai

| Item | Value |
|------|-------|
| Provider ID | `pyannote` |
| Console | https://dashboard.pyannote.ai |
| Key format | Bearer token |
| Default model | `parakeet` |
| Diarization | Yes (premium, bundled) |
| Translation | No |
| Vocabulary | No |
| Status | **Phase A** -- `validate_connection()` only; `transcribe()` raises `NotImplementedError` |

**.env variables:**
```bash
# Not yet in .env.example (Phase A stub)
PYANNOTE_API_KEY=xxxxxxxxxxxxxxxx
PYANNOTE_MODEL=parakeet          # or whisper-large-v3-turbo
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `parakeet` | 100 | $0.027 | NVIDIA Parakeet + premium diarization |
| `whisper-large-v3-turbo` | 100 | $0.027 | OpenAI Whisper + premium diarization |

**Expected behavior:**
- `validate_connection()` calls `GET /v1/info` with the Bearer token. Returns success on HTTP 200, auth error on 401.
- `transcribe()` currently raises `NotImplementedError` (Phase B pending).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Invalid API key` | Bad token | Regenerate at dashboard.pyannote.ai |
| `httpx not installed` | Missing dependency | Should be pre-installed; check container |
| `NotImplementedError` | Transcription not yet implemented | Expected in Phase A; use another provider for actual transcription |

**Free tier:** Contact pyannote.ai for pricing.

---

### Running the Test Suite

#### Unit tests (no API keys needed)

The ASR provider code is testable via mocked SDK calls. Currently there are no dedicated ASR provider unit tests. To run the existing test suite:

```bash
source backend/venv/bin/activate

# All backend tests
pytest backend/tests/ -v

# Unit tests only
pytest backend/tests/unit/ -v

# Sharing tests (includes ASR config sharing)
pytest backend/tests/api/endpoints/test_sharing.py -v
```

#### Connection test via API (requires running dev environment)

```bash
# Start dev environment
./opentr.sh start dev

# Test a provider connection (replace with real key)
curl -X POST http://localhost:5174/api/asr-settings/test \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <your-jwt-token>" \
  -d '{"provider": "deepgram", "api_key": "dg_xxxx"}'

# Response:
# {"success": true, "message": "Deepgram connection successful", "response_time_ms": 342.1}
```

#### End-to-end transcription test

1. Configure a cloud provider in Settings → Transcription → Provider & Model
2. Click "Test Connection" to verify credentials
3. Set the config as active
4. Upload a short audio file
5. Verify the transcript appears with expected segments/speakers

#### Provider catalog API (no auth needed for catalog, auth needed for configs)

```bash
# List all providers and their models
curl http://localhost:5174/api/asr-settings/providers

# Check current ASR status for authenticated user
curl http://localhost:5174/api/asr-settings/status \
  -H "Authorization: Bearer <your-jwt-token>"
```

---

### Test Audio Recommendations

For quick validation of cloud providers, use short clips (5-15 seconds) to minimize cost and turnaround time.

| Clip Type | Duration | Why |
|-----------|----------|-----|
| Single speaker, clear English | ~10s | Baseline -- every provider should handle this |
| Two speakers, conversation | ~15s | Tests diarization (skip for OpenAI) |
| Non-English speech | ~10s | Tests language detection / multilingual models |
| Noisy background | ~10s | Tests robustness |

**Recommended free sources:**
- [LibriSpeech test-clean](https://www.openslr.org/12/) -- single speaker, clean English
- [AMI Corpus samples](https://groups.inf.ed.ac.uk/ami/corpus/) -- multi-speaker meetings
- Record a short clip with your phone (fastest approach for a quick smoke test)

**File format notes:**
- All providers accept WAV and MP3.
- OpenAI has a **25 MB file limit** -- use short clips or compressed formats.
- Google expects LINEAR16 encoding internally; the provider handles conversion.
- AWS uploads audio to S3 as an intermediate step; ensure the bucket exists.

---

### Quick Reference: Provider Capabilities

| Provider | Diarization | Translation | Vocabulary | Region Required | Auth Method |
|----------|:-----------:|:-----------:|:----------:|:---------------:|-------------|
| Local | Yes | Partial | Yes | No | None |
| Deepgram | Yes | No | Yes | No | API key |
| AssemblyAI | Yes | No | Yes | No | API key |
| OpenAI | No | `whisper-1` only | No | No | API key |
| Google | Yes | No | No | No | Service account JSON |
| Azure | Yes | No | No | Yes (27) | API key + region |
| AWS | Yes | No | Yes | Yes (23) | IAM role or access keys |
| Speechmatics | Yes | No | Yes | No | API key |
| Gladia | Yes | No | Yes | No | API key |
| pyannote.ai | Yes | No | No | No | API key |

| Provider | Speaker Label Format | Indexing | Normalization Example |
|----------|---------------------|----------|----------------------|
| Local | `SPEAKER_XX` (PyAnnote) | 0-indexed | `SPEAKER_00` (pass-through) |
| Deepgram | `"0"`, `"1"`, ... | 0-indexed | `"0"` -> `SPEAKER_00` |
| AssemblyAI | `"A"`, `"B"`, ... | 0-indexed | `"B"` -> `SPEAKER_01` |
| Google | `1`, `2`, ... (int tags) | 1-indexed | `2` -> `SPEAKER_01` |
| Azure | `"Guest-1"`, `"Guest-2"`, ... | 1-indexed | `"Guest-2"` -> `SPEAKER_01` |
| AWS | `"spk_0"`, `"spk_1"`, ... | 0-indexed | `"spk_1"` -> `SPEAKER_01` |
| Speechmatics | `"S1"`, `"S2"`, ... | 1-indexed | `"S1"` -> `SPEAKER_00` |
| Gladia | `"speaker_0"`, `"speaker_1"`, ... | 0-indexed | `"speaker_0"` -> `SPEAKER_00` |
