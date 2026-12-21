---
title: Frequently Asked Questions
---

Common questions and answers about OpenTranscribe. Each answer is short and links to the page that owns the detail.

## General

### What is OpenTranscribe?

An open-source, self-hosted transcription and media analysis platform. Speech recognition (Whisper and Parakeet) and speaker detection run in a Rust engine on your own hardware, or you can use cloud providers you choose. On top of that it adds speaker profiles, AI summaries (with LLMs you connect) and search across your library.

### Is it free? Can I use it commercially?

Yes to both. It is licensed under AGPL-3.0 with no subscription fees or usage limits, and commercial use, including selling access to your installation, is allowed. If you modify it and offer it as a network service, you must make your modified source available to your users under AGPL-3.0; internal-only modifications need not be shared. Credit is appreciated but not required. See [Third-party licenses](./legal/third-party-licenses.md) for the licences of dependencies and models.

### What makes it different from other transcription services?

It is self-hosted (your data stays on your infrastructure unless you choose a cloud provider), has no usage limits, includes cross-file speaker matching and AI summaries, uses your GPU, and works offline. Cloud transcription, speaker detection and LLM providers are all optional.

## Installation & setup

### What are the system requirements? Do I need a GPU?

Requirements depend on the variant (full on GPU, full on CPU, or lite); see [Hardware Requirements](./installation/hardware-requirements.md). A GPU is not required but is highly recommended: CPU-only transcription runs at roughly real time or slower, against tens of times real time on a GPU. Speaker detection on your own server also runs on a CPU, more slowly. To skip it, choose **Off** under **Settings → Speaker Identification → Speaker Detection**. With no GPU at all, the lite deployment sends transcription and speaker detection to cloud providers you configure; see [Deployment variants](./installation/deployment-variants.md).

### Can I use Apple Silicon?

