---
title: What a Self-Hosted OpenTranscribe Install Sends Outside Your Network (Data-Flows Annex)
key: opentranscribe-data-flows-annex
audience: Public - administrators and procurement/security reviewers of self-hosted installs
version: 0.2-draft
status: draft
effective: unset
reviewed: never
owner: Attevon LLC
---

DRAFT - engineering-authored, NOT reviewed by counsel. Do not publish or rely on.

## Summary

- Verified against the OpenTranscribe `integration/v0100` branch @ `b481a8c3f` (2026-12-07), which
  carries the v0.8.0 engine and the v0.10.0 changes described below. File paths below are relative
  to the `attevon-llc/OpenTranscribe` repo unless noted. TODO(owner): re-verify against the
  released v0.8.0 and v0.10.0 tags before this annex is tagged `oss-legal-vX.Y`; the earlier
  version (0.1) was verified against `master` @ `107cd925` (2026-10-20).
- **Attevon receives nothing from a running install by default.** The app makes no calls to
  attevon.com, opentranscribe.app or any Attevon server, and has no update check or crash reporting
  enabled. One opt-in exception exists: an anonymous usage report (four fields) that stays off
  unless an operator and a super admin both turn it on and a receiver key is configured; no key
  ships (section 1).
- **Your audio and transcripts stay on your servers** unless an administrator turns on a cloud
  speech, diarization or AI provider. Speech recognition, speaker detection (diarization), sentence
  splitting, PII and toxicity detection, search embeddings and media decoding run in the
  deployment's own `engine` container, whose only outbound connections are to the deployment's
  own object store and Redis (section 4).
- **Third-party telemetry is off by default:** Hugging Face library telemetry, the Deno update
  check and the update check of the bundled object store are disabled by
  `backend/app/core/privacy_env.py` and the `docker-compose.yml` defaults. An operator can turn
  them back on.
- Installing and updating downloads software from GitHub and Docker Hub, and models from Hugging
  Face and GitHub. Those services see your IP address like any download.
- When an LLM provider is a remote one, transcript text sent to it is masked for PII by default,
  whatever the user's own redaction settings are (section 3). An administrator can switch that
  off.
- Offline mode (`deploy/compose/docker-compose.offline.yml`) runs with no model downloads.

## 1. Sent to Attevon LLC

**At runtime, by default: nothing.** No code path in `backend/app`, `frontend/src` or the engine
(`engine/crates`) contacts an Attevon domain in the shipped configuration, and the engine contains
no telemetry or analytics code.

**Opt-in anonymous usage report (off by default).** `backend/app/services/system/telemetry.py` can send one
small report about once a day to a receiver (default endpoint `https://eu.i.posthog.com/i/v0/e/`,
PostHog Cloud EU). It sends only when all of these hold: `DO_NOT_TRACK` is not set to a true value
(the images and compose files ship `DO_NOT_TRACK=1`, so an operator must set `DO_NOT_TRACK=0`), a
super admin turned it on in Settings, the deployment is not offline, PKI, FIPS or demo, and a
receiver project key (`OPENTRANSCRIBE_TELEMETRY_PROJECT_KEY`) is configured. **No key ships in the
images, so the shipped state cannot send it.** Fields: `schema_version`, a random `install_id`
(created when it is turned on, deleted when it is turned off), `app_version`, and
`files_last_7d_bucket` (one of `0`, `1-10`, `11-100`, `100+`). The request tells the receiver not
to keep an IP address, look up a location or build a profile. Documented in `TELEMETRY.md` and
`docs-site/docs/operations/telemetry.md`; the settings page shows the exact request body.
TODO(owner): confirm who controls the receiver project and whether it counts as "sent to Attevon";
the privacy notice (`privacy-notice.md`, section 2) currently says the Software has no usage
reporting and no code that contacts an Attevon server, which no longer matches this code. Decide
whether the notice or the feature changes. `docs/design/telemetry_plan.md` in that repo still
says "PLAN ONLY - not started" and is out of date.

**During install and update (when an administrator runs the scripts):** the scripts fetch files
from GitHub repositories Attevon controls. GitHub, not Attevon, operates these servers; Attevon
receives at most GitHub's and Docker Hub's aggregate download statistics.

- `setup-opentranscribe.sh` (around lines 507, 689, 720, 1027, 1112): reachability probe, release
  lookup on `api.github.com/repos/attevon-llc/OpenTranscribe/releases/latest`, and downloads of the
  files in `release-manifest.txt` from `raw.githubusercontent.com`.
