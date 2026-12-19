---
title: "Cloud ASR setup: OpenAI and compatible servers"
description: "Set up OpenAI (gpt-4o-transcribe, whisper-1) or your own OpenAI-compatible transcription endpoint: keys, models, the 25 MB limit, speakers and common errors."
---
![Settings > Transcription > Cloud providers: Cloud ASR provider list (none configured)](/img/screenshots/settings/settings-cloud-asr-providers.png)

Part of [Cloud transcription providers](./cloud-asr-providers.md). The other providers are on [Cloud ASR setup: API-key providers](./cloud-asr-setup-api-key.md) and [Cloud ASR setup: Google, Azure and AWS](./cloud-asr-setup-platforms.md).

## OpenAI

| Item | Value |
|------|-------|
| Provider ID | `openai` |
| Console | https://platform.openai.com/api-keys |
| Status | Experimental (not fully tested with live keys) |
| Vocabulary | No |
| File limit | 25 MB, checked before upload |

```bash
ASR_PROVIDER=openai
OPENAI_API_KEY=sk-xxxxxxxxxxxxxxxx    # shared with the LLM provider if you also use OpenAI
OPENAI_ASR_MODEL=gpt-4o-transcribe    # or gpt-4o-transcribe-diarize, whisper-1
```

| Model | Price per minute | Speakers | Timing | Translation |
|-------|------------------|----------|--------|-------------|
| `gpt-4o-transcribe` | $0.006 | No | None | No |
| `gpt-4o-transcribe-diarize` | $0.006 | Yes | Segment | No |
| `whisper-1` | $0.006 | No | Segment | Yes (to English) |

`gpt-4o-transcribe` returns text with no times, so no speaker detector can be applied to it: any speaker setting other than Off is refused before the file is queued. `whisper-1` is the only cloud model that translates to English, and it supports 99 languages.

| Error | Cause and fix |
|-------|---------------|
| `413` or file too large | Audio over 25 MB; compress it or use another provider |
| `401 invalid_api_key` | Bad or revoked key; regenerate it |
| `429 rate_limit_exceeded` | Too many concurrent requests; wait or raise the plan |
| No speaker labels | Expected for `gpt-4o-transcribe` and `whisper-1`; choose the diarize model or a speaker detector |

## OpenAI-compatible server

Provider ID `openai_compatible`, status Experimental. Point it at your own `/v1/audio/transcriptions` endpoint (a self-hosted Whisper server, for example). The base URL is required, the API key is optional, and the model name is whatever you type. The audio is sent to that server. What it returns depends entirely on the server, and the catalog assumes no speaker labels.

A private-network endpoint is refused unless the server has `ASR_ALLOW_PRIVATE_ENDPOINTS=true` (cloud-metadata addresses stay refused either way). The setting is in `.env.example`.
