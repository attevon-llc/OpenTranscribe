---
sidebar_position: 1
title: Introduction
---

# Welcome to OpenTranscribe

OpenTranscribe is a powerful, self-hosted AI-powered transcription and media analysis platform that turns your audio and video files into searchable, analyzable text with advanced features like speaker identification, AI summarization, and cross-media intelligence.

## What is OpenTranscribe?

OpenTranscribe combines state-of-the-art AI models with a modern web interface to provide:

- **High-accuracy transcription** using WhisperX with word-level timestamps
- **Automatic speaker identification** with voice fingerprinting across videos
- **AI-powered summarization** with customizable prompts and LLM integration
- **Full-text and semantic search** powered by OpenSearch
- **Privacy-first processing** - with local transcription, everything runs on your infrastructure; audio is sent to a cloud provider only if you choose one

## Key Features

### Advanced Transcription
- WhisperX 3.8.6 with faster-whisper BatchedInferencePipeline backend
- Native word-level timestamps via cross-attention DTW (all 100+ languages, no separate alignment model)
- Multi-language support with optional translation to English (not available with the default `large-v3-turbo`; use `large-v3`)
- 40x+ realtime speed on GPU (`large-v3-turbo` default, much faster than `large-v3`)
- Support for audio (MP3, WAV, FLAC, M4A) and video (MP4, MOV, AVI, MKV)
- Cloud ASR providers: Deepgram, AssemblyAI, OpenAI, Google, AWS, Azure, Speechmatics, Gladia, pyannote.ai
- A lite image for hosts with no GPU, which transcribes and detects speakers with cloud providers only (or `--cpu` to run the full image locally on the CPU, slower but fully private; see [Deployment Variants](../installation/deployment-variants.md))

### Smart Speaker Management
- Automatic speaker detection, chosen per user: on this server (the diar-native engine by default, with PyAnnote as a fallback), by your cloud transcription provider, or by the pyannote.ai cloud service
- Diarization boundary correction — word-boundary smoothing (default on) and an optional acoustic re-check reduce speaker mislabeling at turn boundaries
- Cross-video speaker recognition with voice fingerprinting (voiceprints are always computed on this server, whoever detected the speakers)
- LLM-enhanced speaker identification
- Global speaker profiles that persist across transcriptions
- Confidence scoring and manual verification workflow

### AI-Powered Features
- LLM summarization with BLUF (Bottom Line Up Front) format
- **AI Chat (RAG)** — ask questions across your library and get answers grounded in what was actually said, with citations that jump to the exact moment in the recording
- Support for multiple LLM providers (OpenAI, Anthropic, Amazon Bedrock, vLLM, Ollama, OpenRouter)
- Custom AI prompts for different content types
- Intelligent section-by-section processing for unlimited transcript lengths
- Speaker analytics and interaction patterns
- Usage tracking — token counts and estimated cost per model for every AI feature

### Automated Ingestion & Privacy
- **Watch Sources** — auto-import new recordings from local folders, S3 buckets, or SMB shares, with content-fingerprint deduplication and optional multi-part stitching
- **Content Redaction** — opt-in detection and masking of PII, profanity, and toxic language at read time, with an admin-configurable enforcement floor for compliance

### Search & Discovery
- Hybrid search combining BM25 keyword and neural semantic search via OpenSearch ML Commons
- OpenSearch 3.10.1 with ML Commons native neural search and RRF merging
- Advanced filtering by speaker, date, tags, duration
- Collections for organizing related media with group sharing
- Interactive waveform visualization with click-to-seek

### Analytics & Insights
- Speaker analytics (talk time, interruptions, pace)
- Meeting efficiency metrics
- Action item extraction
- Cross-video speaker tracking

## Why OpenTranscribe?

### Open Source & Self-Hosted
- **Full control** over your data - nothing leaves your infrastructure unless you choose a cloud provider
- **AGPL-3.0 License** - open source with network copyleft protection
- **No subscription fees** - one-time setup, unlimited use
- **Privacy-first** - ideal for sensitive content (legal, medical, business)