- `opentranscribe.sh`: `update` / `update-full` (around lines 1547, 1755) download the same files;
  `version` (around line 2139) checks the latest release.
- Image pulls from Docker Hub `davidamacey/opentranscribe-*` (backend, frontend, engine, docs;
  `deploy/compose/docker-compose.prod.yml`).

## 2. Sent to third parties by default, and telemetry that is off by default

| What | Destination | Content | Where in code | How to stop it |
| --- | --- | --- | --- | --- |
| Model downloads (engine models: speech, speaker, PII, toxicity, rerank, embedding) | Hugging Face Hub (`huggingface.co`, or the host in `HF_ENDPOINT`) | File requests at a pinned commit (IP address, HTTP client user-agent). An `HF_TOKEN` is sent only for a set marked gated; no set in the manifest is | `engine/models/manifest.toml`; `engine/crates/ot-engine-server/src/models/pull.rs`; `scripts/download-models.sh` (run by setup) | Offline mode, pre-load the models directory, or point `HF_ENDPOINT` at a mirror; `OT_ENGINE_MODELS=false` skips the engine sets |
| Model files hosted on GitHub | `raw.githubusercontent.com` and `github.com` release assets (Silero VAD file at `SYSTRAN/faster-whisper`, the spaCy `en_core_web_sm` wheel at `explosion/spacy-models`, the NLTK Punkt sentence data at `nltk/nltk_data`) | File requests at a pinned commit or release; every file is checked against a pinned SHA-256 | `engine/models/manifest.toml` (`source = "url"` sets); `scripts/model_download/nltk.py` | Offline mode or pre-load the models directory |
| Optional model sets under their own licence (the manifest supports them; none is listed in the current manifest) | The set's host | Licence file first, then the set, only after the operator accepts the licence | `engine/models/manifest.toml` (`[sets.<name>.acceptance]`) | Do not accept; they are never pulled by default |
| Base images | Docker Hub (postgres, redis, opensearch, the bundled S3-compatible store) | Image pulls | `docker-compose.yml` | Private registry mirror |

The engine downloads models only when an operator runs the model-provisioning step
(`scripts/download-models.sh`, `ot-engine models pull`) in a separate one-shot container, never
from the serving container. Search embeddings are computed by the engine
(`SEARCH_EMBEDDING_PROVIDER=remote`, the default, pointing at the engine); the application no
longer downloads or registers an OpenSearch ML model
(`backend/app/services/search/neural_bootstrap.py`). The NLTK and pyannote.audio Python packages
are no longer part of the application: sentence splitting and diarization run in the engine, and
the Punkt files are plain data it reads. `NLTK_OFFLINE` and `PYANNOTE_METRICS_ENABLED` were
removed from this annex because nothing reads them.

**Third-party telemetry that is OFF by default** (`backend/app/core/privacy_env.py`
`TELEMETRY_OFF_DEFAULTS`, and `${VAR:-default}` entries in `docker-compose.yml`). Each can be turned
back on by setting the variable:

| What | Destination if enabled | Default | Variable |
| --- | --- | --- | --- |
| Hugging Face library telemetry (the `huggingface_hub` package in the backend image) | Hugging Face | off | `HF_HUB_DISABLE_TELEMETRY=1`, and `DO_NOT_TRACK=1` |
| Deno update check (used by yt-dlp) | `dl.deno.land` | off | `DENO_NO_UPDATE_CHECK=1` |
| Bundled object store update check | `dl.min.io` | off | `MINIO_UPDATE=off` |
| Bundled object store callhome | the store vendor | off | `MINIO_CALLHOME_ENABLE=off` |
| Grafana analytics and update checks (monitoring overlay only) | Grafana Labs | off | `GF_ANALYTICS_*` in `deploy/compose/services/docker-compose.monitoring.yml` |

Model downloads from Hugging Face and GitHub still send ordinary request metadata (IP address,
HTTP client user-agent).

## 3. Sent to third parties only if an administrator or user configures it

