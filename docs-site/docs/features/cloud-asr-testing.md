---
title: "Cloud ASR: vocabulary, lite mode and testing a provider"
description: "Custom vocabulary support per transcription provider, lite (cloud-only) mode, testing a provider connection through the UI or API, test audio and a capability quick reference."
---
![Settings > Transcription > Cloud providers: Cloud ASR provider list (none configured)](/img/screenshots/settings/settings-cloud-asr-providers.png)

Part of [Cloud transcription providers](./cloud-asr-providers.md). Provider setup is on [API-key providers](./cloud-asr-setup-api-key.md), [OpenAI](./cloud-asr-setup-openai.md) and [Google, Azure and AWS](./cloud-asr-setup-platforms.md).

## Lite mode (cloud only)

```bash
# .env
DEPLOYMENT_MODE=lite          # no local transcription, cloud providers only
ASR_PROVIDER=deepgram         # a cloud provider as the default
```

The lite image has no local transcription and no local speaker detection, so it runs on CPU-only hardware. There is no local fallback if the cloud provider fails, and speakers depend on the provider (or on pyannote.ai). `./opentranscribe.sh` writes `DEPLOYMENT_MODE=lite` for `--lite`. What each image can do is in [Deployment Variants](../installation/deployment-variants.md).

## Custom vocabulary

Settings > Transcription > Provider and Model > Edit Config > Custom Vocabulary takes comma-separated terms, stored in that provider's configuration and sent with each job.

| Provider | Feature | Limit |
|----------|---------|-------|
| Local | Whisper `initial_prompt` hint | Free text |
| Deepgram | Keywords | 100 per request |
| AssemblyAI | `word_boost` | None stated |
| AWS | Custom vocabulary | 256 terms |
| Speechmatics | `additional_vocab` | None stated |
| Gladia | `custom_vocabulary` | None stated |
| OpenAI, Google, Azure, pyannote.ai | Not supported | |

## Testing a provider

In the UI: add the configuration under Settings > Transcription > Provider and Model, click Test Connection, make it the active configuration, then upload a short file and check the segments and speakers.

Against the API (dev stack running through `./opentr.sh start dev`):

```bash
curl -X POST http://localhost:5174/api/asr-settings/test \
  -H "Content-Type: application/json" -H "Authorization: Bearer <jwt>" \
  -d '{"provider": "deepgram", "api_key": "dg_xxxx"}'
# {"success": true, "message": "Deepgram connection successful", "response_time_ms": 342.1}

curl http://localhost:5174/api/asr-settings/providers      # the catalog
curl http://localhost:5174/api/asr-settings/status -H "Authorization: Bearer <jwt>"
```

Provider code is covered by the backend unit tests (`backend/tests/unit/`), with SDK calls mocked and no keys needed.

## Test audio

Use short clips (5 to 15 seconds) to keep cost and turnaround low.

| Clip | Why |
|------|-----|
| One speaker, clear English | Baseline every provider should handle |
| Two speakers in conversation | Tests speaker detection (skip OpenAI `whisper-1`) |
| Non-English speech | Tests language detection |
| Noisy background | Tests robustness |

Free sources: [LibriSpeech test-clean](https://www.openslr.org/12/) and [AMI Corpus samples](https://groups.inf.ed.ac.uk/ami/corpus/), or a clip recorded on a phone. OpenAI rejects files over 25 MB, and AWS needs its S3 bucket to exist.

## Capability quick reference

| Provider | Speakers | Translation | Vocabulary | Region needed | Authentication |
|----------|:--------:|:-----------:|:----------:|:-------------:|----------------|
| Deepgram | Yes | No | Yes | No | API key |
| AssemblyAI | Yes | No | Yes | No | API key |
| OpenAI | Diarize model only | `whisper-1` | No | No | API key |
| Google | Yes | No | No | No | Service account JSON |
| Azure | Yes | No | No | Yes | Key and region |
| AWS | Yes | No | Yes | Yes | IAM role or access keys |
| Speechmatics | Yes | No | Yes | No | API key |
| Gladia | Yes | No | Yes | No | API key |
| pyannote.ai | Yes | No | No | No | API key |

Whatever the provider labels its speakers (`A`, `S1`, `Guest-1`, `spk_0`), the app maps them to `SPEAKER_00`, `SPEAKER_01` and so on.
