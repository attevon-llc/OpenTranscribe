---
title: "Cloud ASR setup: API-key providers"
description: "Set up Deepgram, AssemblyAI, Speechmatics, Gladia and pyannote.ai as cloud transcription providers: keys, environment variables, models, limits and common errors."
---
![Settings > Transcription > Cloud providers: Cloud ASR provider list (none configured)](/img/screenshots/settings/settings-cloud-asr-providers.png)

Part of [Cloud transcription providers](./cloud-asr-providers.md). These five providers authenticate with one API key. The platform providers are on [Cloud ASR setup: Google, Azure and AWS](./cloud-asr-setup-platforms.md), OpenAI on [Cloud ASR setup: OpenAI](./cloud-asr-setup-openai.md).

Every provider is configured per user in Settings > Transcription > Cloud providers (Add Config, paste the key, pick a model, Test Connection). The environment variables below are only the server-wide fallback, listed in `.env.example`. Which models return speakers and timestamps is in the [generated provider table](../installation/deployment-variants.md#which-cloud-providers-return-speakers); prices and languages below come from the same catalog (`backend/app/services/asr/catalog.py`).

## Deepgram

| Item | Value |
|------|-------|
| Provider ID | `deepgram` |
| Console | https://console.deepgram.com |
| Status | Tested |
| Speakers, vocabulary | Yes, yes (keywords) |
| Translation | No |

```bash
ASR_PROVIDER=deepgram
DEEPGRAM_API_KEY=dg_xxxxxxxxxxxxxxxx
DEEPGRAM_MODEL=nova-3          # or nova-3-medical, nova-2
```

| Model | Languages | Price per minute | Notes |
|-------|-----------|------------------|-------|
| `nova-3` | 36 | $0.0043 | Default, best accuracy |
| `nova-3-medical` | English | $0.0043 | Medical terminology |
| `nova-2` | 36 | $0.0043 | Legacy |

Deepgram's own utterance speaker labels are mapped to `SPEAKER_XX`. A language of `auto` sends no language and lets Deepgram detect it. It may find fewer speakers than local detection on crowded recordings.

| Error | Cause and fix |
|-------|---------------|
| `401 Unauthorized` | Invalid or expired key; regenerate it in the Deepgram console |
| Empty transcript | Unsupported audio format; convert to WAV or MP3 |

## AssemblyAI

| Item | Value |
|------|-------|
| Provider ID | `assemblyai` |
| Console | https://www.assemblyai.com/dashboard |
| Status | Tested |
| Speakers, vocabulary | Yes, yes (`word_boost`) |
| Translation | No |

```bash
ASR_PROVIDER=assemblyai
ASSEMBLYAI_API_KEY=aai_xxxxxxxxxxxxxxxx
ASSEMBLYAI_MODEL=universal      # or universal-multilingual
```

| Model | Languages | Price per minute | Notes |
|-------|-----------|------------------|-------|
| `universal` | 6 (English, Spanish, Portuguese, French, German, Italian) | $0.0045 | Default, shown as Universal-3 Pro |
| `universal-multilingual` | 99 | $0.0045 | Automatic language detection, shown as Universal-2 |

The model is sent as a `speech_models` list, and the API accepts only `universal-3-pro` and `universal-2`.

| Error | Cause and fix |
|-------|---------------|
| `401 Unauthorized` | Bad key; check it in the AssemblyAI dashboard |
| `402 Payment Required` | Free allowance used up; add a payment method |

## Speechmatics

| Item | Value |
|------|-------|
| Provider ID | `speechmatics` |
| Console | https://portal.speechmatics.com |
| Status | Tested |
| Speakers, vocabulary | Yes (speaker, channel or none), yes |
| Translation | No |

```bash
ASR_PROVIDER=speechmatics
SPEECHMATICS_API_KEY=xxxxxxxxxxxxxxxx
SPEECHMATICS_MODEL=standard
```

One model, `standard`: 55 languages, $0.004 per minute, every feature included. It uses the batch API and polls for the job, with a hard cap of two hours.

| Error | Cause and fix |
|-------|---------------|
| `401 Unauthorized` | Invalid key; regenerate it in the portal |
| Job timeout | Very long audio; split the recording |

## Gladia

| Item | Value |
|------|-------|
| Provider ID | `gladia` |
| Console | https://app.gladia.io |
| Status | Tested |
| Speakers, vocabulary | Yes, yes |
| Translation | No |

```bash
ASR_PROVIDER=gladia
GLADIA_API_KEY=xxxxxxxxxxxxxxxx
GLADIA_MODEL=standard
# GLADIA_API_BASE_URL=   # empty means https://api.gladia.io; for a stand-in server in testing
```

One model, `standard`: 100 languages, $0.010 per minute. The key goes in the `x-gladia-key` header and the provider calls the REST API v2 directly. A custom base URL pointing at a private network needs `ASR_ALLOW_PRIVATE_ENDPOINTS=true`.

| Error | Cause and fix |
|-------|---------------|
| `401` on the connection test | Invalid key; regenerate it in the Gladia console |
| Polling timeout | Long audio is processed asynchronously; retry later |

## pyannote.ai

| Item | Value |
|------|-------|
| Provider ID | `pyannote` |
| Console | https://dashboard.pyannote.ai |
| Status | Tested |
| Speakers, vocabulary | Yes (premium, bundled), no |
| Translation | No |

```bash
ASR_PROVIDER=pyannote
PYANNOTE_API_KEY=xxxxxxxxxxxxxxxx
PYANNOTE_MODEL=parakeet          # or whisper-large-v3-turbo
```

| Model | Languages | Price per minute | Notes |
|-------|-----------|------------------|-------|
| `parakeet` | 100 | $0.027 | NVIDIA Parakeet plus premium speaker detection |
| `whisper-large-v3-turbo` | 100 | $0.027 | Whisper plus premium speaker detection |

The same key also works as the cloud speaker detector for a text-only model (Settings > Speaker Identification > Speaker detection). The provider waits at most 300 seconds for a job, far less than other providers, so very long files can fail here first.

| Error | Cause and fix |
|-------|---------------|
| `401 Invalid API key` | Bad token; regenerate it at dashboard.pyannote.ai |
| Timed out after 300 seconds | Long file; use another provider or split it |