| Feature | Providers | Data sent | Where |
| --- | --- | --- | --- |
| Cloud speech recognition | Deepgram, AssemblyAI, OpenAI, Google, Azure, AWS, Speechmatics, Gladia, pyannoteAI, or any OpenAI-compatible transcription server the user names (default `local`, the engine) | **Audio** of transcribed files | `backend/app/schemas/asr_settings.py` (`ASRProvider`); `ASR_PROVIDER=local` in `.env.example`; `backend/app/services/asr/` |
| Cloud diarization | pyannoteAI | **Audio** | `backend/app/services/diarization/pyannote_provider.py` |
| AI summaries, chat, search answers, speaker-ID suggestions, topic extraction | OpenAI, Anthropic, OpenRouter, AWS Bedrock, Groq, Google Gemini, Google Vertex AI, Tinfoil, or a self-hosted vLLM / Ollama / custom endpoint (none by default) | **Transcript text** and prompts, masked as described below when the provider is remote | `backend/app/core/enums.py` (`LLMProvider`); `backend/app/core/llm_providers.py`; `LLM_PROVIDER=` empty in `.env.example` |
| Search embeddings on an outside server | An embedding server the operator names in `SEARCH_EMBEDDING_REMOTE_URLS` | Transcript text (unredacted) | `.env.example` (`SEARCH_EMBEDDING_REMOTE_URLS`); a URL outside the deployment's network is refused unless `SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS=true` |
| URL / YouTube import | The site the user supplies; `img.youtube.com` for thumbnails | The URL request | `backend/app/services/media_sources/media_download_service.py`, `media_download_thumbnails.py` |
| Email notifications | Admin's SMTP server | Notification email content | `SMTP_HOST` empty by default |
| Sign-in | Admin's LDAP / OIDC (Keycloak, Authentik, Azure AD, Google) / PKI revocation | Authentication data | Disabled by default in `.env.example` |
| Object storage | S3-compatible provider instead of the bundled store | All stored media, live-session archives and pre-rendered playback files | `STORAGE_BACKEND=minio` default |
| Error reporting | Sentry, only if built with `VITE_SENTRY_DSN` | Front-end errors | `frontend/src/lib/app/monitoring.ts` (inactive unless the DSN is set at build time) |

**LLM providers.** Groq (`api.groq.com`), Google Gemini (`generativelanguage.googleapis.com`) and
Tinfoil (`inference.tinfoil.sh`, open-weight models in confidential-computing enclaves) are API-key
providers that an administrator or user configures; each gets transcript text and prompts. This
server does not verify Tinfoil's enclave attestation
(`backend/app/core/llm_providers.py`, `backend/app/core/settings/settings_providers.py`); the operator can
point it at Tinfoil's local proxy, and it is still treated as a remote provider. **Google Vertex
AI is admin-only** (`requires_admin=True`) and has no API key: it signs in with the *server's*
Google Cloud identity (Application Default Credentials, `backend/app/services/llm/llm_vertex_auth.py`),
so text sent through that connection is sent under the operator's Google Cloud project, not a
per-user account. Only an administrator can configure or test it
(`backend/app/api/endpoints/llm/llm_config_helpers.py`). Locality of a provider is decided by the provider type and
address, and anything unclear counts as remote
(`backend/app/services/redaction/llm_guard.py`, `is_local_provider`).

**PII masking before text reaches a remote LLM.** For a remote provider, transcript text is masked
for PII (the default PII entity types; masked as labels, never partial characters) even when the
user has redaction turned off. This is the system setting `redaction.mask_pii_for_remote_llm`,
**on by default**, which an administrator can switch off in Settings, Redaction Policy; there is
no environment variable (`backend/app/core/redaction_defaults.py`,
`backend/app/services/redaction/egress_policy.py`). It covers summaries, speaker identification,
topic extraction and chat. It only adds masking: anything the user's own policy or an
administrator's forced policy already masks stays masked. A local model (a vLLM, Ollama or custom endpoint whose address is loopback, private network,
link-local or a compose hostname) receives unmasked text, because the text does not leave the
machine. The opt-in LLM-based redaction detector (`llm`) sends unmasked text to find PII, so it
runs only on a local model and is skipped on a remote one
(`backend/app/services/redaction/detectors/llm.py`).

When a cloud provider is configured, that provider's own terms and privacy policy govern the data
it receives. Attevon is not a party to that relationship.

## 4. Runs inside your deployment and sends nothing out

These features move audio or text between the deployment's own components and storage. None of them
contacts a third party.

- **The engine** (`engine/`, image `davidamacey/opentranscribe-engine`): a local Rust service on the
  deployment's internal network that does speech recognition, diarization, voice embeddings,
  sentence splitting, PII and toxicity detection and search embeddings, using the models in the
  pinned manifest (`engine/models/manifest.toml`, each file pinned by size and SHA-256) from the
  operator's models directory. It has no telemetry or analytics code. Its only outbound
  connections are to the deployment's own object store (presigned or signed requests, limited by
  an allow-list of hosts that refuses link-local and, unless the operator allows it, private
  addresses; `engine/crates/ot-engine-audio/src/ssrf.rs`), to the deployment's Redis (live-session
  token revocation, `OT_ENGINE__LIVE__REDIS_URL`) and, in the separate model-provisioning step,
  to the model hosts in section 2.