### Production-Ready
- **Docker-based deployment** - runs anywhere
- **GPU acceleration** - NVIDIA GPUs supported; CPU-only and cloud-only (lite) variants for hosts without one
- **Multi-worker architecture** - process multiple files in parallel
- **Offline capable** - the full image works in airgapped environments

### Enterprise Security
- **Multiple authentication methods** - Local, LDAP/AD, OpenID Connect (any conforming provider), SAML 2.0, PKI/X.509, and trusted-header (reverse proxy) — all can run simultaneously
- **Multi-factor authentication** - TOTP-based MFA with backup codes
- **Password policies** - Configurable complexity, history, and expiration
- **Audit logging** - FedRAMP-compliant structured logging
- **Account lockout** - Progressive lockout after failed attempts

### Modern Stack
- **Svelte + TypeScript frontend** - responsive, PWA-enabled
- **FastAPI backend** - high-performance Python
- **PostgreSQL + OpenSearch** - reliable, scalable storage
- **Celery workers** - distributed background processing

### User Interface
- **Light and dark mode** - Toggle between themes via the sun/moon icon in the navbar, or let the app follow your system preference automatically
- **12 UI languages** - Switch the interface language from Settings: English, Spanish, French, German, Italian, Portuguese, Dutch, Chinese, Japanese, Korean, Russian, and Arabic (RTL). The app also detects your browser language on first visit
- **Grid and list views** - Toggle between card-based grid view (with thumbnails) and compact list view in the file gallery using the view toggle button
- **Virtual scrolling** - Smooth performance when browsing large libraries with thousands of files, loading only visible items
- **Progressive Web App (PWA)** - Install OpenTranscribe as a standalone app on desktop or mobile from your browser's "Install" or "Add to Home Screen" option for a native app experience

## Use Cases

OpenTranscribe is perfect for:

- **Meeting transcriptions** - Record and analyze team meetings with speaker identification
- **Podcast production** - Generate transcripts and show notes automatically
- **Academic research** - Transcribe interviews and lectures for analysis
- **Legal & compliance** - Accurate transcripts with speaker identification for depositions
- **Customer service** - Analyze support calls for quality and training
- **Content creation** - Generate subtitles and content from videos

## Quick Look

```bash
# Install with one command
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash

# Start the application
cd opentranscribe
./opentranscribe.sh start

# Access at http://localhost:5173
```

## Architecture Overview

```
┌─────────────┐     ┌──────────────┐     ┌─────────────┐
│  Frontend   │────▶│   Backend    │────▶│   Workers   │
│   (Svelte)  │     │  (FastAPI)   │     │  (Celery)   │
└─────────────┘     └──────────────┘     └─────────────┘
                            │                    │
                            ▼                    ▼
                    ┌──────────────┐     ┌─────────────┐
                    │  PostgreSQL  │     │  WhisperX   │
                    │    MinIO     │     │ diar-native │
                    │ OpenSearch   │     │     LLM     │
                    └──────────────┘     └─────────────┘
```

## System Requirements

**Minimum:**
- 8GB RAM
- 4 CPU cores
- 50GB disk space
- Docker & Docker Compose

**Recommended:**
- 16GB+ RAM
- 8+ CPU cores
- 100GB+ SSD
- NVIDIA GPU with 8GB+ VRAM (RTX 3070 or better) for the full image; the lite image needs no GPU

## Next Steps

Ready to get started? Follow our [Quick Start Guide](./quick-start.md) to install OpenTranscribe in minutes.

Or explore:
- [Installation Guide](../installation/docker-compose.md) - Detailed installation instructions
- [Hardware Requirements](../installation/hardware-requirements.md) - Hardware recommendations
- [Deployment Variants](../installation/deployment-variants.md) - Full, CPU-only, or lite (cloud-only)
- [Configuration](../configuration/environment-variables.md) - Customize your setup
- [Authentication](../authentication/overview.md) - Enterprise authentication options