Yes, with the lite image, but not with GPU acceleration: Docker Desktop on macOS has no Metal passthrough, so every container is CPU-only. Lite is cloud-only for transcription and speaker detection; only voiceprints are computed on the Mac. See [Deployment variants](./installation/deployment-variants.md#which-cloud-providers-return-speakers).

### What GPUs are supported?

Any NVIDIA GPU with CUDA support and 8 GB of VRAM or more for the default models; an 8 GB card runs a smaller Whisper lane than a 12 GB one. See [GPU Setup](./installation/gpu-setup.md) and [Hardware requirements](./installation/hardware-requirements.md). AMD GPUs are not supported.

### Do I need a HuggingFace account or token?

No. Every model the engine uses is ungated and pinned by sha256, so there is no token to create and no agreement to accept. `./scripts/ops/download-models.sh` (run for you by the installer) fetches and verifies them.

### Can I keep using MinIO?

The bundled `minio` service runs Silo, a maintained fork that keeps MinIO's settings, routes and on-disk format, so existing volumes and bucket names are unchanged. To use your own S3-compatible store set `STORAGE_BACKEND=s3`; see [Object storage](./operations/object-storage.md) and [Using your own S3](./operations/s3-permissions.md#using-your-own-s3).

### Can I run it offline?

Yes. Build an offline package on a connected machine and install it on the air-gapped one; see [Offline Installation](./installation/offline-installation.md).

## Features & usage

### What file formats and sizes are supported?

Audio: MP3, WAV, FLAC, M4A, OGG, AAC. Video: MP4, MOV, AVI, MKV, WEBM, FLV. The default maximum is 15 GB (`MAX_UPLOAD_BYTES`, set by the administrator). You can also import from the many sites yt-dlp supports (YouTube including playlists works best; some sites need authentication).

### What languages are supported?

Transcription covers 100+ languages via Whisper; choose a language or auto-detect under **Settings → Transcription → Language**. Translating to English needs `large-v3`, not the default `large-v3-turbo`. The UI is available in 12 languages (Arabic, Chinese, Dutch, English, French, German, Italian, Japanese, Korean, Portuguese, Russian, Spanish; Arabic is right to left), changed in **Settings → Profile & Security**. AI summaries can also be generated in those 12 languages (*Language for AI features* under **Settings → Transcription → Language**), whatever the audio language.

### How accurate is the transcription?

It depends on audio quality, language and accent. Expect 85-95% word accuracy on good audio, best in English. `large-v3` is the most accurate model; `large-v3-turbo` (the default) is much faster at near the same accuracy. For poor results, improve the audio, reduce noise and check the language setting.

### How does speaker detection work, and how many speakers can it find?

You choose who detects speakers, separately from who transcribes: your server's engine, the cloud transcription provider when it returns speakers, or the pyannote.ai cloud service. Speakers are counted automatically, with no limit to set; accuracy drops with very large groups (30+). Voiceprints are always computed on your server and let OpenTranscribe remember voices across recordings. See [Speaker Diarization](./features/speaker-diarization.md#where-speakers-are-detected).

### Can it identify speakers by name automatically?

Not automatically. It suggests identities from conversation content with an LLM (suggestions are never applied without your confirmation) and matches voices across recordings once you have named a speaker. See [Speaker Management](./user-guide/speaker-management.md).

### Why are some speaker labels corrected automatically?

Boundary correction fixes mislabelled words at turn changes: smoothing collapses short wrong-speaker islands (default on), and an optional acoustic re-check reassigns short disputed words by voiceprint. It relabels existing words and never invents speech. See [Boundary Correction](./features/boundary-correction.md).

### Does it detect speaker gender?

Yes, as an estimate from each speaker's voice, always labelled as one, used to validate speaker clusters and never to name a speaker. It can be switched off; see [Speaker attributes](./features/speaker-diarization.md#speaker-attributes).

### Can it redact PII, profanity or toxic content?

Yes. Content redaction masks them with `[CATEGORY]` placeholders at every display and export surface; the original transcript is kept. It is per user and off by default (**Settings → Privacy & Redaction → Content Redaction**), and an admin policy can force it on. See [Content Redaction](./features/content-redaction.md).

### Do I need an LLM? Which providers work?

No. Transcription and speaker detection work without one. LLMs add summaries, topic extraction, auto-labeling and speaker-name suggestions. Cloud: OpenAI, Anthropic, Amazon Bedrock, OpenRouter. Self-hosted: vLLM, Ollama and custom OpenAI-compatible APIs. See [LLM Integration](./features/llm-integration.md) and, for better summaries, [Prompt Engineering](./operations/prompt-engineering.md).

### Can I use cloud speech-to-text instead of local Whisper?

Yes. Most cloud providers also return speakers, and with **Automatic** their labels are used. For a text-only model your server detects the speakers (full deployment) or you choose pyannote.ai; a model with no timestamps cannot be combined with speaker detection. Your audio is sent to that vendor and processed under its terms. See [Deployment variants](./installation/deployment-variants.md#which-combinations-are-valid).

### Can I run fully without cloud services?

Yes, on the full deployment: the built-in transcription model, speaker detection on your server (**Automatic**, or **Always on this server's GPU**), and optionally a local vLLM or Ollama. No data leaves your infrastructure.

### How long does processing take?

Roughly 80 to 130 times real time on a 12 GB RTX 3080 Ti with `large-v3-turbo` and speaker detection (a preliminary measurement; see [GPU Setup](./installation/gpu-setup.md#performance)), so a one-hour recording takes under a minute. CPU speed is not measured yet. Several files run at once depending on GPU memory; more with [Multi-GPU Scaling](./configuration/multi-gpu-scaling.md).

### Can I re-run only part of the processing?

Yes. Selective reprocessing lets you redo one stage, such as **Re-diarize Only (v4)** or summarization, without transcribing again. Re-diarizing uses your current speaker-detection choice; see [Re-running speaker detection](./features/speaker-diarization.md#re-running-speaker-detection).

### How do I share, tag, retain and export?

Admins create user groups and share collections with them. The AI auto-labeling feature suggests topic tags from the content. Admins can set file retention policies that delete files after a number of days. TXT export has configurable options (timestamps, speaker labels) that are remembered. **Organization Context** (**Settings → Organization Context**) improves summaries with your terminology. The gallery has grid and list views, and system statistics are in the navbar.

### How much disk space do I need?

See [Hardware Requirements](./installation/hardware-requirements.md#storage-considerations); transcripts and indexes add 10-20% to media size.

## Performance

### How can I speed up processing?

Use a GPU, choose a smaller Whisper size or switch the ASR engine setting to `Auto` so the faster Parakeet is used where it covers the file's language (it keeps a second model loaded), add GPUs with `--gpu-scale` (one engine per card listed in `ENGINE_GPU_DEVICE_IDS`; see [Multi-GPU Scaling](./configuration/multi-gpu-scaling.md)), and keep media on SSD storage. The engine serves every Whisper size from Tiny to Large V3 and the Parakeet models; see [Whisper models](./features/whisper-models.md).

### My GPU is running out of memory.

The engine leases VRAM from one budget and refuses a job that cannot fit, naming the reason. Free the card or move other applications to another one, use Parakeet for the languages it covers, or run fewer jobs at once (`GPU_SCALE_WORKERS`). There is no batch-size or precision setting; the engine chooses them. See [GPU Setup](./installation/gpu-setup.md#out-of-memory-or-refused-jobs).

## Troubleshooting

Start with [Troubleshooting](./installation/troubleshooting.md): it covers startup failures (Docker, port conflicts, memory), the model-cache "Permission denied" error (`./scripts/ops/fix-model-permissions.sh`), the engine not becoming ready, database and upload problems, and YouTube download failures. For speaker detection that does nothing, first check **Settings → Speaker Identification → Speaker Detection** is not **Off** and whether the file shows a refusal message, then `./opentr.sh doctor` or `./opentranscribe.sh doctor`.

## Security & privacy

### Is my data secure? Are transcripts encrypted?

By default all processing happens on your server: media in the bundled object store, transcripts in PostgreSQL, models run locally, voiceprints computed locally. If you choose a cloud transcription provider, pyannote.ai or a cloud LLM, the audio (or, for an LLM, transcript text) goes to that vendor.

- **Media files:** encrypted at rest by default (AES-256-GCM server-side encryption enabled by the installer).
- **Credentials and secrets:** encrypted at the application layer with AES-256-GCM.
- **Transcript text (PostgreSQL, OpenSearch):** not encrypted at the application layer, because search and AI features read it. Use full-disk encryption or an encrypted filesystem.
- **Backups:** `./opentranscribe.sh backup --encrypt` makes GPG AES-256 encrypted dumps.

See [Security Hardening](./operations/security-hardening.md).

### Who can access my transcriptions? Is it suitable for sensitive content?

Only users you create: admins see all data, regular users only their own, and collections can be shared with groups. With the built-in model, speaker detection on your server and a local (or no) LLM, nothing is sent to cloud services, which suits legal, medical and business recordings.

## Authentication

Local accounts, LDAP/Active Directory, OpenID Connect, SAML 2.0, PKI/X.509 (CAC/PIV) and trusted-header proxy sign-in work in any combination, with TOTP MFA, password policy, account lockout and audit logging. Start at the [Authentication Overview](./authentication/overview.md); then [LDAP](./authentication/ldap.md), [OIDC](./authentication/oidc.md), [SAML](./authentication/saml.md), [PKI](./authentication/pki.md), [Password Policy](./configuration/password-policy.md) and [Audit Integrity](./operations/audit-integrity.md).

## Development & contribution

Contributions, translations and bug reports are welcome: see the [Contributing Guide](./developer-guide/contributing.md). The stack is Svelte + TypeScript, Python + FastAPI, the Rust `ot-engine` (Whisper, Parakeet, pyannote community-1 diarization), PostgreSQL, Redis, an S3-compatible store and OpenSearch; see [Architecture](./developer-guide/architecture.md). Every model has its own licence; the list is in [Local transcription models](./features/local-transcription-models.md#licences-profiles-and-recommended-models). One catalog model (CrisperWhisper) is non-commercial and marked so before download.

## Still have questions?

- **GitHub Discussions**: [github.com/attevon-llc/OpenTranscribe/discussions](https://github.com/attevon-llc/OpenTranscribe/discussions)
- **GitHub Issues**: [github.com/attevon-llc/OpenTranscribe/issues](https://github.com/attevon-llc/OpenTranscribe/issues)
