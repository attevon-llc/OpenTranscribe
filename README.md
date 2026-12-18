<div align="center">
  <img src=".github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="400">

  **Self-hosted transcription and media analysis**
</div>

> **Project status: active development.** The default branch tracks ongoing work and may
> contain unreleased or in-progress features. For a stable deployment, install a published
> [release](https://github.com/attevon-llc/OpenTranscribe/releases): the one-line installer
> below resolves the latest release automatically and pins your deployment to it.

OpenTranscribe is a containerized web application that transcribes audio and video, tells the
speakers apart, and lets you search, summarize and chat with the result. The speech and media
work runs on your own hardware in one Rust service, the **engine** (`ot-engine`); a Python API
and Celery workers handle accounts, storage, search and the optional language-model features.

> **Note**: This application is 99.9% written by AI using frontier models from commercial providers, demonstrating the power of AI-assisted development.

## Quick look

<p align="center">
  <img src="docs-site/static/img/opentranscribe-workflow.gif" alt="OpenTranscribe Workflow" width="800">
</p>

<p align="center"><em>Complete workflow: Login, Upload, Process, Transcribe, Speaker Identification, AI Tags and Collections</em></p>

- **Documentation, screenshots and guides:** <https://docs.opentranscribe.app>
- **Roadmap:** [what is in each release](https://docs.opentranscribe.app/roadmap) (generated from the issue tracker) and [Release Themes](https://docs.opentranscribe.app/docs/developer-guide/roadmap) (what each version is for)
- **Upgrading from 0.6.x:** [Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md). Back up the database and OpenSearch first; the voiceprint upgrade is one-way.

## What it does

### Speech to text

- **Engine:** the `ot-engine` service transcribes with native **Whisper** (CUDA, or the CPU when there is no GPU) and NVIDIA **Parakeet** (`Auto` picks Parakeet where it covers the language and Whisper elsewhere). Default Whisper model: `large-v3-turbo`. 100+ languages, optional translation to English, custom vocabulary.
- **Word timing:** every word has a start and end from the model itself (Whisper's alignment heads, Parakeet's token times). An optional, per-language forced-alignment pass (wav2vec2 CTC, off by default, set in the Speaker Engine settings) re-times words on the device, and editing a segment re-aligns its words.
- **Speaker detection:** a Rust implementation of the `pyannote/speaker-diarization-community-1` pipeline (speakrs) finds any number of speakers, with no cap and no speaker-count inputs. Boundary correction smooths wrong-speaker islands at turn changes.
- **One GPU, shared safely:** a VRAM governor leases card memory to each model, evicts idle ones to make room, refuses work that cannot fit with a stated reason, and gives memory back when another process on the card exits.
- **Cloud providers instead of, or beside, the engine:** several cloud speech-to-text providers can be configured (see the provider catalog in the docs); transcription and speaker detection are chosen independently. `DEPLOYMENT_MODE=lite` is a CPU-only install that uses cloud providers only.
- **No account for models:** every engine model is ungated and pinned by sha256. There is no Hugging Face token or licence prompt; `scripts/ops/download-models.sh` (run by the installer) provisions them.

### Live transcription

Open **Live transcription**, allow the microphone, and text appears while you speak, with speaker chips and voice-match suggestions you confirm. The audio is saved, and when you stop, the normal batch pass replaces the draft with a full transcript. A lost connection can be recovered from the recording the browser kept. An administrator can turn live sessions off.

### Playback in the browser

Video a browser cannot play is converted while you watch it (HLS remux or transcode, like Plex or Jellyfin) and nothing extra is stored by default. The graphics card's hardware encoder is used when one is free, with a CPU fallback. An administrator can instead convert ahead of time and keep the copy. The transcript follows playback, words are clickable, and captions have a size control.

### Speakers and voiceprints

- Cross-recording speaker recognition from voiceprints, global speaker profiles, merge, rename and analytics.
- A name in search, chat, summaries and exports comes only from a person or a voice match at 75% similarity or more; an AI name suggestion is shown with its confidence and never applied by itself.
- Voiceprint and gender inference are restrict-only policies (instance, organization, person), and erasure removes every stored copy.

### Search, chat and organization

- Hybrid keyword and semantic search on OpenSearch, with phrase, exclusion, `OR` and field operators, facets and synonyms. Embedding models run in the engine.
- **AI Chat** over your recordings, scoped by recordings, collections, tags or one speaker, with numbered citations that open the exact moment in the player.
- Tags, collections, sharing, groups, time-stamped comments, bulk organizing, trash, notifications.
- **Watch sources:** local folders, S3-compatible buckets and SMB shares are imported and transcribed automatically, with deduplication and multi-part stitching.

### Bring your own language model

Summaries, topic suggestions, speaker-name hints and chat use a language-model provider that you connect in **Settings, AI & Chat**: local (vLLM, Ollama, any OpenAI-compatible endpoint) or hosted (OpenAI, Anthropic, OpenRouter, Groq, Google Gemini, Vertex AI, Amazon Bedrock, Tinfoil). A guided stepper discovers models and tests the connection; each task (summaries, chat, speaker suggestions, topics, personal-data detection) can use its own connection; keys are encrypted and write-only. With no provider configured, everything except the prose features still works. See [Bring your own model](docs-site/docs/features/bring-your-own-model.md).

Note templates (meeting, stand-up, one-on-one, interview, BLUF and your own) shape summaries, and the template is recorded with each summary.

### Import and export

- **Import** an SRT, WebVTT, SBV or OpenTranscribe JSON transcript as a searchable file with no media ([Transcript import](docs-site/docs/features/transcript-import.md)).
- **Export** TXT, JSON (a published, round-trippable v2 schema), CSV, SRT, VTT, Markdown, Word and PDF, with the redaction policy applied on the server. Download audio, or video with subtitles muxed in.

### Privacy and compliance

- **Redaction:** PII, profanity and toxicity are masked at every display and export surface (the original is kept); redaction can also mute or tone the matching audio.
- **Remote LLMs get masked text.** Text sent to a hosted provider is masked for personal information even when the user's own redaction is off (an administrator can switch this floor off); a local model receives the text as is.
- Legal holds, quarantine and takedown review, audit logs, GDPR erasure, retention policies, FIPS mode, SBOMs and signed images.
- **Authentication:** local, LDAP/Active Directory, OIDC, SAML 2.0, PKI/X.509, trusted-header proxy, SCIM 2.0, MFA, and service tokens for API clients.

### Interface

Interface in 12 languages (including right-to-left Arabic), light and dark themes, a mobile-first layout, keyboard shortcuts, an installable web app, and a first-run setup wizard.

## Technology

| Layer | Stack |
|---|---|
| Engine | Rust (`engine/`): native Whisper and Parakeet, speakrs diarization, wav2vec2 alignment, text models (embeddings, reranking, PII, toxicity, gender), pinned FFmpeg in a sandboxed child, gRPC and HTTP |
| Backend | FastAPI, SQLAlchemy 2.0, Celery and Redis |
| Frontend | Svelte, TypeScript, Vite |
| Data | PostgreSQL, MinIO (or S3), OpenSearch |
| Delivery | Docker Compose, NGINX, offline and air-gapped installs |

## Quick start

### Prerequisites

- Docker and Docker Compose
- 8 GB of RAM or more (16 GB recommended)
- Recommended: an NVIDIA GPU. 8 GB of VRAM or more runs the whole pipeline at full speed; smaller cards run with fewer parallel jobs, and a CPU-only host works but is much slower. See [Hardware requirements](docs-site/docs/installation/hardware-requirements.md).

### One-line install (Docker Hub images)

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

The script detects your hardware, downloads the production compose files, writes `.env` with generated secrets, provisions the engine's models (`scripts/ops/download-models.sh`, several GB), creates the engine's internal secret, and installs the management script `opentranscribe.sh`. Then:

```bash
cd opentranscribe
./opentranscribe.sh start
```

Open <http://localhost:5173>.

**CPU-only (`--cpu`)** runs the full image without a GPU, fully local and much slower. Use it on WSL2 hosts whose Docker lists the NVIDIA runtime but cannot start GPU containers. It is saved as `FORCE_CPU_MODE=true` in `.env`.

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash -s -- --cpu
# unattended: set the variable on bash, not on curl
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | OPENTRANSCRIBE_FORCE_CPU=1 bash
```

**Lite (`--lite`)** installs the small CPU-only `opentranscribe-backend-lite` image with no local transcription or speaker detection: you configure a cloud provider after install, and the audio leaves the machine. It implies `--cpu`; arm64 hosts (Apple Silicon) select it automatically because the full image has no arm64 build.

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash -s -- --lite
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | OPENTRANSCRIBE_LITE=1 bash
```

If the model download was skipped, run `./scripts/ops/download-models.sh` later; until the engine's models are verified it reports not ready. Air-gapped hosts: [Offline installation](docs-site/docs/installation/offline-installation.md) and [README-OFFLINE.md](README-OFFLINE.md).

Images on Docker Hub (`davidamacey/`): `opentranscribe-backend` (CUDA; API and every worker), `opentranscribe-backend-lite` (CPU-only), `opentranscribe-engine`, `opentranscribe-frontend` and `opentranscribe-docs`.

### From source

```bash
git clone https://github.com/attevon-llc/OpenTranscribe.git
cd OpenTranscribe
cp .env.example .env          # optional for development
./opentr.sh start dev         # dev mode with hot reload (or: ./opentr.sh start prod)
```

| Service | URL |
|---|---|
| Web interface | <http://localhost:5173> |
| API docs | <http://localhost:5174/api/docs> (off on hardened deployments unless `ENABLE_API_DOCS=true`) |
| Task monitor (Flower) | <http://localhost:5175/flower> |
| OpenSearch, MinIO console | <http://localhost:5180>, <http://localhost:5179> (loopback only) |
| Documentation | <http://localhost:5183/docs/> |

The first super admin gets a guided setup wizard. On production the bootstrap account is `INITIAL_ADMIN_EMAIL` (default `admin@example.com`) with `INITIAL_ADMIN_PASSWORD` or a password logged once at first start; a dev stack seeds `admin@example.com` / `password`.

## Commands

`./opentr.sh` manages a source checkout and `./opentranscribe.sh` an installed deployment; run either with no arguments for the full list.

```bash
./opentr.sh start [dev|prod]    # start (dev mounts source with hot reload)
./opentr.sh stop | status       # stop all services / service health
./opentr.sh logs [service]      # backend, frontend, postgres, celery-worker, ot-engine, ...
./opentr.sh shell [service]     # open a shell in a service
./opentr.sh restart-backend     # also: restart-frontend
./opentr.sh build               # rebuild images without starting (also: rebuild-backend, rebuild-frontend)
./opentr.sh backup | restore    # database backup and restore (opentranscribe.sh has the same)
./opentr.sh reset dev           # DELETES DATA and re-runs the migration chain
./opentr.sh engine healthcheck --ready   # engine readiness; also: models status, config print --effective
./opentr.sh start dev --fresh try1       # an isolated copy of the whole stack, real data untouched
```

Optional overlays and flags: `--gpu-device N`, `--gpu-scale` (several parallel worker groups on one card), `--with-monitoring` (Prometheus and Grafana), `--with-watch` (watch sources), `--with-mock-llm`, and the LDAP, Keycloak and Authentik test overlays. Deployment types, GPU modes, storage overlays and the security posture: [Deployment configuration](docs-site/docs/operations/deployment-configuration.md). Backups and recovery: [Backup and restore](docs-site/docs/operations/backup-restore.md).

## Configuration

`.env.example` is the template (the installer and `./opentr.sh` fill in the secrets); every variable is documented in the file and in [Environment variables](docs-site/docs/configuration/environment-variables.md). Most behaviour is **not** an environment variable: settings that an operator may change at runtime (authentication, redaction, providers, transcription defaults, playback, live sessions) are stored in the database and edited in **Settings**, with no restart.

| Area | Where |
|---|---|
| Engine, GPU profile, models, secret | [Engine](docs-site/docs/operations/engine-preview.md), `OT_ENGINE__*` variables |
| Authentication | Settings, Authentication; guides for [LDAP](docs-site/docs/authentication/ldap.md), [OIDC](docs-site/docs/authentication/oidc.md), [PKI](docs-site/docs/authentication/pki.md), [SAML](docs-site/docs/authentication/saml.md), [trusted-header proxy](docs-site/docs/authentication/proxy.md) |
| Language models | Settings, AI & Chat; [Bring your own model](docs-site/docs/features/bring-your-own-model.md) |
| Whisper model | `WHISPER_MODEL` (default `large-v3-turbo`), or Settings, Transcription |
| Model cache | `MODEL_CACHE_DIR` (default `./models`) |
| Uploads | `MAX_UPLOAD_BYTES` (default 15 GB) |

Precision, batch size and device placement are chosen by the engine from the card it opens; there are no `COMPUTE_TYPE`, `BATCH_SIZE` or `TORCH_DEVICE` settings. Set `FORCE_CPU_MODE=true` to keep a GPU host on the CPU.

The shipped compose files run one `backend`. Several API replicas behind a load balancer are safe on an orchestrator when migrations run once as a Job (`RUN_MIGRATIONS_ON_STARTUP=false` on every replica), all replicas share one Redis (it elects the startup maintenance and holds revocation, lockout and notification state) and the engine models are provisioned once; scheduled maintenance is a separate single `celery-beat` service, not part of the API. Multi-replica operation is not yet in the release test matrix. See [Running more than one backend replica](docs-site/docs/operations/performance-tuning.md#running-more-than-one-backend-replica).

## Security and data

- Local by default: with the built-in models, transcription, speaker detection, search and redaction run on your hardware. Audio leaves it only if you pick a cloud transcription or speaker-detection provider, and transcript text only through a language-model provider you configure (masked for personal information when the provider is remote).
- Media in MinIO is encrypted at rest (AES-256-GCM, enabled by the installer); API keys and stored secrets are encrypted in the application. Transcript text in PostgreSQL and OpenSearch is not application-layer encrypted, so use disk or volume encryption ([Security hardening](docs-site/docs/operations/security-hardening.md)); `backup --encrypt` writes GPG-encrypted dumps.
- Role-based access (user, admin, super admin), file ownership checks, rate limiting, JWT refresh rotation, password policy levels, and FedRAMP-aligned controls (IA-5, AC-8, AC-12, AU-2/AU-3).

## Development

```bash
./opentr.sh start dev
cd backend && python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt && pip install -r requirements-dev.txt
cd ../frontend && npm install && npm run dev
```

- **Pre-commit gates** (`scripts/dev/safe-precommit.sh run --all-files`, plus `--hook-stage pre-push`) run the same checks as CI. Never bypass them.
- **Tests** are local-first: `./scripts/test/run-integration-tests.sh` is the pre-merge gate against the live stack; `./scripts/test/run-dev-tests.sh` chains backend, e2e and frontend checks; `./scripts/test/e2e/run-e2e.sh` runs the browser suite. See [Testing](docs-site/docs/developer-guide/testing.md).
- **Engine:** the Rust workspace lives in `engine/`; see [engine/README.md](engine/README.md).
- **Releases** run through `./scripts/release/release.sh` only: [Releasing](docs-site/docs/developer-guide/releasing.md).
- **Contributing:** [CONTRIBUTING.md](docs/CONTRIBUTING.md). Each directory with a `CLAUDE.md` documents its own conventions.

## Troubleshooting

- **No GPU in containers:** `nvidia-smi` on the host, then `docker run --rm --gpus all nvidia/cuda:12.2.0-base-ubuntu22.04 nvidia-smi`; or reinstall with `--cpu`. See [GPU setup](docs-site/docs/installation/gpu-setup.md).
- **Uploads stay in processing:** `./opentr.sh engine healthcheck --ready`; the engine is not ready until its models are verified (`./opentr.sh engine models status`, then `./scripts/ops/download-models.sh`).
- **Model cache permission errors:** `./scripts/ops/fix-model-permissions.sh`.
- **Anything else:** [Troubleshooting](docs-site/docs/installation/troubleshooting.md), [Runbooks](docs-site/docs/operations/runbooks.md), [GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues) and [Discussions](https://github.com/attevon-llc/OpenTranscribe/discussions).

## License

Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0); see [LICENSE](LICENSE). The source stays open, modifications must be made available to users, and network use (SaaS) requires source availability. Third-party notices are in [NOTICE](NOTICE).

## Acknowledgments

OpenAI Whisper, NVIDIA Parakeet, pyannote.audio and speakrs, Silero VAD, OpenSearch, FastAPI, Svelte, FFmpeg and Docker; the full list with licences is in [NOTICE](NOTICE).

---

*Built with AI assistance and open-source software, with full local control over your data and processing.*