- **The media child (FFmpeg).** The engine decodes media in a child process of the pinned FFmpeg
  build. The child runs with resource limits, Landlock (read the runtime and the input, write the
  one output file, no TCP connect or bind) and a seccomp filter that kills it on any socket call
  (`engine/crates/ot-engine-audio/src/sandbox.rs`), so it cannot open a network connection.
- **Live sessions.** The browser streams microphone audio over a WebSocket to the engine through the
  deployment's own web server (`/engine/<engine>/v1/live`), and the engine transcribes it locally.
  The engine writes each session's audio to `live/<file uuid>/audio.wav` in the deployment's own
  object store by multipart upload, signed as a dedicated least-privilege user
  (`ot-engine-archive`) that may only write and abort uploads under `live/` and cannot read, list or
  delete anything (`docker-compose.yml`, `minio-init`; `docs-site/docs/operations/engine-preview.md`).
  With `STORAGE_BACKEND=s3` the operator points the engine at their own bucket and identity; without
  an archive the session's transcript is kept but no recording is stored. A revoked session's
  upload is aborted (`engine/crates/ot-engine-live/src/persist.rs`).
- **On-demand playback.** The player asks the backend for a playback session. The original file is
  served directly when the browser can play it; otherwise the engine remuxes or transcodes it to
  HLS on the fly from the deployment's storage into a capped local cache, and the backend proxies
  the playlist and segments after authorizing each request. Pre-rendered playback files, where an
  administrator sets the playback storage mode to `pre_render`, are stored in the deployment's object store
  (`backend/app/api/endpoints/files/playback.py`, `backend/app/services/playback/`).
- **Transcript import.** A user can import an SRT, WebVTT, SBV or OpenTranscribe JSON transcript.
  The file is parsed in the backend and held for up to one hour in the deployment's Redis while
  the import runs; the result is a transcript with no media (`backend/app/api/endpoints/transcript_import/imports.py`,
  `backend/app/services/transcript_import/`). Later summaries or chat on it use the providers in
  section 3 like any transcript.
- **JSON v2 export.** A user can download a transcript as `opentranscribe.transcript` schema version
  2, a file the import reads back. It is generated in the backend and sent only to the requesting
  browser (`backend/app/schemas/transcript_export_v2.py`).

## 5. Browser side

The web app loads fonts and the FFmpeg WebAssembly module (used to extract audio from a video in
the browser before upload) from the install itself (`frontend/static/`, `/ffmpeg/`). Its Content
Security Policy limits connections to the install's own origin (`frontend/kit.config.js`,
`nginx/site.conf.template`). Links to GitHub or Hugging Face in the UI are ordinary links followed
only if clicked.

## 6. Keeping this annex true

Re-verify before each release (search for new HTTP clients, SDKs and env defaults). Questions:
info@attevon.com.

## Open questions for counsel

1. (Resolved by engineering, 2026-10: third-party telemetry now ships off by default. Counsel to
   confirm the "off by default" wording is acceptable.)
2. (Withdrawn: the pyannote metrics flow no longer exists in the Software.) Instead: if an
   operator turns the opt-in anonymous usage report on, does the receiver's handling of the four
   fields create any disclosure duty for Attevon as distributor, or only for the operator who
   enabled it?
3. Is IP-address exposure to GitHub/Docker Hub/Hugging Face during install worth stating in a
   privacy context, or is it adequately covered as ordinary downloading?
4. (Resolved by engineering: the OpenRouter `HTTP-Referer` now defaults to
   `https://github.com/attevon-llc/OpenTranscribe`, `OPENROUTER_HTTP_REFERER` in
   `backend/app/core/settings/settings_providers.py`. Counsel to confirm that is acceptable.)
5. Should this statement carry a disclaimer that operators who modify the software are
   responsible for their own data flows?
6. Vertex AI uses the server's Google Cloud identity, not a per-user account. Is the
   operator-acknowledgment wording on third-party providers enough, or does the annex need to say
   who is the customer of record with Google?
7. The PII floor for remote LLMs is on by default but an administrator can switch it off. Does the
   Software's wording about "masked before leaving the deployment" need to say it depends on that
   setting and on the PII detectors finding the text (they can miss PII, and are English-only for
   PII and profanity)?
