---
title: "Welcome to OpenTranscribe"
sidebar_label: "Introduction"
---

OpenTranscribe is a self-hosted platform that turns audio and video files into searchable, analyzable text, with speaker identification, AI summaries and chat across your whole library. It is open source (AGPL-3.0), and with local transcription everything runs on your own infrastructure. Audio is sent to a cloud provider only if you choose one.

## What it does

- **Transcription**: the Rust engine runs Whisper (default `large-v3-turbo`) and NVIDIA Parakeet natively, with word-level timestamps in 100+ languages, tens of times faster than realtime on an NVIDIA GPU. Audio (MP3, WAV, FLAC, M4A) and video (MP4, MOV, AVI, MKV) are supported, as are URLs. Cloud providers are optional alternatives. See [Transcription](../features/transcription.md).
- **Live transcription**: speak into a microphone and read the text as it arrives, with live speaker labels; the recording is then re-processed into a full transcript. See [Live transcription](../user-guide/live-transcription.md).
- **Playback**: video a browser cannot play is converted while you watch, and the transcript follows playback. See [Playing media](../user-guide/playing-media.md).
- **Speakers**: automatic speaker detection of any number of speakers on this server, by your cloud provider, or by the pyannote.ai cloud service, with boundary correction. Voiceprints recognise the same person across recordings, and global speaker profiles persist. LLM speaker suggestions are never applied automatically; you confirm them. See [Speaker Diarization](../features/speaker-diarization.md).
- **AI summaries and chat**: BLUF-format summaries with custom prompts, and AI Chat that answers questions across your library with citations that jump to the exact moment. You bring the model: local (vLLM, Ollama, any OpenAI-compatible endpoint) or hosted, with a different connection for each task, and everything else works without one. See [Bring your own model](../features/bring-your-own-model.md), [LLM Integration](../features/llm-integration.md) and [RAG Chat](../features/rag-chat.md).
- **Import**: add an existing SRT, WebVTT, SBV or OpenTranscribe JSON transcript as a searchable file. See [Transcript import](../features/transcript-import.md).
- **Search**: keyword and semantic search through OpenSearch, with filters for speaker, date, tags and duration; collections; waveform view with click-to-seek.
- **Automated ingestion**: [Watch Sources](../user-guide/watch-sources.md#watch-sources-auto-import) import new recordings from local folders, S3 or SMB.
- **Privacy**: [content redaction](../features/content-redaction.md) of PII, profanity and toxic language, and [privacy controls](../features/privacy-controls.md).
- **Security**: local, LDAP/AD, OpenID Connect, SAML 2.0, PKI/X.509 and trusted-header sign-in (all can run together), TOTP multi-factor authentication, password policies, account lockout and structured audit logging. See [Authentication](../authentication/overview.md).
- **Interface**: light and dark mode, 12 languages (Arabic is right-to-left), grid and list views, and an installable Progressive Web App.

## Choosing a variant

The **full** image transcribes and detects speakers on this server, on an NVIDIA GPU or, slower, on the CPU. The **lite** image needs no GPU and uses cloud providers only. See [Deployment Variants](../installation/deployment-variants.md).

## Use cases

Meeting and interview transcripts, podcast show notes, lecture and research analysis, depositions and other legal work, support-call review, and subtitles from video.

## Architecture overview

```text
┌─────────────┐     ┌──────────────┐     ┌─────────────┐
│  Frontend   │────▶│   Backend    │────▶│   Workers   │
│   (Svelte)  │     │  (FastAPI)   │     │  (Celery)   │
└─────────────┘     └──────────────┘     └─────────────┘
                            │                    │
                            ▼                    ▼
                    ┌──────────────┐     ┌─────────────┐
                    │  PostgreSQL  │     │  ot-engine  │
                    │ Object store │     │ (Whisper,   │
                    │ OpenSearch   │     │ speakers)   │
                    └──────────────┘     └─────────────┘
```

Hardware needs depend on the variant; see [Hardware Requirements](../installation/hardware-requirements.md).

## Next steps

Follow the [Quick Start](./quick-start.md) to install OpenTranscribe, then [Your First Transcription](./first-transcription.md).

- [Installation Guide](../installation/docker-compose.md)
- [Deployment Variants](../installation/deployment-variants.md)
- [Configuration](../configuration/environment-variables.md)
- [Authentication](../authentication/overview.md)
