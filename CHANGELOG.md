# Changelog

All notable changes to OpenTranscribe will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

The December release: the 0.8.0 engine, live transcription and playback work, and the 0.10.0
bring-your-own-model and transcript-import work, on top of 0.7.0. Upgrading from 0.7.x: read
[Upgrading to 0.8.0](docs-site/docs/operations/upgrading-to-0-8-0.md) first. The voiceprint
upgrade is one-way: back up the database and snapshot OpenSearch before you upgrade. Database
revisions `v473` to `v495`.

### Added

#### Engine
- `ot-engine`, a Rust service in every stack (dev, prod, nginx, PKI, offline, lite), is the only processing path for media and ML: decoding, transcription, speaker detection, voiceprints, forced alignment, search embeddings, reranking, personal-data and toxicity detection, live sessions and playback. There is no Python fallback; a missing or not-ready engine fails a job visibly. New image `davidamacey/opentranscribe-engine`, services `ot-engine`, `internal-rpc` and `minio-init`, overlays `docker-compose.engine-gpu.yml` and `docker-compose.engine-sweep.yml`, and the `./opentr.sh engine` command (`healthcheck`, `selftest`, `config print --effective`, `models pull|verify|convert|status`). Docs: [Engine](docs-site/docs/operations/engine-preview.md).
- Native Whisper on CUDA and on the CPU (`native.device = "cpu"`), with batched decode, a cuBLASLt algorithm planned per row count so a file's transcript does not change with what runs beside it, GEMM tuning persisted per device, and an optional INT8 encoder export (default stays f16). NVIDIA Parakeet TDT 0.6B v3 and v2 on the same engine; the `Auto` setting picks Parakeet for a language it covers after a Whisper language check, and Whisper otherwise. Parakeet filler words are dropped by default (verbatim is an admin setting).
- Speaker detection by the engine's implementation of the `pyannote/speaker-diarization-community-1` pipeline (speakrs) for any number of speakers, boundary smoothing and resegmentation, and speaker clustering by threshold-graph components.
- Optional CTC forced alignment of word times (wav2vec2, per language, admin setting `engine.forced_alignment_languages`, off by default) and re-alignment of an edited segment through `Media.Align`.
- Text models in the engine: BERT and MPNet embeddings, the cross-encoder reranker, GLiNER personal-data detection with Presidio-compatible recognizers on a Rust spaCy port, the toxicity classifier, speaker gender, and sentence splitting, Snowball stems and stopwords. They replace the in-process Python models.
- A VRAM governor: every model leases memory from one budget, idle models are evicted (background first, live last), a job that cannot fit is refused before it decodes with the figures, and the card's other processes are followed through NVML. Six GPU profiles and a CPU profile, selected by the card's name and memory; `server` and `desktop` CPU budgets; per-role health in the UI.
- Standard APIs: OpenAI-compatible `/v1/audio/transcriptions`, `/v1/embeddings` and `/v1/models`, Open Inference Protocol v2 over REST and gRPC, Kubernetes startup, liveness and readiness probes, and Prometheus metrics.
- Models are pinned by sha256 in `engine/models/manifest.toml` and provisioned by `scripts/download-models.sh`; the engine is not ready until they verify. A model published under its own licence is gated on a recorded acceptance (`v481`). No Hugging Face token or account is needed.
- Media work in a sandboxed FFmpeg child: probe, WAV, waveform peaks, multipart stitching, WebP thumbnails, audio-only export, subtitle muxing (U-14), and audio redaction. The backend no longer starts ffmpeg.

#### Live transcription
- Browser microphone capture streams to the engine, which re-decodes windows on Parakeet or Whisper and shows text with speaker turns as it is spoken, with a live captions view. The session is saved and handed to the normal batch pass, which replaces the draft. A lost connection is recovered from the browser's own recording (`POST /api/live/sessions/{uuid}/recover`, automatic after about a minute), and abandoned sessions are swept. Online diarization with voice-match suggestions that a person confirms, live speaker naming, and confirmed identities carried to the batch transcript. Migration `v480`. Docs: [Live transcription](docs-site/docs/user-guide/live-transcription.md).

#### Playback
- On-demand HLS playback (replaces the stored `.playback.m4a` renditions): a browser-playable original is served as is, otherwise the engine copies or transcodes while you watch, GPU-first (NVDEC decode, `scale_cuda`, NVENC) with a CPU fallback per session, leases from the VRAM governor and live sessions first. Admin settings for the maximum height, the encoder, and keeping converted copies ahead of time. Migration `v482`. Docs: [Playing media](docs-site/docs/user-guide/playing-media.md).
- Word highlight and click-to-seek, follow-playback with a resume pill, a speakers timeline, ordinal speaker colours, uncertain words behind **Show uncertain words**, caption size, focus mode, single-key shortcuts, a per-file stage waterfall and `GET /api/files/{uuid}/stage-timings` (`v478`).

#### Bring your own model, import and export (0.10.0)
- LLM providers are one registry; **Groq**, **Google Gemini** (OpenAI-compatible layer; use a paid key), **Google Vertex AI** (the server's Application Default Credentials, no API key) and **Tinfoil** (the server does not verify the enclave attestation) join the existing ones. Settings, AI & Chat has **AI connections**: an add-connection stepper (Provider, Connect, Model, Test, Save) with a closed set of failure reasons, connection cards with a local or cloud badge, health and 30-day usage with estimated cost, **Replace API key**, Disable/Enable, and a default connection. **Models for each task** assigns a connection to Summaries, Chat, Speaker suggestions, Topics and Personal data detection. Migrations `v490` to `v492`, `v495`. Docs: [Bring your own model](docs-site/docs/features/bring-your-own-model.md).
- Note templates (meeting, stand-up, one-on-one, interview) and the envelope that records which template and text made a summary (`v493`); a second summary is refused while one is queued.
- Transcript export JSON v2 (`schema_version: 2`, schema at `https://docs.opentranscribe.app/schemas/opentranscribe-transcript-v2.json`), round-trippable, and Markdown and JSON exports include the AI summary (`include_summary`, default true), masked like the transcript.
- Transcript import: `POST /api/imports/transcript` and `GET /api/imports/formats` bring in SRT, WebVTT, SBV and OpenTranscribe JSON v1 and v2 as a file with no media (8 MiB, `TRANSCRIPT_IMPORT_MAX_BYTES`); `GET /api/files?imported=` filters them (`v494`). Docs: [Transcript import](docs-site/docs/features/transcript-import.md).

#### Speakers, privacy and security
- Voiceprint upgrade at boot: the first start detects a legacy speaker index (`speakers_v3`, `speakers_v4`, `speakers_v3_backup`) and re-computes every voiceprint with the engine into `speakers_v5` in the background, with an admin page (pause, resume, throttle), a review queue and a `needs sample` state for profiles that lost every voice. A fresh install starts nothing. Speaker-index writes refuse vectors from any other model. Migration `v479`. **No rollback** past this upgrade.
- Service tokens for API clients (#1393): a super admin creates a service account and issues `otst_` bearer tokens with the scopes `media:submit`, `media:read` and `media:delete`, a mandatory expiry, a rate limit and an in-flight cap; seven routes accept them and every other route refuses them. Migration `v473`. Docs: [Service tokens](docs-site/docs/authentication/service-tokens.md).
- Redaction can mute or tone the audio of redacted passages (#1196 phase 2) in what a person plays and downloads, with an admin mandate.
- Which ASR task ran is recorded on the file (`media_file.asr_task`, `v484`).

#### Search, models and operations
- Search: vector spaces per tenant with tenant moves and rollback (`v476`, `v477`), versioned chunk indices with an atomic alias swap and a durable run record (`v475`), phrase, exclusion, `OR` and field operators, query-scoped facets, synonyms, did-you-mean, a find bar that lists every match in a file, and an optional text-embeddings-inference server (`--with-embeddings`). The default search embedder is the engine's `/v1/embeddings`.
- Chat records which recordings each answer drew on and keeps, withdraws or hides answers whose source was destroyed (`v474`).
- Local model catalog: licences, recommended picks, a `hosted` profile (`asr.model_catalog_profile`), an acknowledgement before a restricted-licence download, and an `openai_compatible` bring-your-own ASR provider.
- Release pipeline: the engine image is built, scanned (Trivy), pushed and indexed like the backend; per-scan Trivy cache.

### Changed
- **Behaviour change:** text sent to a **remote** LLM provider is masked for personal information even when the user has content redaction off. The setting `redaction.mask_pii_for_remote_llm` ("Mask personal information before remote LLM providers", Settings, Privacy & Redaction, Redaction Policy) is on by default, and a file's first summary for a remote provider waits for its PII scan. Local models are unaffected. A super admin can turn it off.
- **Behaviour change:** **Google Vertex AI** connections can be created, edited and tested by administrators only (the identity is the server's); an administrator can share one.
- **Behaviour change:** the AI personal-data detector refuses a remote LLM: it makes no call and the detection is skipped, and the task menu offers local connections only.
- **Behaviour change:** a GPU too small for Whisper is refused for transcription with the reason; hybrid mode (CPU transcription beside GPU speaker detection) is gone. CPU-only installs and the per-file Fast model (tiny or base) run on the engine's CPU backend, and the model must be downloaded first (409 `local_model_not_downloaded`).
- **Behaviour change:** under the default **Auto** engine setting a file in a language Parakeet covers is transcribed by Parakeet; the Whisper language check runs first.
- **Behaviour change:** Arabic stems and stopwords come from Snowball in the engine, not NLTK's own port, so Arabic search and keyphrase results can differ from 0.7.0.
- **Behaviour change:** a live session that an administrator switches off keeps no engine archive; the browser's backup and **Recover** is the only copy. A file under a legal hold refuses recovery.
- **Behaviour change:** Markdown and JSON exports include the AI summary by default, and the JSON export is schema version 2.
- **Behaviour change:** recordings shorter than about 10 seconds, or a speaker heard only in the last padded chunk, can get a skewed voiceprint (the same as pyannote).
- FFmpeg 9.1 "Gauss" (was 8.1.4), built from the signed release with only what the app uses (`backend/docker/ffmpeg.sh` `REQUIRED_*`; the build fails when code names a missing component). The engine image's build has no network protocols and no OpenSSL; the backend images keep HTTP(S) for presigned URLs. NVENC (`h264_nvenc`; driver 570 or newer, container capability `video`) is built in; hosts without a GPU run the same binary. FFmpeg 9.1's native AAC encoder defaults to the new `nmr` coder (`-aac_coder fast` is unchanged). The OpenVEX statements record CVE-2026-135736 and CVE-2026-135743 as `not_affected`.
- Diarization, voiceprints and search embeddings use one speaker space (`speakers_v5`); the installer, `opentr.sh` and compose no longer write or pass `TORCH_DEVICE`, `COMPUTE_TYPE` or `BATCH_SIZE`, and the engine picks device, precision and batching from the card.
- Every launcher and the installers create the engine's internal secret (`./secrets/ot_engine_internal_secret`) and the live-session token key pair when they are missing; `docker compose up` fails without the secret file.

### Removed
- Speaker-count inputs `min_speakers`, `max_speakers` and `num_speakers` end to end (engine API, backend, settings, API, UI), the `MIN_SPEAKERS`, `MAX_SPEAKERS` and `NUM_SPEAKERS` variables and the speaker prompt-behaviour setting. Diarization detects any number of speakers itself, and `v483` drops the stored values.
- The Python ML and media stack: WhisperX and faster-whisper, CTranslate2, onnxruntime, in-process PyAnnote and its model manager, PyAV, `ffmpeg-python`, `pyexiftool` and exiftool, the Python CPU Whisper path (`transcription.cpu_transcribe`, its queue and `PRELOAD_CPU_WHISPER`), NLTK, the diar-native sidecar and its `DIAR_NATIVE_*` variables, the `--with-engine` and `--no-engine` flags, the `gpu-transcribe` and `gpu-diarize` workers and `docker-compose.gpu-split.yml`, the in-app Hugging Face token service (every model is ungated), and the manual v3 to v4 speaker-embedding migration (replaced by the voiceprint upgrade). `v486` drops the CPU-Whisper cold-start column and the stored token. `media_file.translated_text` is dropped (`v484`). The images no longer build PyAV. The full set of removed variables is in [Upgrading to 0.8.0](docs-site/docs/operations/upgrading-to-0-8-0.md#removed-settings-and-flags).
- Environment variables that nothing reads any more: `TORCH_DEVICE`, `COMPUTE_TYPE`, `WHISPER_COMPUTE_TYPE`, `BATCH_SIZE`, `GPU_DEFAULT_BATCH_SIZE`, `DIARIZATION_MODEL`, `WHISPER_HYBRID_MODE`, `WHISPER_HYBRID_CPU_MODEL`, the `GPU_VRAM_*` and host-memory admission settings, `ENGINE_DIARIZER_BACKEND`, `NLTK_OFFLINE` and `PYANNOTE_METRICS_ENABLED`. An old `.env` still loads.
- ML Commons model provisioning (FD-7): the app no longer downloads an OpenSearch neural-model artifact, registers one over `file://`, or mounts `/ml-models`; `download-models.sh` has no `opensearch` group, `DOWNLOAD_ALL_OPENSEARCH_MODELS` and `OPENSEARCH_MODELS` do nothing, and the offline packages no longer ship `models/opensearch-ml`. `SEARCH_EMBEDDING_PROVIDER=opensearch` and the upgrade fallback stay, but only adopt the model your cluster already has; a cluster with none reports neural search `degraded` and points at the engine. The admin Register action is unchanged.
- The stored `.playback.m4a` renditions (retired and backfilled to playback profiles).

### Fixed
- Edited segments were never re-aligned: a cleared word list stored as JSON null (not SQL NULL) hid them from the re-alignment job. A segment text edit also clears the word timings it made stale, and a segment edit that would write the redaction mask over the original is refused.
- LLM egress used the display mask style on the summarization, speaker-ID and topic paths: the blur style wrapped the original text and first-letter leaked a character. One egress style is used, and every chat egress path applies the remote floor.
- `/playback-session` served the unmasked original to a reader whose audio is masked (now `409 audio_masked`), and burned-in subtitles were muxed over the original audio instead of the masked copy.
- Live: a live identity carried to a file restarts the profile's retention clock (a voiceprint could expire mid-use); a close frame lost when an audio frame was in flight at revocation; a revoked session's archive is aborted and orphaned archives are swept; live state is cleared when the signed-in user changes.
- Engine: ASR window results arriving out of order no longer fail a job; Parakeet stages under the writable spool, not the read-only scratch root; `audio_stream_index` null opens track 0; `libcublas.so.13` ships beside `libcublasLt`, so device text roles load; stored S3 sources reach the engine through an internal presigned URL; the speakrs and gender-classifier leases follow measured sizes; a decoded file with no speech reports its language as in 0.7.0.
- A voiceprint centroid as the top kNN hit no longer hides a real speaker match, and voiceprint erasure no longer reports success when the OpenSearch delete failed.
- A file that a caller cannot open answers 404 on every file route; a recovery pass never marks a file completed without its transcript; unbounded ingest downloads are bounded by the tenant byte ceiling.
- Browser audio extraction (FFmpeg.wasm) loads again: the core is linked optimised and a stale or unloadable core is rebuilt (also backported to the 0.7.x branch).
- A stored waveform is served and media is never decoded in the request; thumbnails encode as WebP; the engine's playback cache is purged when a file's media is deleted.
- A speaker heard only in a recording's last partial 10 s chunk, or in a recording shorter than 10 s, got a distorted voiceprint: the speaker embedding averaged the chunk's zero padding into its filterbank normalization (a held speakrs patch, U16, normalizes over the real audio only). The engine reports a new voiceprint identity, and voiceprints stored by an earlier 0.8.0 build are re-computed by the voiceprint upgrade.

### Security
- `GET /api/llm-settings/config/{uuid}/api-key` is removed: it returned a saved LLM API key in the clear to the configuration's owner, and the config modal used it only to pre-fill the field. Discovery, the connection test and real use read the stored key on the server. The key is write-only: editing shows "API key saved" with **Replace key**, and a blank key leaves the stored one. The admin protected-media-source responses return `has_password` instead of the password. A script that read keys back must keep its own copy.
- Remote LLM egress is masked by default (see Changed); the LLM redaction detector never receives text for a remote model.
- HLS playback tokens are redacted from the uvicorn access log and from the nginx `/api` access log; the token routes are listed public with the reason (128-bit HMAC tag, file-bound, six-hour expiry, access re-checked per request, uniform 404).
- The nginx `/engine` live-socket proxy only forwards to the engines it lists, the engine reads its secret from a file mount (never an environment value), and live archives are written by a least-privilege MinIO user limited to `live/`. Live tokens are Ed25519, one-use at the engine, and kept out of the JWT owner.
- Live sessions and recovery are refused for a held file; erasure counts and purges the engine's live archive and checkpoints; reissue and recovery are limited per user.
- Service tokens and the `otst_` prefix are resolved before the external-verifier seam (see the service-token entry above); `serde_json` 1.0.157 for RUSTSEC-2026-0649 and -0650.

## [0.7.0] - 2026-11-28

Upgrading from 0.6.1: read [Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md)
first. Items marked **Action** can stop an existing install until you adjust a setting.

### Added
- Tags: `GET /api/tags/similar?name=` answers the existing tag a typed name most likely means (or `null`); the file tag editor asks it for its "did you mean" prompt instead of running its own copy of the similarity rules. A failed check now blocks the create and reports the error. Frontend tag and protected-media types are generated from `backend/openapi.json` (`npm run generate:api-types`) and a push-stage hook fails when they drift.
- Published container images are signed: `publish` signs each `vX.Y.Z` index by digest (the digest it checked) with a project-held cosign key (every platform image included) and attaches each leg's CycloneDX SBOM as a signed attestation; `smoke` verifies the signature of each index digest and then pulls and runs that same digest, never the tag, and `promote` verifies and copies one digest to `:latest`, then verifies `:latest` (a signature belongs to the digest). Signatures go to the public Sigstore transparency log (the digest, the signature and the public key, no identity), so users verify with plain `cosign verify --key` and cosign v3 or later. `publish` and `docker-build-push.sh` in push mode refuse to start without the key. The same cosign key pair, variables (`COSIGN_KEY`, `COSIGN_PASSWORD`), pinned cosign and keyring (`security/keys/*.pub`, edited with `scripts/release/signing-keys.sh`) now also sign the update file list, with one key rotation procedure for both; the openssl-format key, `RELEASE_SIGNING_KEY_FILE` and the second signature asset are removed. New: `scripts/install-cosign.sh` (pinned release, checksum-verified), `scripts/lib/image-signing.sh`, and the page [Verify our container images](docs-site/docs/operations/verify-images.md); the owner steps are in the releasing guide.
- Signed update downloads: each release publishes `release-artifacts.sums` (SHA-256 of every manifest file, from git at the tag) with an ECDSA P-256 signature, and `setup-opentranscribe.sh` and `opentranscribe.sh update-full` verify it with a public key embedded in the scripts (`openssl dgst -sha256 -verify`, FIPS-approved, no download of a verifier) and refuse any file that is unlisted or differs, failing closed. Files are staged and verified first and installed together only when all pass; `update-full` refuses a signed release older than the last installed one unless `--allow-downgrade`. Override for branch installs and releases before 0.7.0 (no signed metadata): the per-run flag `--allow-unsigned`, never accepted for an invalid signature or a hash mismatch. The public keys live in `security/keys/*.pub` (shared with the image-signing key pair) and the embedded keyring is generated from them. Release side: `scripts/release/sign-artifacts.sh` (called by `finish`, fails closed without `COSIGN_KEY`), `signing-keys.sh` (add-public, remove, check, sync) and a two-key rotation window; new criteria `signing-keyring-ready`, `release-signing-key-configured`, `release-artifacts-signed` and `signed-install-verified` (the published assets are installed with no override before the release branch is merged). Owner step (generate and commit the public key) in the releasing guide. Also fixed: `verify-install-paths.sh` ran the installer's download loop without `fetch_release_manifest` / `download_manifest_artifact`.
- Visual baselines are photographed against neutral, licensed content (#43): `update-visual-baselines.sh` no longer seeds the benchmark recordings; it imports the five public-domain demo-bundle items named in `scripts/e2e/visual-seed-corpus.json` with their precomputed transcripts (no transcription), from the bundle in `DEMO_SEED_BUNDLE`, pinned to bundle version 2026.11.1. New `python -m app.scripts.demo_seed subset` validates and writes such a slice, and `import --if-empty` leaves an account that already owns files alone. Sidecars record `corpus_id`, `corpus_version` and `bundle_version`. Fixed: the lifecycle tests' sidecar case failed because its harness never sourced the provenance library.
- Test helpers no longer outlive a killed run: the mock LLM subprocess started by the `mock_llm_url` fixture exits when its pytest process is gone (opt-in `--exit-with-parent PID`), and `throwaway-pg.sh` reaps `ot-testdb-*` containers older than 6 h whose recorded creator pid no longer exists.
- Visual baseline wrapper: `update-visual-baselines.sh` now checks the free memory of the capture GPU before the stack starts and refuses with exit 3, naming the compose projects holding the card, instead of failing 15 minutes later with CUDA OOM on every seed file (`--dry-run` reports only).
- Release rehearsal: Scenario C ends with a demo leg (`lite-demo-overlay`, blocking) that starts `docker-compose.demo.yml` on the lite stack's own images (no rebuild, no pull) and asserts frontend healthy, `/api/health` 200 and a write refused with `demo_read_only`; a release can no longer ship a demo frontend that crash-loops.
- Mutation survivors of `lockout`, `lockout_store` and `password_policy` (MUTKD, #1373): 39, 28 and 22 survivors triaged; 78 killed by caplog tests on level, logger name and key phrase of the lockout and password-history audit lines, each shown red on a mutated tree; baselines are now the reasoned equivalents only (1, 3 and 3). The per-survivor file:line block is also printed to the console, not only appended to the module log.
- Mutation survivors of `dependencies` and `external_token` (MUTKA, #1373): 62 and 12 survivors triaged; 64 killed by new call-contract tests (`end_read_transaction` arguments, optional-auth admission, role and revoked-token log values, overload re-raise, traceback on swallowed errors, sync-failure log, proxy revocation reason), each shown red on a mutated HEAD tree; the equivalents are reasoned in `scripts/mutation-baselines.tsv` (baselines 6 and 4).
- Mutation testing: 53 of the 61 `lifecycle_gates` survivors are killed (optional-auth admission wiring, banner cache and failed-read fallback, audit defaults); the baseline is now the 8 reasoned equivalents, and `_banner_requirement`'s `or`->`and` mutant, documented as equivalent, is not.
- Mutation survivors of `session`, `spans` and `security` triaged (MUTKC, #1373): 63 killed with red-then-green tests (degraded-store and corrupt-span log lines asserted by level, logger and key phrase, Redis client arguments and failure report, SCAN batch hint, cleanup batch and its warning, state truncation in logs, the fail-closed `MalformedSpanError` paths, `before_hash`), the other 32 are equivalents, listed per mutant in `scripts/mutation-baselines.tsv`; baselines are now session 5 (was 46), spans 10, security 17 (was 19).
- Mutation survivors of `lockout_store` and `password_policy` confirmed by a live mutmut run (MUTKE, #1373): 7 more killed (reuse-warning text, history counters, a deleted key's deadline), each red on a mutated tree; a timing-flaky test (`test_the_minimum_age_still_applies_after_that_first_change` reused a token its own password change had revoked) no longer aborts the run or kills mutants without an assertion; survivor file:line is now printed on the `--parallel` console and at the end of a serial run, and its fixture is committed (a `*.log` name had kept it out of git).
- Fixed: the `run-mutation-tests.sh --parallel` isolation probe imported app Settings on the host, where `TEMP_DIR` defaults to the container path `/app/temp`, and failed with rc=3 "nothing was mutated". The probe now gives its subprocess a throwaway `TEMP_DIR` and reports the child's stderr on failure.
- `run-mutation-tests.sh --fresh NAME` targets a `--fresh` stack through the shared stack-target resolution (it used to need `COMPOSE_PROJECT_NAME` exported). Fixed: `tests/stack_preflight.py` located the repo root with a fixed `parents[2]`, which resolves to `backend/` under mutmut's `backend/mutants/` copy, so every mutation run died with "failed to collect stats, runner returned 3"; it now searches upward for `scripts/lib/stack_target.py`.
- Load harness (LFH): the summary export asks only for `md` (the endpoint's one format) and the team lead queues `pdf`/`docx` through `POST /files/{uuid}/export/document` (write-tagged, low weight, contract-tested against the request schema) and `add_media` accepts 409 for held files; the sampler's pool capacity is `UVICORN_WORKERS x (size + overflow + 1)` over non-idle connections; `mock-slow` first token is judged after its 45 s delay; memory is judged by the second-half slope; `holders.csv` records who holds transactions or waits on locks; host pressure rows, worker logs and full `pgss` text with `queryid` join the run directory; the seed gaps are documented.
- `run-mutation-tests.sh --parallel [--modules a,b] [--jobs P]` runs mutation modules concurrently on ONE `--fresh` stack: a Postgres database per module (copied from a template migrated by `app.startup.migrate`) and a Redis DB index per module, with an isolation probe (positive controls), a connection-budget preflight, and `--compare-verdicts A B` to diff two runs mutant by mutant (`scripts/lib/mutation_isolation.py`). `verify_survivor` moved to `scripts/lib/mutation-verify.sh` (file-size cap).

- `scripts/release-tests/isolated-prod-env.sh` runs the prod+PKI check and the prod `--lite --demo` check against a generated, production-grade `.env` (`.env.example` plus generated secrets, `et_service_credentials`, KMS auto-encryption on, generated nginx and PKI certs, the host's shared model cache) in an isolated copy of the tracked tree and a `--fresh` project, so neither needs the operator's `.env` and both can run unattended on a CI runner.
- `ensure_nltk_corpora` uses `resolve_backend_image`, so a dev host no longer pulls the 9.6 GB release image (EFFC).
- `download-models.py` runs the diar-native group as a child process overlapping the other groups once pyannote is done, with one manifest and the same exit-1-on-failure contract (EFFC SU1).
- The download, redaction, cloud-asr, NLP and embedding workers no longer wait for `backend: service_healthy` (they still wait for `migrate`); GPU workers, the CPU worker and beat keep waiting because they can run diarization (EFFC B1).
- `./opentr.sh restart-backend --only <service>[,<service>]` restarts just the named containers (unknown names exit 2); the service list lives in `scripts/lib/restart-services.sh` (EFFC D3).
- Stack targeting P5 (EFFE): the remaining 57 guard findings are converted and `PENDING` in `test_stack_targeting_guard.py` is empty, so any new finding fails the guard (sites that only carry a port as data or ship to end users sit in `EXEMPT` with a written reason). `stack_target.py` gains `observed_port`, `observed_container` and `refuse_split` for Python callers and `stack_preflight.stack_port` for pytest. Converted: `run-auth-e2e.sh` (labels and observed ports, a free port for its own PKI container, `-p` project names) and `idp_overlay.py` (`docker compose -p`), the cleanup and auth-config tools (`cleanup-test-data.py`, `cleanup-test-users.py`, `dev-test-auth-config.py` refuse a database and backend of two projects and no longer fall back to the live port), `test-matrix.sh` stage 2 (`healthy` plus `schema-head`), `verify-diar-native-e2e.sh` (mutating scenarios require an isolated stack), the benchmarks (`bench_common`, `bench_parallel`, `e2e_bench`, `run_benchmark.py`, `benchmark_*`, `gpu-profile-test.sh`), the legacy `test-*.sh`, `diagnose-file-integrity.sh`, `reset-retries.sh`, `bulk-processing-cheatsheet.sh`, `speaker-profiles-backup.sh` and `pki/test-pki-auth.sh` (no more `source .env`), `seed-fresh-deployment.sh` (resolves the stack when `BACKEND_URL` is unset), `security-scan.sh` (says which local `:latest` it scans), and ~15 live integration test modules.
- `benchmark_concurrency_sweep.sh` requires `--fresh NAME` and exports `GPU_CONCURRENT_REQUESTS` to `./opentr.sh start dev --fresh NAME`; it no longer edits `.env` or stops and starts the live stack.
- Release rehearsal and release stages assert their stack (STK4): the rehearsal scenarios check EVERY image they run (backend, backend-lite, frontend, docs) against HEAD before `up` and label their local builds with the revision; the live-stack restore refuses (exit 3) from a different checkout than the one that stopped it and names the right `cd <dir> && ./opentr.sh start dev`; Scenario C's teardown waits on `ot-reltest-lite`; `lite-smoke.sh` takes `--fresh/--project/--stock` and matches GPU workers by compose label; the `test` stage requires schema head, bind-mounted code and health on its fresh stack; the PKI leg checks `FLOWER_PASSWORD` and `nginx/ssl` before the image build (`stack_target.py check --no-stack`) and the stack after it; `run-summary-eval.sh` reuses a running vLLM only when its compose project is the target `--fresh` stack.
- Tested equals shipped (TR-P): the `test` stage records the service images it ran and a fingerprint of the tested backend (`tested-images-recorded`), and `tag` refuses unless the shipped host-arch backend leg has the same `pip freeze --all` and `/app` files (`shipped-python-equals-tested`, `scripts/release/image_parity.py`, `steps/tag.parity`).
- `OT_BUILD_HOST_CONCURRENT=true` (default off, `OT_BUILD_HOST_JOBS`, default 2) builds the release host-arch legs concurrently; each leg keeps its own log and must still pass.
- The release `scan` stage stages its reports in the gitignored `.release/<version>/scan-reports/` and never dirties tracked files; `finish` is the one step that copies the publishable reports into `security-reports/`.
- Rehearsal scenario and phase banners print the UTC start and `duration_s`, so the rehearsal's time is measured instead of reconstructed from file mtimes.
- A test-only fix (`backend/tests/**`) no longer re-runs build, scan and rehearse before `tag`: `70-tag.sh` reuses their evidence only when every leg's local image ID equals the one `build` recorded in `legs.tsv` AND `scripts/release-tests/**` is byte-identical, writes `steps/<stage>.reuse`, and never reuses `test` (policy: `evidence_reuse_paths` in `release-criteria.yaml`, with a guard that each reuse glob is in the component's `.dockerignore`).
- `run-e2e.sh`, the e2e fixtures (`conftest.py`, `search_corpus_stack.py`, `test_pki.py`, `test_visual_regression.py`), `styling-ab.sh`, `update-a11y-baseline.py` and `update-visual-baselines.sh` resolve their stack through `scripts/lib/stack_target.py`: observed ports of one compose project instead of `5173 + offset` and the literals 5173/5174, the frontend and backend URLs must belong to the same project, and `healthy`, `code=bind` and the worktree-only `frontend/static/fonts` are checked before any phase (exit 20-28 on failure). The visual suite decides "isolated" from the owning `otfresh-*` project, not from a list of shared ports; a missing `.fresh/<name>.offset` no longer means offset 0.
- `scripts/lib/stack_target.py` (with the sourced `scripts/lib/stack-target.sh`): one library that resolves a stack through compose labels and the ports its containers actually publish, then asserts schema at head, code under test (bind mount or image revision), health, `pg_stat_statements`, container env, gitignored assets and required env, with stable exit codes 20-28 and a one-line `Fix:` reason. `prepare --fresh NAME --pg-stat-statements` loads the extension on a fresh stack (refused for the live, stock and `ot-reltest-*` projects); `./opentr.sh restart-db --fresh NAME` is the supported restart it uses.
- `backend/tests/stack_preflight.py`: pytest refuses to start (exit 3) when the database on `POSTGRES_PORT` belongs to a compose stack whose Alembic version is not this checkout's head; `ST_ALLOW='schema-head=<reason>'` overrides it on the record.
- The load scripts assert their stack through `stack_target.py`: `run.sh` requires schema at head, `code=image`, healthy services and the raised sign-in limit in the backend container, records the checks in `env.txt` and fails when the sampler died; `run_profile.sh` and `build_snapshot.sh` prepare `pg_stat_statements` themselves (no manual README step); `build_snapshot.sh` migrates through the library (exit 22 when still behind, was 4); the load driver takes the stack's observed `BACKEND_PORT` instead of `5174 + offset`.
- A guard test (`test_stack_targeting_guard.py`) fails on a Docker name-substring filter, a hardcoded stock container, a live-port default or a project-less `docker compose -f`.
- Timestamps and `duration_s` for every `--fresh` setup step (teardown, volumes, model seeding, start, library seed, first run, warm-up).
- `run-integration-tests.sh`, `run-dev-tests.sh`, `gpu-scale-smoke.sh`, `run-mutation-tests.sh` and `check-schema-drift.py` resolve the stack they act on (`--fresh NAME`, `--project P`, `COMPOSE_PROJECT_NAME`, or the one live project), use the ports it actually publishes, and refuse a database that is not at this checkout's Alembic head; `check-schema-drift.py` now says "schema not at head, not drift" instead of reporting the missing migrations as drift.
- `run-diarization-gpu-tests.sh` refuses (exit 3) a base image that is not built from this checkout, using the release rehearsal's image-provenance rule.
- Every `run-integration-tests.sh` phase prints a UTC start stamp and `duration_s=`, and `run-dev-tests.sh` logs the duration of each overlay start.
- `run-dev-tests.sh --print-overlay-flags` prints only the `--with-*` flags a phase set needs. The release `test` stage uses it to start its fresh stack with every overlay once, so the two `run-dev-tests.sh` calls recreate nothing (about 3 to 4 minutes saved).
- `run-dev-tests.sh --overlay-only` runs only the tests marked `overlay_gated` (watch-sources e2e, mock-ASR lite mode) with their overlays up, and the pre-release matrix leg `2a-overlays` uses it instead of repeating the whole backend gate.
- `release.sh --host-arch-only` (`RELEASE_HOST_ARCH_ONLY=1`) builds, scans and rehearses only the host-arch legs as a recorded exception; `publish` and `promote` refuse such a build.
- E2E for the mobile drawer's focus (enters on open, trapped, returns to the toggle on close and on Escape), the gallery Process and Organize menus at 1180 and 390 px, and `search` and `chat_answer` visual-regression surfaces (baselines come with the screenshot pass) (#1282).
- CI caches apt archives and the mypy cache and skips the frontend-only pre-commit hooks on a PR that does not touch the frontend (#1099).
- The release `test` stage runs the first-run wizard e2e on its fresh stack before anything dismisses the wizard, as the blocking criterion `first-run-wizard-e2e` (#1366).
- The assert-inert checker reports NOT MEASURED for fewer than 300 modelled routes or an unresolved import and fails on MUTATING and INGEST beat entries unless `DEMO_MODE` publish refusal is probed; `demo-reset.sh` (so `demo-upgrade.sh` too) aborts with nginx closed on a non-zero exit (#898).
- Prometheus alerts `HttpServerErrorRate` (5xx share above 5% for 10 minutes) and `BackupStale` (no successful backup in 36 hours), with promtool fire and quiet cases (#791).

- **Data safety.** Deleting a file moves it to a **Trash** page (restorable for 30 days; an administrator sets 1 to 90 days under Settings > Data & Storage > File Retention). `DELETE /api/files/{uuid}` keeps its route and 204 answer but no longer destroys the file. You can hide files from your own views without deleting them (Organize > Hide from my view).
- **Legal holds.** Administrators place a hold on files or a whole collection without taking them down (Settings > Legal holds, the gallery selection, or a file's page; `/api/admin/holds`). A held file keeps its transcript, speakers, title, summary, topics, tags and collections exactly as they were; held files show a badge, a gallery filter and a collection, and the page explains what is blocked. See the Legal holds user guide.
- **Organizations.** An organization has an owner who can hand it to another administrator. Member and organization erasures are scheduled (72 hours by default, 24 to 168), listed under Settings > Scheduled erasures, cancellable, and need the admin's password or authenticator code. When a member's account is deleted their organization files, speakers, profiles, collections, prompts and vocabulary are first handed to an administrator.
- **Grace period for a removed member's personal files.** Removing an account that belongs to an organization hands the organization's content to an administrator, switches the account off and erases its personal files after `gdpr.removed_member_grace_days` (default 14, 0 to 21; 0 keeps the immediate erase). An administrator can restore the account in that window (Settings > Privacy & Redaction > Removed members, `/api/admin/removed-members`); legal holds still win and the same four erasure notices are sent.
- **Erasure notices.** The admins of an organization, and the member for a member erasure, are notified when an erasure is scheduled, 24 hours before it runs, when it is cancelled and when it completes (in-app, plus email when mail is configured).
- **Speaker identity history.** Every change to a speaker's name, profile link or suggestion is kept in an append-only history.
- **Audio track and language.** Pick which audio track of a multi-track video is transcribed and see a language mismatch notice; force the transcription language when reprocessing.
- **LLM spend caps.** Optional per-user daily and per-instance monthly token limits (Settings > AI usage), a usage view with estimated cost, and a metered path for every AI call, and an administrator table of tokens and estimated cost per user (Settings > AI usage, `GET /api/admin/llm-budget/users`). Off by default.
- **Public read-only demo mode** (`DEMO_MODE=true`): a "Try the demo" sign-in, write requests refused with `403 demo_read_only`, a seed catalogue of English recordings, and a runbook. Off by default.
- **Anonymous usage report**, off by default and a double opt-in (`DO_NOT_TRACK=0` in `.env`, then a super admin turns it on). Receiver settings are `OPENTRANSCRIBE_TELEMETRY_PROJECT_KEY` and `OPENTRANSCRIBE_TELEMETRY_ENDPOINT`; with no key nothing is sent. It is forced off in offline, PKI and FIPS deployments, `OPENTRANSCRIBE_TELEMETRY_DEBUG=true` logs the report instead of sending it, a one-time first-login prompt offers it to the super admin (when allowed), and `TELEMETRY.md` at the repo root summarises what is and is never collected.
- **Monitoring.** Tested alert rules (including a stuck governance outbox), Alertmanager and a node exporter in the monitoring overlay; `/metrics` aggregates every API worker and reports database pool use; `/health/ready` no longer fails because a replica is busy.
- **Scale and sizing.** A Scaling and Sizing guide, a concurrent-user load test (`scripts/perf/load/`) and a scale seed. The API runs `UVICORN_WORKERS` processes (default 2). The load test models five realistic roles (researcher, speaker curator, team lead, status poller, watcher tab) with search and chat phrases drawn from the library, and has `knee`, `waves`, `herd`, `hot-file`, `egress`, `leak`, `soak-8h` and `soak-24h` shapes (the long soaks are ready, not routinely run); its limits are now the issue's SLOs (read p95 300 ms, write 500 ms, 0.1% errors) plus search, deadlock and cross-tenant checks; `COMPOSE_PROFILES=load-monitoring` with `--with-monitoring` adds Postgres, Redis and cAdvisor exporters.
- **Operations tooling.** `./opentr.sh backup` and `restore` accept `--fresh <name>`; `./opentr.sh start prod --fresh <name>` runs an isolated production stack; `scripts/test-lan-install.sh` checks a LAN HTTPS install from a laptop; `python -m app.scripts.reverify_identity_sources` re-checks speaker names the 0.6.0 upgrade marked as voiceprint-made; a super admin can run `POST /api/admin/privacy-policy/purge-reverify`; `scripts/release-tidy.sh` cleans up after a release.
- **Settings and admin UI.** The YouTube download policy, default voice-activity settings, organization redaction floor, fair-sharing limit and private MediaCMS hosts are admin settings; the Auth Email page has a "Test connection" button; plain admins see the "email not set up" notice on the Invite form (`GET /api/admin/email/readiness`).
- **Accessibility and i18n.** The interface language picker marks non-English languages as machine-translated; a Third-party licenses page documents non-permissive dependencies.
- **Release e2e coverage.** New browser tests for the file-detail Export, Download and Reprocess controls at 1180 and 390 px, and for chat answer rendering (markdown, code with copy, KaTeX) and the answer-length setting against the mock LLM; a post-processing test that summary and topics finish `done` with the LLM on; the missed-frames notification test now runs on a real upload with a control run that keeps the frames; a `chat-answer` screen for the visual baselines; derived mutation baseline rows for the four split auth modules (replaced by the next mutation run).
- `python -m app.scripts.demo_seed export --bundle <dir> --manifest <manifest.json>` (#628): writes a seed bundle's `transcripts/<item>.json` from a stack that processed the manifest's media, in the shape `validate` and `import` read.
- `guard-nuia` (push-stage pre-commit hook, `frontend/tsconfig.nuia.json`, `scripts/guards/check_nuia_ratchet.py`): `noUncheckedIndexedAccess` over the frontend, production code held at zero errors, `*.test.ts` files baselined per file (927 errors in 199 files) until they are converted. Also run by `scripts/lane-check.sh`.
- `guard-deptry` (push-stage pre-commit hook, `backend/deptry.toml`): fails on Python packages that are imported but undeclared, declared but never imported, only transitive, or dev-only. Every ignore in the config carries its reason.
- `npm run check:i18n` now also fails on an English key that no source file references (`frontend/scripts/check-i18n-unused.mjs`, allowlist in `i18n-dynamic-prefixes.json`), and the untranslated-copy test flags any English word left in the Arabic, Russian, Japanese, Korean or Chinese locale unless allowlisted with a reason.
- Type-aware frontend linting (`npm run lint:types`, push-stage `eslint-typed` hook): typescript-eslint's `no-floating-promises`, `no-misused-promises`, `await-thenable`, `require-await` and `switch-exhaustiveness-check`, all errors with no baseline. knip and madge now also run as the push-stage `guard-knip` hook.
- The frontend coverage floors are enforced in the local commit gate as well as CI, and were raised to the measured coverage (lines 74.1, statements 72.8, functions 71.5, branches 67.7).
- Frontend CSS linting: Stylelint (`stylelint-config-standard`, Svelte `<style>` blocks via `postcss-html`) as `npm run lint:css` and two pre-commit hooks (staged files at commit, whole tree at push), ratcheted per file so existing `no-descending-specificity` debt can only shrink.
- Shared `ui/Banner` notice (info, success, warning, error, neutral; `role="alert"` for errors, `role="status"` otherwise; each tone has its own icon and an inline-start accent bar), and a single global `.sr-only` utility. `ui/Spinner` takes an optional `label` and is otherwise hidden from assistive tech; status badges (`ui/Badge`, sizes `sm`/`md`) and settings empty states (`ui/EmptyState`) replace their local copies, which unifies badge radius and padding.
- Shared button variants (`.btn-sm`, `.btn-lg`, `.btn-success`, `.btn-ghost`, `.btn-link`, `.btn-danger-outline`, `.btn-icon`) and a `ui/Button` component with busy and icon-only handling.
- `i18n-parity` pre-commit hook: a commit that touches only `frontend/src/lib/i18n/locales/*.json` now runs the key-parity check locally (the `frontend-check` hook's type filter has no `json`, so such a commit used to fail only in CI).
- `guard-unused-css` ratchet (push stage): a global class defined in `frontend/src/styles/*.css` or a component `:global(...)` selector that no frontend source references fails the gate; classes rendered by highlight.js, the date picker and the range slider are allowlisted with reasons.
- `contrast-usage.test.ts`: WCAG 2.2 AA contrast for every colour/background token pair the stylesheets actually put in one rule, and for every text-role token on the base surfaces, so a new pairing is checked the day it is written; `consistency.test.ts` now rejects a status or brand fill token used as a text colour.
- `scripts/lane-check.sh`: every fast whole-tree guard (duplicates, hidden-mypy, style-literals, unused-css, suppressions, vulture, svelte-unused, nuia, api-boundary, raw-env, ruff-ratchet, i18n parity, audit-tests, frontend test:audit) in one parallel command with a PASS/FAIL line each. Each guard runs its pre-commit hook's own entry (read by `scripts/lib/precommit_entry.py`), so the two cannot drift; it never stashes the worktree.
- The root test `conftest.py` and the scratch-repo scripts (`mypy-hook-negative-control.sh`, `safe-precommit-selftest.sh`) clear every variable `git rev-parse --local-env-vars` lists, so a `git init` in a scratch directory under a pre-commit or pre-push hook can no longer act on the real repository (githooks(5) exports `GIT_DIR`); `test_git_local_env_scrub.py` guards it.

### Changed
- Chat cross-encoder reranking (`chat.rag.rerank_enabled`) is now off by default by default: the project's evaluation shows more candidates for the reranker made ranking worse, no answer-quality gain was measured, and it costs 3-16 s of CPU per answer. A value an administrator saved is kept (no migration); an install that never saved one gets the new default; turn it on in Settings, Chat, Advanced features. See [RAG evaluation](docs-site/docs/developer-guide/rag-evaluation.md).
- `GET /api/system/config/protected-media-auth` now declares a response model (`ProtectedMediaAuthConfig`, with `AuthField` entries) in the OpenAPI schema; the JSON it returns is unchanged.
- LDAP configuration reads `settings.LDAP_USE_TLS` directly instead of through `getattr` with a default.
- Audit events are no longer indexed into OpenSearch on the request thread (load-test finding "audit M8"). Every event `audit_logger.log` writes is committed to the `audit_outbox` table (one INSERT on a small pool of its own, before the request returns) and delivered by the outbox relay, now one bulk request per batch of 100, woken right after the event is recorded and retried every minute by `audit.outbox_relay`; a slow or down OpenSearch costs a request nothing, and an event is not lost because OpenSearch is slow or down (if the outbox write and the synchronous index both fail with the fallback file off, the event exists only as the audit line, as before). Events appear in the audit viewer a moment after the request. If the outbox write fails, the event is indexed on the request as before (`audit_spool_total{result="degraded"}`). `AUDIT_LOG_ASYNC_INDEXING=false` restores the old behaviour. The event documents and audit lines are unchanged. Migration `v472` adds the `audit_outbox.line_written` flag (constant default, no table rewrite).

- **Action (back up first):** the bundled search engine is OpenSearch 3.10.1 (was 3.4.0), an in-place minor upgrade: existing indices open without a reindex, but OpenSearch nodes cannot be downgraded, so take the backup (it exports the voiceprint indices) before updating. Release notes 3.5 to 3.10 contain no change to the k-NN `cosinesimil` score space, the RRF/hybrid pipeline, or ML Commons model registration the app uses; the `opensearch-py` 3.2.0 client already supports every 3.x server. See [Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md#opensearch-moves-from-340-to-3101).
- **API change for clients of the invitation and email-verification routes:** a bad, expired, revoked or used token on `POST /api/auth/invitations/lookup`, `POST /api/auth/invitations/accept` and `POST /api/auth/verify-email` still answers **400**, but `detail` is now an object `{"code": "...", "message": "..."}` instead of a string. The codes are `invitation_invalid` and `verification_link_invalid`; `message` is the same English sentence as before. A client that read `detail` as a string must read `detail.message`, or translate from `detail.code` (the web app does). A password-policy refusal on accept is still a plain string. Every bad-token state still gets one identical answer.
- Stored secrets (provider API keys, MFA secrets, credentials) are now encrypted with a key derived by HKDF-SHA256 (`v4:`) instead of PBKDF2-SHA256 at 600,000 iterations, which is meant for passwords; `ENCRYPTION_KEY` is key material. A chat turn no longer spends ~350 ms of CPU re-deriving the LLM key: secrets saved before 0.7.0 (`v3:`) still decrypt, with their key derived once per process and cached, and become `v4:` when next saved. Saving an LLM configuration does its encryption before its first database query. A secret saved under 0.7.0 is unreadable by 0.6.x after a rollback; see [Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md#stored-secrets-use-a-faster-key-derivation).
- `PUT /api/transcripts/segments/{uuid}/speaker` no longer recomputes analytics inline, and `GET /api/files/{uuid}` (and `/analytics`) no longer computes and INSERTs a missing row: both queue `analytics.analyze_transcript` on the CPU queue, debounced per file via Redis, and a GET answers `analytics: null` until the task stores the row.
- Load-test login SLO is 800 ms p95 (was the 500 ms write limit): the FIPS password hash (PBKDF2, 600,000 iterations) alone costs 610 to 710 ms at p95, so 800 ms is the measured cost plus margin. `thresholds.toml` has a `[login]` section with the reason and `summarize.py` judges only the `login` row by it; the hash cost is not lowered.

- The release gate runs its four stack-independent tail phases (dependency parity, session lifetime, collection determinism, mutation ratchet) beside the live integration lane (T4), no longer runs three `integration and gpu` tests twice (G1b), sweeps test data once at entry when run through `run-dev-tests.sh` (SW1), records each pytest phase's argv for `scripts/rerun-failed.sh` (D4), and refuses `--testmon`/`--lf`/`--sw`-style selection in args or `PYTEST_ADDOPTS` with `-p no:testmon -p no:stepwise` on every gate pytest call.
- Dev-loop only: `scripts/run-backend-tests.sh --affected` (pytest-testmon 2.3.0, MIT) runs just the tests whose code changed and never writes evidence artifacts; `-n auto` is sized to the file count when up to four test files are named.
- The gpu-scale smoke test no longer waits ~132 s (twice per gate) for a `gpu-scaled@` Flower worker on a stack started without `--gpu-scale`; the six read-only lite-mode happy-path tests share one upload instead of six (~135 s saved).
- Backend image builds are cheaper: pip uses a BuildKit cache mount (a `requirements.txt` edit no longer re-downloads every wheel), `pip` self-upgrade sits above the requirements COPY, `GIT_SHA`/`BUILD_TIME` sit below the last `RUN` (a new commit no longer re-runs any layer), the apt security-refresh layer sits below the site-packages `COPY`, the dev stack builds the shared backend image from one service instead of thirteen, and healthchecks probe every 5 s during `start_period`.

- Release run schedule: `./scripts/release.sh run` now runs `test` beside `build` then `scan` when all are selected (`--serial` or `RELEASE_SERIAL=1` restores the strict order), and the ledger records each stage's start and duration. `scan` fetches the vulnerability databases once, pins every leg to them and records both versions in each verdict; components scan as background jobs (`SCAN_JOBS`, default 3).
- `./opentr.sh start --gpu-scale --gpu-scale-default-worker 0|1` keeps or drops the default `celery-worker` next to the scaled workers; it is applied after `.env`, so it wins over a stale `GPU_SCALE_DEFAULT_WORKER` there.
- Developer test tooling is faster with the same findings: `scripts/audit-tests.py` is memoized and parallel, ESLint, knip, Stylelint and the two mypy guards keep result caches, `svelte-check` runs once for both TypeScript ratchets, whole-tree test collection no longer imports the app or torch up front, the self-contained integration modules run in a parallel lane beside the live-stack ones (`scripts/run-integration-tests.sh`), and CI skips commit-stage hooks that a push-stage hook fully replaces.
- **Frontend and docs image builds are cheaper**: `npm ci` uses a BuildKit cache mount, the dev image installs dependencies as `node` (no recursive `chown` of `node_modules` on a fresh volume) and uses `npm ci` instead of `npm install`, nginx html is owned via `COPY --chown` instead of a duplicate layer, unused apk build tools and no-op `chmod` steps are gone, and `download-fonts.js` skips fonts already present.
- Build and release scripts: `docker-build-push.sh` scopes its builder per process (`BUILDX_BUILDER`, never `docker buildx use`) and builds host-arch `--load` legs on the `docker` driver; `release.sh build` logs per-leg start/end/duration (opt-in `OT_BUILD_REMOTE_CONCURRENT=true` runs non-host legs concurrently); `opentr.sh build_prod_images` builds backend/frontend/docs concurrently; `opentr.sh stop` removes stopped containers' anonymous volumes (never named); dev starts skip BuildKit attestations; auth e2e polls Keycloak instead of `sleep 5`; PR image scan uses `cache-to mode=min`; CI caches the FFmpeg.wasm core.
- **Action: upgrade from 0.6.x with `./opentranscribe.sh update-full`, not `update`.** The backend images ship no curl, and the healthchecks of `backend`, `flower` and the diar-native sidecar in the 0.7.0 compose files run `/app/scripts/http_probe.py` instead; `update` keeps the 0.6.x compose files, whose curl healthchecks never pass against the 0.7.0 images. On a pinned install set `OT_IMAGE_TAG=v0.7.0` in `.env` first (`update-full` has no `--version`). Rolling back stays images-only (`update --rollback`, or `update --version v0.6.1 --force-downgrade`) and keeps the 0.7.0 compose files, so OpenSearch stays at 3.10.1; on an older image their healthchecks fall back to curl and the `migrate` step to `alembic upgrade head`. See [Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md#update-with-update-full-not-update).
- **Action: migrations run in a one-shot `migrate` service** that `backend` and the Celery workers wait for; the shipped production, lite and offline files set `RUN_MIGRATIONS_ON_STARTUP=false`. A lock that is never released now times out after `MIGRATION_LOCK_TIMEOUT_S` (900 s) and exits with code 3.
- **Action: production ports bind to loopback.** The API (5174) and docs (5183) ports, and the web UI port when HTTPS is set up, listen on `127.0.0.1`; use `BACKEND_BIND_HOST`, `DOCS_BIND_HOST` and `FRONTEND_BIND_HOST` to widen. The offline file publishes docs on `DOCS_PORT` (5183, was 3030).
- **Action: Celery pool sizing.** `WORKER_DB_MAX_OVERFLOW` defaults to 0 and a new `THREADED_WORKER_DB_MAX_OVERFLOW` (3) covers threads-pool workers. Remove a stale `WORKER_DB_MAX_OVERFLOW=3` from `.env`.
- **Governance audit events** (legal holds, held-file edits, collection visibility, password sign-in) are written through a database outbox in the same transaction as the change.
- **Overload behaviour.** The API answers 503 instead of stalling: 5 s database wait (`DB_POOL_TIMEOUT_SECONDS`), 30 s `statement_timeout` (`DB_STATEMENT_TIMEOUT_MS`), a 55 s request deadline (`REQUEST_DEADLINE_SECONDS`), a connection cap (`UVICORN_LIMIT_CONCURRENCY`), a global chat stream cap (`CHAT_MAX_CONCURRENT_STREAMS_GLOBAL`), and bounded WebSocket handshakes. Rate limits on signed-in actions count per user.
- **Fair sharing between users.** A user's first 5 queued transcriptions keep normal priority and later ones queue one step lower (Settings > File status > Recovery; 0 restores strict order).
- **Settings moved to the admin UI.** Existing `YOUTUBE_*` values are copied once and then ignored; boolean environment variables accept one set of spellings. Variables that never had an effect (`VAD_*`, `WHISPER_HALLUCINATION_*`, `SOURCE_LANGUAGE`, `MODELS_DIRECTORY`) are removed.
- **Frontend.** SvelteKit 3, adapter-static 4, TypeScript 6 and Video.js 10 (replaces Plyr; player controls are translated into all 12 languages). Stylesheets use theme tokens and logical properties so Arabic (RTL) mirrors correctly; focus rings, text and find highlights meet WCAG 2.2 AA.
- **Performance.** Request middleware is pure ASGI; the task list, speaker clusters, speaker inbox, admin stats and erasure paths do their work in the database; search and storage clients use pools sized to the API thread pool; chat replies stream without holding a thread or database connection.
- `GET /api/speakers` without `file_uuid` returns at most 1,000 speakers per call (`skip`/`limit` to page).
- Storage, LLM and settings failures are typed errors that answer 503 with a retryable message instead of an empty result or a 500.
- Dependencies refreshed (backend and frontend); the HTTPS proxy runs `nginx:1.31.8-alpine3.24`.
- `opentr.sh` commands now exit with the status of what they ran, and `remove`, `purge`, `health`, `build` and the rebuild commands refuse arguments they ignore.
- **Internal.** Narrowed about 600 broad exception handlers and removed every `type: ignore` in app code; new guards for file size, complexity, unused CSS, dependencies, index access and type-aware lint; Stylelint, a style-token guard and usage-derived contrast tests; CI runs the backend suite in 8 shards; the backend coverage floor is 86; test and release scripts reorganised into packages.
- Settings panels, the support-access dialogs and a few section notes take their repeated style rules from shared stylesheets, and `npm run format` / `format:check` run the pinned Prettier.

### Removed

- `run_benchmark.py`'s one-time legacy cleanup of the `transcribe-app` dev project (and its `--no-cleanup-legacy` flag): it aimed `docker compose down` and a name-substring `docker rm` at the live project. Its `docker rm` of GPU workers is now scoped to the `otbench` compose project by label.
- Dead code: about 60 unused backend functions and classes, unused global CSS and 398 unreferenced translation keys.
- `database/init_db.sql`, the pre-Alembic schema snapshot (Alembic is the only schema source).
- The environment variables listed under Changed that never had an effect.

### Fixed
- Notifications: when the page missed the live updates for a file's final steps (a dropped connection, a reload), its card could stay on "Finishing up" for several minutes after the work had finished. A card that learned its state by asking the server now asks again (after 15 s, 30 s, then once a minute) until the work is done, instead of waiting five minutes for updates that were never going to arrive.
- Lite image on a computer with an NVIDIA GPU: every upload failed with `module 'torch._C' has no attribute '_cuda_setDevice'`. The installer sets `TORCH_DEVICE=cuda` on any GPU host, and the lite image's PyTorch is a CPU-only build, so selecting the GPU crashed. When `TORCH_DEVICE=cuda` is set but PyTorch cannot use CUDA, the app now logs a warning and uses the detected device instead.
- Semantic search stayed off on a new or reset deployment whose model folder came from before 0.5.0's offline-model change: the folder held the search model's zip but not the `config.json` that offline registration needs, the startup check counted the zip as present and skipped the step that fetches the missing file, so registration failed and every file was indexed keyword-only. Startup now fetches the missing `config.json` beside a cached zip (with internet access; offline, re-run `scripts/download-models.sh`).
- Public demo: the seed now waits for semantic search to be ready before importing, and fails (leaving the site closed) if it never becomes ready. Before, a seed that started while the search model was still loading indexed the whole demo library keyword-only, with no worker left afterwards to repair it.
- AI provider availability: an Anthropic, OpenAI or OpenRouter configuration with no base URL, or an Anthropic model named by its alias (`claude-haiku-4-5`), was reported unavailable, so chat asked to "connect an AI provider" while every summary ran fine. The check now probes the endpoint the requests actually use, and asks Anthropic for the configured model directly, which resolves aliases.
- AI usage cost estimates: added the published rates for the current Claude models (Opus 5.5, Sonnet 5.5, Haiku 5.5, the Fable models, and Opus 4.5 to 4.7 and Sonnet 4.5), priced dated snapshot ids like their alias, and corrected Claude Sonnet 5 to its standard $2 / $10 per million tokens. Claude Haiku 5.5 requests whose prompt is over 100,000 tokens are priced at its long-prompt rate, decided per request, so a month of short requests is never priced as one long one. The Create configuration form now pre-fills the same Claude models as the server defaults; OpenRouter's default was the retired Claude Haiku 3.5.
- `/metrics`: `db_pool_checked_out` and `db_pool_overflow` stayed at 0 after the API ran its startup migrations, because the gauges kept reading the connection pool those migrations replace. They now follow the engine's current pool.
- Chat settings: the "Rerank excerpts" toggle showed on when the stored value was unset even though reranking now defaults to off. `GET /user-settings/chat` returns `effective_rerank_enabled` (the user's value under the admin ceiling, else the admin value) and the toggle renders it.
- Adding a tag to a file at the same moment as another request (two people, or a bulk action next to a single add) no longer fails one of them: the second add now reports that the file already carries the tag. Manual adds, bulk tag actions and auto-labelling share one attach step that recovers from the duplicate in a savepoint.
- Video thumbnails no longer come out solid black for recordings that open on a black slate: the seek point is now a small fraction into the media (1 s for short or unknown-length clips, capped at 30 s), and FFmpeg's `thumbnail` filter picks the most representative frame from a bounded batch of sampled frames with black frames dropped (`blackframe` + `metadata`), falling back to the plain pick when every sampled frame is black.
- Deleting a file that is still PENDING no longer fails with a 500 when the storage answers with something that is not an S3 response (a proxy's error page): the delete now trashes the file, as it already did for any other storage error.
- Search: an install upgraded from 0.6.x could map the chunks index's `availability` field as text instead of a keyword. The boot and periodic availability stamp wrote the field before the pending additive mapping step had added it, and a field's type cannot change afterwards, so every later indexing call logged a mapping conflict. The stamp now puts the keyword mapping on every index it writes (chunks, transcripts, speakers) before the first write, and startup does the same for the chunks index; a failed mapping call leaves the index unwritten for the next run. An index that is already mapped as text needs Admin > Search > Reindex all once.
- Directory sync settings show a run that left some accounts unchecked as "Partial" (warning badge, with the explanation on hover and below) instead of "Failed"; the API client's `status` type now lists `degraded`. New string in all 12 locales.
- LDAP sign-in tells a failure to ask the directory apart from a failed password. A wrong password, a missing user or required group, or an invalid directory email stays the uniform 401 and counts toward lockout; an unreachable or timed-out directory, a refused service-account bind or StartTLS, an unusable CA file or search filter, and any unexpected error while talking to the directory now answer 503 with `Retry-After`, are audited as `DIRECTORY_UNAVAILABLE` and are not counted, so users who retry through an outage are no longer locked out and operators see "unavailable" instead of "wrong password". Accounts that may sign in with a local password keep that fallback. During an outage a local account's wrong password answers the same 503 as an unknown name (see Security).
- Protected-media providers: the registry no longer depends on import order. The provider protocol moved to `app/services/protected_media_protocol.py` and the registry discovers plugins on first use (`get_protected_media_providers()`, cached; the admin reload clears the cache), so importing a plugin before the registry can no longer leave the provider list empty for the rest of the process, and the download service sees a reload.
- The reasoning probe (`POST /api/llm-settings/config/{uuid}/reasoning-probe`) now keeps its verdict on a slow local model. It took 107 s on Qwen3-4B-AWQ, past the 55 s request deadline, which refused the verdict write and answered 503, so `GET .../reasoning` stayed `unknown` and the chat reasoning toggle never appeared. The route is exempt from the deadline like the other long routes, closes its database session before the three generations, and is bounded by its own per-arm timeout (now 80 s, so 240 s worst case, inside nginx's 300 s). The settings panel waits for it (its own 270 s client timeout instead of 60 s) and shows a "measuring" line on the configuration's row until the verdict arrives, in all 12 locales.
- Chat no longer lists one passage twice under two source numbers. Read-time context expansion widens each short chunk to its surrounding exchange, so two short neighbours in a short recording became the same excerpt (same file, start and text) under two ids. The numbered excerpt list now keeps the first copy of each file span (digests and LLM summaries keyed apart) and records `chunks_dropped_duplicate` in the turn metadata.
- A speaker rename or tag change made while the file is being indexed (just after transcription, or during a reindex) is no longer overwritten by that index's write: the indexers compare the file's speaker labels and tags before and after and queue the file's rebuild when they moved (`services/search/index_inputs.py`).
- Search no longer keeps an old speaker name, tag set or access list when two edits of one file land in the same second (renaming two speakers, or a rename then a tag): the search-index rewrite that lost the race to a version conflict used to leave those documents stale until a manual `POST /api/search/reindex`. Tag and access rewrites with skipped documents, and speaker and title renames still conflicting after their retries, now queue the file's debounced rebuild (`queue_transcript_reindex`).
- Download, playlist and speaker-clustering failures no longer put the raw exception text (paths, hosts, SQL) in user notifications or task results; users get a fixed sentence and the detail stays in the log (#1365).
- Public demo: opening a completed recording with no stored analytics, or a speaker's profile suggestions after a failed speaker-index read, no longer tries to queue background work (the demo runs no worker and refuses every publish, so the page answered 500). The index self-heal request also uses the time-bounded Redis client, so a Redis that stops answering cannot hold the request.
- Editing a segment's text no longer spends the request on three Redis debounce round trips and broker publishes: the re-scan, re-index and analytics follow-ups are queued once, after the response. Speaker suggestions no longer hash every profile for users with no shares (the share lookup is two indexed branches, not one OR).
- `./opentranscribe.sh update --version` no longer refuses a move away from a non-release tag (a `dev-<sha>` build or a local `otfresh-<name>` build) as a downgrade: only two release versions are compared, and for any other tag the command says the downgrade check does not apply, as it already did silently for `latest`.
- `./opentranscribe.sh update --rollback` back to a `latest` or locally built tag (such as `otfresh-<name>`) now pins that tag as recorded; it used to prefix a `v` (`vlatest`) and fail to find the images. `setup-opentranscribe.sh --version` follows the same rule: only a bare release number (`0.7.0`) gains the `v`.
- `./opentranscribe.sh update --rollback` on a lite install (every arm64 host, the public demo) no longer refuses every rollback: its schema-compatibility check ran the full CUDA backend image, which a lite host does not have; it now asks the image the install will start (`compose run migrate`), honouring the lite image and `BACKEND_*_IMAGE`.
- The one-time imohash recompute now re-checks its completion flag on every batch, so a chain already queued stops cleanly once the flag is set instead of running on.
- Redaction: a detection scan that a segment edit overtook no longer marks the file `done` with spans computed from the pre-edit text. The scan's final status write only lands while the file is still `processing`; otherwise the file stays `pending` (transcript withheld, LLM features deferred) and one more scan reads the edited text.
- Editing a transcript segment commits once and queues its redaction re-scan only after that commit, 5 s debounced: an edit on a file whose scan is already queued or running rides that scan instead of queuing another full-file scan (every edit used to queue one, an edit-and-undo pair two, and the publish ran between two commits on the request).
- A speaker label's background task commits the profile link before it rebuilds the profiles and clusters the move touched, so merging that speaker no longer waits on the task's row lock in `DELETE FROM speaker`.
- Migration progress tracking (imohash recompute, thumbnail, embedding migrations) now updates O(1) Redis counters instead of rewriting a growing JSON blob per file, which had pinned Redis at 77% CPU when many media objects were missing; the failed-file list in the progress API is capped at 1000 entries.
- Editing a transcript segment no longer computes analytics or builds the Presidio and toxic-bert models on the request thread (a cold edit took seconds and made HuggingFace network calls): analytics go through the debounced `dispatch_analytics`, and a detector that is not resident in the API process reports unavailable so the file is re-scanned on the redaction worker. Chat input and output masking and search snippet masking share the same guard (LOADRUN2 R4).
- The Queue Dashboard (`/flower/`) answered 401 to admins on every deployment served by the frontend image, PKI included: nginx admitted the admin but sent Flower none of its Basic credential. The frontend container now writes that credential from `FLOWER_USER`/`FLOWER_PASSWORD` at start and sends it only after the admin check; recreate `frontend` and `flower` together after changing `FLOWER_PASSWORD`.
- `opentr.sh start prod --build --lite` now builds the lite backend image (it built only the full one), and the docs image takes `GIT_SHA`, so every prod image reports its commit instead of `unknown`.
- The public demo (`--lite --demo`, or `DEMO_MODE=true`) starts again: its frontend nginx crash-looped on "host not found in upstream flower" because the demo runs no Flower. The optional upstreams (`/flower/` everywhere, `/docs/` in the frontend image) now resolve per request through Docker's DNS, so a missing service answers 502 on its own path instead of stopping the site; a unit test checks every nginx config against every compose mode.
- OpenSearch errors are classified by status and error type, never by substring of the message: a missing speaker document (404) whose id contained `503` was read as index corruption and sent request threads into close, open and force-merge of the live speaker index (503s for concurrent readers, failed merges). Request and task paths no longer repair indices inline; they request the locked `search_index_selfheal` task (5 minute cooldown), and `reopen_index` passes a numeric `request_timeout` instead of `timeout="60s"`, which opensearch-py turned into a `ValueError` socket timeout.
- Mutation harness: a module whose clean stats run fails (0 mutants) is now a FAILURE naming the failing test, not an "improved" pass; the four lockout-family modules point at the renamed `test_lockout_inmemory_store_bounded.py` (a stale name made them never run) and their lockout fixture pins the memory fallback; survivors in the module log carry `file:line`.
- `filter_shareable_profiles` resolves the privacy policy of every (owner, organization) group with one batched read instead of one per group, so the speaker-suggestions statement count no longer grows with the number of profile owners (LFB A2).
- Speaker cleanup (merge, orphan delete, profile and cluster rebuilds) and the speaker-suggestions read no longer hold a Postgres transaction across OpenSearch I/O: read and end the transaction, do the OpenSearch work, then one short write; a profile deleted meanwhile leaves no orphan document (LFB A3).
- Erasing speaker voiceprints, profile embeddings and cluster centroids (speaker merge, delete, profile and cluster rebuilds, file and account purge) costs three OpenSearch requests (one `_bulk` delete, one refresh, one per-index survivor count) instead of an existence check, sweep, re-check, refresh and count per speaker index plus a delete per document; a document written inside the refresh window is still deleted and a survivor is still reported per index (LFE).
- A speaker merge (or any speaker change) that empties a profile erases the profile's embedding once: `update_profile_embedding(strict=True)` no longer clears it before the caller's verified erase deletes it again (LFE).
- `file_facts` generation (the transcription pipeline, the hourly backfill, the digest and summary index planes) ends its read transaction before building the facts, digest and keyphrases and writes in a short transaction of its own, so a backfill burst no longer leaves connections idle in transaction for seconds (LFE).
- The hourly `file_facts` backfill (up to 200 files) and the speaker-label backfill queue their facts tasks at background priority on the nlp queue, so a file a user just transcribed is no longer queued behind them (LFE).
- A speaker merged or deleted while its rename was still being processed in the background is logged once at INFO ("nothing left to match") instead of two ERROR tracebacks and a `matching_failed` completion; the task checks that the row is really gone before excusing the failure (LFE).

- `DELETE /api/files/{uuid}` destroyed any PENDING file at once, including one whose upload had completed and one put back to pending by retry, reprocess or recovery with its transcript intact, bypassing the trash (#1101). Only an unfinished upload (no object landed in storage and no processing history) is still destroyed, with its multipart aborted; everything else is trashed and restorable. Storage doubt also trashes. The load-test personas no longer purge an upload that was destroyed outright.

- `compose_project_name` (`scripts/lib/compose-project.sh`) ignored an exported `POSTGRES_PORT`, so a target chosen by exporting ports resolved the LIVE project; it now resolves the project publishing that port. The pytest twin lost its "the only postgres anywhere" step, which could pick an unrelated application's database.
- From a git worktree, the model-cache helpers in `scripts/common.sh` worked on `<worktree>/models` instead of the exported `MODEL_CACHE_DIR`, re-downloading NLTK and OpenSearch models on every worktree `--fresh` start, and `fresh_stack_seed_models` looked for the diar-native export in the worktree, so the backend re-exported it cold (~140 s) at startup.
- The `opentr.sh start` quick-reference told operators to rebuild images after code changes; the dev stack hot-reloads the API and Vite, celery needs `restart-backend`, and a rebuild is only for dependency or Dockerfile changes.
- Load test: `build_snapshot.sh` now runs the migrate step after `pg_restore` and fails unless the schema is at head; `run_profile.sh` refuses a stack without `pg_stat_statements` preloaded and creates the extension (README documents the per-stack `ALTER SYSTEM` step).
- Multi-turn chat no longer appends "Correction to my earlier answer" notes: excerpt numbers restart at [1] every turn, so the `[n]` markers in earlier assistant turns are now removed from the history sent to the model (stored messages and the citations shown in the UI are unchanged).
- Shared-collection access checks exclude files of members pending removal with a correlated `NOT EXISTS` again instead of `NOT IN (SELECT ...)`, which PostgreSQL cannot plan as an anti-join (#1337 regression).
- The standalone `frontend/ffmpeg-wasm-build/Dockerfile` (used by the dev `prebuild` and the CI cache) pinned emsdk 3.1.40 while the shipped `Dockerfile.prod` used 6.0.13; both are now 6.0.13 and a unit test fails on drift.
- The export and download menus close on Escape and return focus to their button; the demo no longer sends a comment on Enter; the usage-report prompt is a labelled region that fits 390 px screens; the erasure notice date follows the app language; the demo drops a websocket opened before the demo flag was known; the removed-members date is one translated sentence.
- The shared `api_session` e2e fixture now lives in `backend/tests/e2e/conftest.py` (the chat rendering tests had none); the file-menu e2e tests select menus by test id.
- The mobile nav drawer now moves focus in on open, traps Tab while open, closes on Escape and returns focus to its toggle (WCAG 2.4.3) (#1282).
- Load test (#1174): Researchers outside `--chat-users` no longer chat (Locust merges base-class tasks, so the gated overrides ran beside the ungated ones); the gate now lives in `ChatUser`. The `smoke`, `steady`, `ramp`, `spike` and `soak` profiles no longer always fail the canary check, and a run with no `samples.csv` fails instead of passing the deadlock and pool checks. The test stub now merges base-class tasks like Locust 2.47.
- **Per-user LLM spend report (#790)** showed 0 tokens on a default install, because it read only the enforcement counters, which exist only while a limit is set. It now falls back to the recorded usage events per UTC day, as the usage view does. The report also returns the public `user_uuid` instead of the internal integer `user_id`, and the partial-cost `*` is now explained in text for screen readers.
- Alerts: `HttpServerErrorRate` needs a traffic floor, and `BackupStale` follows the configured backup schedule and stays silent when backups are disabled (new `backup_stale_after_seconds` gauge); promtool cases cover the boundaries.
- The `backup_stale_after_seconds` metric scans each backup schedule once instead of on every metrics refresh (about 0.1 s of CPU a minute).
- `./opentr.sh stop --fresh` now also stops profile-gated services such as the load-monitoring exporters.
- CI: the apt archive cache now saves (archive dir ownership), and manual `workflow_dispatch` runs never skip the frontend hooks.
- PKI deployments now switch the usage report off on `celery-cpu-worker`, the worker that consumes the `utility` queue and actually sends it (#1019).
- Reopening a closed chunk index waits for cluster health before judging it, and an unconfirmed reopen is never escalated to a delete-and-rebuild (#628).
- The demo conversation generator no longer replays a streamed chat POST after a read timeout, and `demo_seed export` refuses transcript paths that escape the bundle (#628).
- The demo conversation generator no longer retries an SSL or other non-connect, non-read failure without limit: it fails on the first one (#628).
- The public demo no longer opens a WebSocket (the server refuses it by design) or shows the "Reconnecting to live updates" banner, and Edit Speakers, a transcript segment's Edit, Add comment and Select Files are disabled with the read-only tooltip (all 12 locales already carry it).
- "Try the demo" answered 503 on a stack whose env file had no demo account. `docker-compose.demo.yml` now passes `DEMO_USER_EMAIL` (default `demo@example.com`) and `DEMO_USER_PASSWORD` (never defaulted) to the API, `demo-reset.sh` stops before touching anything when the password is missing, and the API log names the missing setting. `.env.example` and the demo docs say to generate the password with `openssl rand -base64 18`.
- `scripts/demo/generate_demo_conversations.py` waits out a chat 429 using `Retry-After`, finds recordings by the seeder's `demo__<id>.transcript` filename (then the media filename, then the title), skips prompts that name items the bundle lacks (`--strict` fails), and stops on an answer with no citations. The prompts no longer name the two `no_speech` items. The NWS Reno snowpack video is catalogued as CC-BY-4.0 with its credit line (its YouTube page declares CC BY).
- A close/reopen repair could leave `transcript_chunks` closed, so every search answered 503 (`index_closed_exception`) until a hand-run `_open`. The reopen now always runs, and the chunk-index health check reopens a closed index instead of deleting and re-embedding the corpus.
- Find highlights meet WCAG 2.2 AA. The ring around a search hit (a speaker chip's hit ring, the current-hit border in the transcript and in document find) was drawn in the pale highlighter colour: 1.44:1 (yellow) and 2.55:1 (orange) against white, below the 3:1 a state marker needs, and 2.93:1 for the current hit in dark mode. Rings now use their own colours (`--highlight-search-ring` / `--highlight-current-ring`: dark yellow and burnt orange in light mode, full yellow and orange in dark), while the marks keep their pale yellow and orange. In dark mode the current transcript hit's mark is thinner, so its text is 4.87:1 instead of 4.03:1. A contrast test reads every mark and ring in the stylesheets.
- `./opentr.sh backup` and `restore` now accept `--fresh <name>` and target only that fresh project (resolved like `start`/`stop`/`status`; an unknown deployment name is refused). Before, both always ran bare `docker compose` against the default project, so a fresh stack could not be backed up or restored.
- `./opentr.sh remove` and `purge` ignored all arguments, so `remove --fresh test1` asked to remove all data volumes and then wiped the LIVE stack. They (and `health`, `healthcheck-all`, `build`) now refuse any argument before prompting or calling docker; `--fresh` points at `fresh-destroy <name>`. `logs` and `shell` now accept `--fresh <name>` and reject unknown flags.
- LLM speaker identification, when redaction cannot be awaited and the follow-up itself fails on a database error, records the failure by class name; the SQL text and bound parameters no longer reach the Tasks UI.
- Redaction scans record a failed run caused by a database error by its class name; the SQL text and bound parameters no longer reach the Tasks UI.
- AI provider settings: testing a connection or listing models with a saved API key now answers a retryable 503 when the settings database cannot be read, instead of dialling the provider with no key and reporting an authentication failure.
- Gallery filters: a request that failed without reaching the server (Chromium cancels requests queued for a connection with `net::ERR_NETWORK_CHANGED` whenever the machine's network interfaces change: Wi-Fi roaming, a VPN connecting, Docker adding a bridge) now gets one quick replay when it is a read, so the speakers, tags and other facets no longer show "Couldn't load" while the server is fine; a failure that persists still shows the error and retry. Writes are never replayed. The same failure on the Settings modal's first loads raised an error toast.
- Gallery filters: only the newest load of a facet decides what it shows. An older speakers, tags, owners or ranges load that settled last could replace a fresh list with a stale one or put the error state over a list that had loaded, and a request cancelled at sign-out showed "Couldn't load". The collections facet showed "no collections created" when its load failed; it now shows an error with a retry like the others.
- Speaker clusters: the cluster card's header is a real disclosure button (`aria-expanded`) with nothing focusable inside it (axe `nested-interactive`). Pressing Tab or any other key on the header, or typing into the label editor, no longer opens or closes the card; a keyboard user reaches the label editor through an "Edit label" button that appears when focused, and focus returns to it when the edit ends. Double-clicking the name still edits it.
- A trash purge that lost a race to an overlapping purge of the same file no longer audits a `file.purge` event as `partial`; the row was already gone, so nothing was kept and the winning run holds the only record.
- Transcript find: a query that matches a speaker name now rings that segment's speaker chip. The find bar counted the speaker matches ("1 of 2") but the chip never re-rendered with the highlight (#837).
- Upload wizard: two dark-mode rules in `upload-shared.css` (tag chip and "previous values" banner) were written in Svelte's `:global()` syntax in a plain stylesheet, so the browser discarded them; they are removed (no visual change) and a test now fails on `:global(` in any plain `.css` file.
- Index access is now checked in all production frontend code (`noUncheckedIndexedAccess`, 158 sites in 62 files): each `arr[i]`, `split(...)[0]`, regex group and record lookup handles the missing case instead of assuming it exists. Two reachable crashes closed: the upload wizard's `withExtractionStep` put an `undefined` step in the list when given no steps, and `resolveWatchSourcesTab` returned `undefined` when no tab was offered.
- Backend requirements: `kombu`, `aiohttp`, `certifi`, `limits` and `urllib3` are imported by app code but were only transitive (or in `requirements-dev.txt` only); they are now direct pins in `requirements.txt`, `-lite` and `-ci` at the versions already in use. Removed the never-imported `detoxify` and `presidio-anonymizer`.
- 398 translation keys that nothing in the frontend referenced are removed from all 12 locales, and about 130 settings strings (embedding consistency, local-auth lockout and login banner, trusted-header and SAML configuration, content redaction, SCIM tokens) that shipped in English in German, Spanish, French, Japanese, Portuguese and Chinese are translated. A further 279 keys that only the settings search indexed (no component rendered them) are removed, so a settings search no longer finds text that no page shows.
- Switching the watch-source list between "Mine" and "All" (or a scan finishing) when the list failed to load left the previous scope's sources showing with no error; it now clears the list and shows the load error.
- Failed background loads no longer raise unhandled promise rejections: the speaker clusters, profiles and inbox reloads, the auth mail readiness hint, the lazy speaker preview player and math renderer, the chat code-block copy button, and closing the recording audio context.
- High-contrast styles in the navbar, user menu and notification panels now apply: they were written for `prefers-contrast: high`, a value no browser matches, and now use `more`.
- Removed CSS that never took effect or repeated itself, found by the new Stylelint gate: duplicate `--error/success/warning-color-rgb` tokens in `theme.css`, a speakers-page `max-width` always overridden in the same rule, ten selectors declared twice in one component (merged, keeping the values that already won), deprecated `word-break: break-word` (now `overflow-wrap: anywhere`, the same behaviour), `word-wrap` and `clip: rect()`.
- Text contrast (WCAG 2.2 AA, 4.5:1) found by a new usage-derived contrast test: about 200 rules coloured text or icons with a status or brand FILL token (`--error-color` 3.76:1, `--success-color` 2.54:1, `--warning-color` 2.15:1 on the light card; `--accent-color`/`--ai-accent-color`/`--color-primary` 2.83:1 and `--primary-hover` 2.18:1 on the dark card) and now use the family text token (`--error-text`, `--success-text`, `--warning-text`, `--info-text`, `--primary-on-surface`, `--link-hover`). Sixteen labels on a fill moved to the solid tone (`--error-solid`, `--success-solid`, `--warning-solid` with `--text-on-warning`). Token values: light `--text-secondary` #64748b to #5b677a (4.34:1 to 5.23:1 on hover rows), light `--color-text-tertiary` #94a3b8 to #64748b (2.56:1 to 4.76:1 on the card), light `--color-warning-text` #b45309 to #a84d08 (4.47:1 to 5.01:1 on the 0.15 tint), dark `--link-hover` #3b82f6 to #93c5fd (3.98:1 to 8.11:1).
- Re-running the corpus injector (`python -m app.scripts.corpus_injection`, also with `--force`) no longer rewrites an injected recording that is under a legal hold or in quarantine; the record says `skipped_protected` and no indexing or redaction is dispatched for it.
- The manual `batch_speaker_matching` script no longer writes match records or name suggestions for the speakers of a recording under a legal hold or in quarantine (including one held while the script runs); it logs how many it left out.
- `python -m app.scripts.split_shared_storage_paths --apply` no longer repoints a recording under a legal hold or in quarantine: such a recording keeps the shared original key, a second protected one in the same group is left as it is, and both runs report `skipped_protected`. A hold placed while the script runs is respected too.
- An account erasure that cannot remove the whole `user_<id>/` or `avatars/<id>/` storage prefix (because a held recording, or one handed to another account, still sits there) now also removes every other object under it: legacy `youtube_<id>/` thumbnails, orphaned file directories and replaced profile photos no recording or profile names were left behind and not counted by the erasure receipt. Only the surviving recordings' directories and the surviving profiles' photos are kept; the receipt, unfinished-upload abort and media-mirror delete use the same selection.
- Organization content handed to a member whose organization data had already been erased is no longer re-erased by the daily erasure reconciliation. The handed-over recordings, speaker profiles, prompts, vocabulary and watch sources kept their original creation time, so the reconciliation logged a restore that never happened and permanently deleted them and their search documents. Each re-owned row now records when it changed hands (new column `owner_since`, migration v471), and the reconciliation judges rows by it.
- `python -m app.scripts.reverify_identity_sources` reported a voiceprint stamp as still evidenced whenever the database held any speaker newer than it, so `--apply` cleared nothing whose earlier voice was gone: the evidence query joined every speaker instead of the one being checked.
- `python -m app.scripts.reverify_identity_sources --apply` no longer changes the speakers of a recording under a legal hold or in quarantine; it reports them as `skipped_protected` (a dry run counts the ones an apply would skip).
- When every file of a file-scoped voiceprint purge was placed under a hold between its two passes, the purge status now still reports what the first pass removed (it showed nothing), and the purge's pending record is settled like a final pass instead of being left for the hourly re-verify.
- A file-scoped voiceprint purge (retention or a per-file opt-out) now applies the legal-hold and quarantine check in every statement it runs, not only when the task starts, so a hold placed while the purge is queued or running keeps the file's voiceprints.
- A legal hold placed while a recording is being permanently deleted (trash purge, delete forever, a plain delete, an erasure) now keeps the recording. The delete re-checks the hold under a row lock before it destroys the stored copies and again right before it deletes the database row; the second check was missing, so a hold placed in between was removed with the recording and its transcript, speakers and summary. If the hold lands after the stored copies are gone, the database record is kept and the trash purge audits the purge as partial.
- Deleting an account no longer destroys the speakers of the organization recordings it hands over to an administrator. The speakers (with their voiceprints), topic suggestions and processing records of each handed-over recording now move with it; before, the transcript lost every speaker name and the voiceprints were erased. A held recording's speakers stay with it.
- Security: `POST /api/org-admin/gdpr/erase-file/{uuid}` now answers 404 for a recording under a platform quarantine, as every other delete path does for an organization admin, instead of destroying the takedown evidence. A trashed recording can still be erased.
- `sweep_orphan_voiceprints --apply` no longer deletes the voiceprint of a speaker created while it scanned: it re-reads the database before deleting and never deletes a document written after the sweep started (reported as `skipped_recent`).
- Security: the last-active-super-administrator rule is now checked every time an account erasure runs, not only at its first execution. A self-erasure deferred by a legal hold could otherwise erase the last super administrator when the hold was released.
- Voiceprint retention no longer misses due recordings while a speaker index migration is in progress: the presence check now sizes its multi-index search for one hit per index per id, so a voiceprint held in both the v3 and v4 index cannot crowd other ids out of the answer.
- Security: a GDPR erasure (account, organization member or whole organization) no longer destroys the voiceprints of speakers on a recording under a legal hold, nor deletes the speaker profiles linked to them (which unlinked the held recording's speakers). Both are kept, like the recording, and a kept profile defers the erasure until the hold lifts; the receipt no longer reports the kept voiceprints as residual.
- Security: erasing an account no longer destroys stored media of recordings the person uploaded but no longer owns. An organization content transfer re-owns the rows but leaves the objects under the uploader's `user_<id>/` prefix (and profile photos under `avatars/<id>/`), and the erasure deleted those prefixes whole, including the new owner's recordings, their mirror copies and files under the new owner's legal hold. The erasure now removes a whole prefix only when nothing under it belongs to another account or is held, otherwise each erased file's own directory read from its object keys, and the receipt counts the same set.
- Security: the erasure receipt now captures speaker profile and cluster ids as the rows' uuids. It used to capture each as the text of a database row tuple, which matched no speaker-index document, so a profile or cluster-centroid embedding that survived an erasure was reported as erased.
- Backup S3 prune and list now act only on this install's own backups: the listing is scoped to the exact configured prefix (no recursion into sub-prefixes) and the filename must match `opentranscribe-YYYYMMDD-HHMMSS.dump[.gpg]` at both ends, so two installs sharing a bucket can no longer delete each other's backups.
- Security: an OCSP response signed by a delegated responder is now accepted only if the responder certificate carries the `id-kp-OCSPSigning` extended key usage and is within its validity period (RFC 6960 section 4.2.2.2). Previously any certificate the CA had issued, such as an ordinary client certificate, could sign a GOOD answer for a revoked certificate; such responses now read as inconclusive.
- Scheduled jobs (media mirror, directory sync, database backup) that had never run now fire on the first beat tick within 30 minutes after their cron minute, instead of only on a tick landing exactly on it. With the shipped defaults (`30 3 * * *`, `0 4 * * *`) the media mirror and directory sync never ran on their own.
- Fixed pages that failed to render when a list held a repeated value: pasting the same group claim twice into Settings > Group mappings > Test, selecting two files with the same title for a legal hold, the AI suggesting the same tag twice, uploading two identical videos for audio extraction, and tags that share a name in the chat picker.
- Fixed extracting audio from a single video dropping the voiceprint consent, collections and tags chosen in the upload wizard; extracted audio now carries them, as other uploads do.
- Fixed the task list showing unfiltered results when a filter was changed while the first load was still running.
- `scripts/test-lan-install.sh`: a value flag (`--host`, `--ca`, `--https-port`, `--http-port`, `--plain-app-port`) given as the last argument now exits 2 with "needs a value" instead of looping forever.
- `opentranscribe.sh update --version/--rollback`: `.env` is now written only after the rollback-compatibility check, the upgrade preflight and the image pull have all passed, and the images are pulled before the running stack is taken down (a failed pull leaves the old stack serving). A refused update used to leave `OT_IMAGE_TAG` pinned to the target and overwrite the `# OT_PREVIOUS_IMAGE_TAG` rollback marker, so a plain restart ran old images against a newer schema and a re-run rolled back the wrong way.
- LLM settings: a Bedrock configuration whose stored credentials can no longer be decrypted (rotated `ENCRYPTION_KEY`, corrupt value) no longer turns `GET /api/llm-settings` into a 500 for everyone who can see it; it lists with the credentials shown as unset. An edit that supplies a whole new key pair (or clears the pair) now replaces the unreadable blob, and any other edit answers 409 `secret_undecryptable` ("re-enter it") as the other LLM settings routes do.
- Email: a Microsoft 365 configuration that Microsoft rejects (wrong client secret, wrong tenant, missing consent) now makes "Test connection" report a failure instead of a 500, and notification and password-reset mail keep their bounded retry. The Microsoft error text (which names the tenant) is no longer stored or returned.
- Speaker clusters: one avatar that cannot be presigned no longer fails the whole list with a 503; that cluster is listed without its avatar.
- Search: `POST /api/speaker-clusters/{uuid}/analyze-outliers` (and any other route that reaches an OpenSearch outage through the speaker/profile readers) now answers 503 with a fixed message instead of a 500.
- Storage error handling after the typed-error change: a refused delete of the old JPEG no longer fails a thumbnail migration, a dropped temp-WAV fetch again falls back to the original file for speaker embeddings, and the waveform and thumbnail tasks treat storage failures as before. The orphan-upload sweeper keeps going to the next stale upload when one object delete is refused, and a listing refusal on the derived-cache bucket is reported as an incomplete delete (409) rather than a 503.
- Backup: the Backup status panel no longer fails with a 500 when OpenSearch answers the snapshot-repository lookup with a timeout or a refusal; it reports the repository as not registered.
- OIDC: an ID token that is correctly signed but has no `sub` claim is now refused at login instead of answering 500.
- `GPU_POISONED_MAX_REQUEUES`, `REDACTION_PII_WORKERS` and `TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD` again treat a too-small value as the smallest allowed one (`-1` means no requeues, `0` workers means one worker, `0` threshold means one) instead of falling back to the default.
- Docs: references to the deleted `api/endpoints/files/filtering.py` now point at `services/file_list_filters.py`.
- Docs: the watch-sources guide now documents `WATCH_ALLOW_PRIVATE_ENDPOINTS` (default on; set it to false to refuse private or LAN S3/SMB targets) instead of calling `WATCH_HOST_PATH` the only watch variable, and the legal-holds guide no longer refers to a design note that does not exist.
- Docs: the Features, Installation and Getting Started pages were checked against the code. Corrected: the transcription page no longer claims noise reduction or volume normalization (audio is only converted to 16 kHz mono WAV), the speaker diarization page no longer attributes the 273x figure to clustering or says embeddings moved from 192 to 256 dimensions (they were 512), the privacy controls page now describes the organization redaction floor screen, the speaker identity history and the file-scoped voiceprint purge as shipped, AI Chat names reranking as on by default, and the first-transcription speed estimate matches the measured 40x realtime.
- Operations docs: the audit-integrity, backup and restore, upgrading and production-deployment pages now match the code (the one-shot `migrate` service holds the owner credentials and applies the role grants, the OpenSearch snapshot is on by default and is the scheduled copy of the non-rebuildable speaker indices, the migration table runs to v470, the backend health check is `/health/ready`, and `opentranscribe.sh` warns rather than refusing when NGINX certificates are missing).
- Transcription, diarization, ASR-provider and storage tuning variables (for example `WHISPER_BEAM_SIZE`, `DIAR_NATIVE_TIMEOUT_S`, `GPU_OOM_MAX_HALVINGS`) now go through the shared environment reader. Names and defaults are unchanged, but a malformed numeric value now logs a warning and uses the default instead of failing the worker at start.
- `opentr.sh`: the dispatcher no longer ends in an unconditional `exit 0`, so `healthcheck-all`, `restart-*` and the other commands now report the status of what they ran (CI gating on `healthcheck-all` previously always saw success). An unknown flag to `start`/`reset` is now an error (a mistyped `--fresh` used to run against the live stack; for `reset`, deleting its data); a declined `reset`/`remove`/`purge` confirmation exits 1. `shell` no longer drops into `sh` after you exit bash with a non-zero status. `--fresh` diar-native models directory ownership fix now passes docker an absolute path; the `--no-bindmount` overlay no longer comes out empty when compose prints a warning; the Authentik test banner no longer echoes a configured bootstrap password; `bench engine` stops on a failed benchmark instead of copying nonexistent results; `bench rag --fresh` sanitizes the name like `start`.
- `scripts/run-backend-tests.sh` now writes its log, JUnit XML and metadata to a per-checkout, per-run directory (`$OT_TEST_OUT_DIR/<checkout-hash>/`), so concurrent runs from different worktrees no longer overwrite each other and `--failures`/`--summary` cannot re-report another run's results. The newest 10 runs per checkout are kept.
- Security: a stored secret that cannot be decrypted (rotated or wrong `ENCRYPTION_KEY`, corrupt or tampered ciphertext) now raises `SecretDecryptionError` instead of returning `None`, which callers could not tell from "no secret stored". Provider and ASR credentials, SMTP/Exchange/M365 and watch-source S3/SMB secrets, scheduled-job S3 secrets and Bedrock credentials now fail visibly rather than connecting without credentials or overwriting the stored value; the API answers `409` with code `stored_value_unreadable` and a fixed message; the media-source resolver skips an undecryptable source; the admin Statistics queue view reports "unavailable" on a broker outage instead of zeros.
- `./opentr.sh start` and `reset` now warn when a GPU device id you exported (for example `GPU_SCALE_DEVICE_ID=2`) is replaced by `.env` or by a flag, and name `--gpu-device` or `--diar-native-gpu`. Before, the workers silently started on the `.env` card.
- `scripts/run-integration-tests.sh` gives the stack's Redis host, port and password to the GPU and e2e smoke phases as well as the integration phase, fills in only the values you did not export (a shell with just `REDIS_PORT` set no longer gets a port with no password), and runs the unit and FIPS phases with every `REDIS_*` variable unset.
- The platform access matrix classifies `GET /api/admin/removed-members` and its restore route as account administration, and `docs/security/platform-access-matrix.tsv` now lists them and `GET /api/admin/llm-budget/users` (the matrix gate was red).
- Security: a plain admin could restore (reactivate) a removed super_admin account, or undo a removal a super_admin made. `POST /api/admin/removed-members/{ledger_uuid}/restore` now applies the same rule as every other write to an account and answers 403 unless the caller is a super_admin.
- Restoring a removed member re-reads the scheduled erase under its row lock, so a restore that races the hourly executor answers 409 instead of recording a cancellation for an erase that is already running. The account is switched off in the same commit that schedules its erase and switched back on in the same commit that cancels it, so a failure in between can no longer leave either half done.
- Restoring a removed member no longer switches on an account that an administrator had already switched off before removing it.
- A scheduled erasure no longer skips its run when the recipients of its completion notice cannot be looked up, and a failed notice lookup no longer aborts the caller's database transaction (both lookups now run in a SAVEPOINT).
- The GDPR erasure docs said quarantine stops a removed member's scheduled erase; it does not, by design, exactly as for an immediate account deletion (a takedown that must keep evidence places a legal hold, and that wins). The docs, the removal service and the deletion guard's docstring now say so, and say who may restore.
- **Query counts (#1337).** The admin and organization hold lists, a speaker profile's occurrences, the cross-media speaker lists, and the task health and recovery reports now load their related collections, files and owners in one extra statement instead of one per row.
- **Engine settings.** Saving `transcriber_backend` to anything but `faster_whisper` in the engine settings API is refused with 422 (the engine does not route on it until #366); the engine defaults now have one source in `EngineConfig`; the dead `Settings.effective_compute_type` is removed. Forgot-password's empty-email message is translated. Sizing the storage HTTP pool from `API_THREADPOOL_SIZE` is documented, and so is the single-maintainer risk of the Silo image. The RDS Proxy / PgBouncer note: the per-connection `idle_in_transaction_session_timeout` SET pins sessions on RDS Proxy.
- **A long URL download is no longer downloaded twice.** The health check treated every file still downloading five minutes after it was created as stuck, reset it and downloaded it again next to the running download, with a second transcription behind it. A download now holds a lease while it runs, and only a download whose worker is gone is recovered. (#1159)
- **Worker loss no longer drops a playlist import or a speaker edit.** `download.media_playlist`, `process_speaker_update_background` and `process_speaker_merge_background` are now re-sent when their worker dies mid-run, and each is proven safe to run twice. A replayed speaker update's matching pass no longer labels a speaker its same match already labeled, so it adds no second history entry. A replayed playlist adopts the placeholders it had already created and claims each download in the database before sending it, so a replay, even one overlapping the original run, never sends a second download; a claim whose worker died before the send is found by the health check an hour after it was due and sent again under the same task id with the quality, collections and tags the import chose, and the download task starts only one delivery per id. Also, a speaker merge records the absorbed speaker on the averaged voiceprint in the same write, so a replay never averages it in twice, even when the worker died between the average and the delete. (#1159)
- A playlist download whose worker was lost after the download started but before it reached Downloading is now found by the health check once its download lease has lapsed and sent again under a new task id, so the import no longer stays Queued forever (#1159).
- **Legal holds are honoured everywhere.** A hold placed while a recording is being deleted keeps it; erasures, voiceprint purges, corpus injection, speaker matching, shared-path repointing and identity re-verification skip held or quarantined recordings; the retention preview excludes them.
- **Erasure.** Account erasure no longer destroys media of recordings the person no longer owns or the speakers of recordings handed to an administrator; the last-super-administrator rule is rechecked on every run; the erasure receipt records speaker ids correctly and covers LLM token counters.
- **Voiceprint purges** interrupted between their two passes are recorded and finished by a scheduled check (reason `interrupted` if they never reached the second pass).
- **LLM reliability.** Provider failures are recorded as failed tasks with an error code, a settings-database outage reports "LLM settings unavailable" (503), summary retry checks the file owner's provider, the context estimate no longer invents an 8192-token window, and an undecryptable stored secret raises `SecretDecryptionError` instead of reading as "not set".
- **Sign-in and sessions.** LDAP sign-in with StartTLS no longer always fails; a refresh token works once even under concurrency; sign-in no longer holds a database connection while hashing; two sign-ins cannot both take the last session slot; OIDC tokens without `sub` are refused; WebSockets close on token expiry, logout and revocation.
- **Search and files.** Trashed files no longer appear in search, counts, filters, suggestions or chat; files under takedown no longer leak to their owner in five places; transcription, preprocessing and speaker embeddings read the same audio track; tags stay inside the file's organization.
- **Operations.** Restarting the API no longer deletes locks and progress held by running workers; scheduled jobs fire on the first beat tick after their cron minute; backups only list and prune this install's own files; `./opentranscribe.sh update` stops at once when the migration fails and writes `.env` only after preflight and image pull succeed; `./opentr.sh backup`/`restore`/`remove`/`purge` no longer act on the live stack when `--fresh` is given.
- **UI.** Failed background loads no longer raise unhandled rejections; gallery filters show only the newest load; the Quarantine table, AI usage page and Microphone Recording labels fit and read correctly; the player time readout and menus work in right-to-left languages; general comments no longer export as 00:00:00.
- Email: Microsoft 365 rejections report a failed test instead of a 500; outgoing mail carries `Date`, `Message-ID` and a plain-text part.

### Security
- Directory outage no longer reveals which accounts exist: with LDAP configured but unable to answer, an unknown name answered 503 while a local account's wrong password answered 401, so the status told a caller whether the account existed (OWASP Authentication Cheat Sheet, "Authentication and Error Messages"). Every sign-in the directory cannot settle now answers the same 503 with `Retry-After` and the same body; a local password that was checked and refused is still counted toward that account's lockout (an outage is not a free guessing window, and an already locked account also answers 503), a correct local password still signs in, and a login that ran no password hash spends the time of one so response times stay comparable. The two outcomes stay distinct in the audit log (`DIRECTORY_UNAVAILABLE`, `INVALID_CREDENTIALS`). The login page shows "Sign-in is temporarily unavailable. Please try again shortly." for a 503 and counts down the server's `Retry-After`.
- MediaCMS imports percent-encode the media token where it is placed in the media-info URL, so a token holding `&`, `#`, `/` or a space cannot change the request path or query; the token from a `/api/v1/media/<token>` link is decoded first so it is encoded once.
- Directory sync no longer deactivates an account because a nested-group search failed. With `recursive_groups` on, an error during the nested group search (a socket failure or a server error result) used to read as "not a member of the required group" and the sweep disabled the account. It now reads as "could not ask": a socket failure aborts the pass as `directory_unavailable`, a server error result leaves that account unchanged and the run is reported as `degraded`; a group that does not exist is still a plain "no", and a membership found in any group still wins. The group-mapping test endpoint answers 503 in the same case.
- Image and CI builds install npm dependencies with `npm ci --ignore-scripts` (frontend and docs images, CI workflows, the shared setup action, the release rehearsal and the pre-commit installs), so no dependency's install script runs with the build's privileges, the hook the npm worms of 2025-2026 spread through. No package in either lockfile needs a script (the frontend's only one is the optional macOS-only `fsevents`; the docs site's are a `core-js` banner and an `@swc/core` binding check); frontend `check` and `build` and the docs build were run without them. `backend/tests/unit/test_npm_install_ignores_scripts.py` fails on any shipped-build install without the flag.
- Dependency refresh before the release: backend and frontend pins moved to current releases (Celery 5.7 with Kombu 5.7, SQLAlchemy 2.0.58, Pydantic 2.14.3, SvelteKit 3.4, i18next 27, and others), which clears every advisory reported by the OSV scanner and `npm audit` except one low-severity PyTorch advisory in a function this app never calls. The base images moved to PostgreSQL 17.12, Redis 8.2.11 and nginx 1.31.10. No package version named in the 2026 npm and PyPI supply-chain incidents (axios, keyv, cacheable, flat-cache, litellm, mistralai and others) is present in any lockfile.
- The backend, lite and Blackwell images build FFmpeg 8.1.4 from the signed upstream source (sha256 pinned, release signature checked against FFmpeg's signing key) instead of installing Debian's 7.1 package, which fixes CVE-2026-135736 (vf_deband) and CVE-2026-135743 (af_dynaudnorm); CVE-2026-75143 (librist) no longer applies because librist is not compiled in. The build enables only the external libraries the app uses (x264, LAME, dav1d, libwebp for the WebP thumbnails, OpenSSL for HTTPS), and the image build fails if an encoder the app names is missing and keeps every native decoder, demuxer, encoder, muxer and filter; one script, `backend/docker/ffmpeg.sh`, holds the version, checksum and flags for all three Dockerfiles, and the build fails unless the installed FFmpeg is that version with every library resolved. PyAV 18.1.1 (was 18.1.0, which fixes reading a stream, index entry or demux/decode iterator after its container is closed) is compiled against that FFmpeg, so the image no longer carries a second, bundled FFmpeg in `av.libs/`; PyAV stays on 18.x because faster-whisper 1.2.1 still calls an `av.open()` argument that 19.0 removed. With Debian's ffmpeg and curl gone, `libxml2` (CVE-2026-6653), `libtiff6` (CVE-2026-52490) and `curl`/`libcurl4t64` are no longer in the backend images. Healthchecks and `docker exec` probes of backend-image containers (API, Flower, the diar-native sidecar) use a standard-library probe, `backend/scripts/http_probe.py`, with curl's exit codes; the compose healthchecks fall back to curl only on an image that predates the probe (an images-only rollback). Upgrade with `update-full` (see the **Action** under Changed).
- `security/vex/ffmpeg.openvex.json` (OpenVEX) records CVE-2026-135736 and CVE-2026-135743 as fixed in FFmpeg 8.1.4, whose NVD range (`< 9.1`) misses the release/8.1 backport; `scripts/security-scan.sh` passes it to grype with `--vex`.
- **Action (PKI and trusted-header auth):** the backend no longer accepts identity headers from its own default gateway, even when `PKI_TRUSTED_PROXIES` or `PROXY_TRUSTED_PROXIES` covers it. On Docker that address is the host and every client the userland proxy relays, so a DN header sent to the backend port from the host was accepted as any user, admin included. Run the authenticating proxy as a container on the backend's network. A trusted-header proxy on the host pointed at the published backend port keeps working when `PROXY_SHARED_SECRET` is set (the matching secret authenticates the hop); without a secret, and always for PKI, it is now refused (the backend logs `this container's default gateway`). `./opentr.sh --with-pki` already does this, and now derives the allowlist as the project subnet without its gateway or loopback.

- **Action: production refuses to start** without a non-default `FLOWER_PASSWORD`, and bundled object-store encryption is on by default (`MINIO_KMS_SECRET_KEY` required; opt out with `MINIO_KMS_AUTO_ENCRYPTION=off` and `ALLOW_UNENCRYPTED_OBJECT_STORE=true`).
- **Action: LDAP verifies the directory's TLS certificate** by default (`LDAP_CA_CERT_FILE`, `LDAP_TLS_SERVER_NAME`, `LDAP_TLS_SKIP_VERIFY`); referrals are no longer followed.
- **Action: MediaCMS credentials** are only sent to the configured scheme, host and port; a source served over plain HTTP must be re-entered as `http://host`. Private network addresses need a super-admin allow-list.
- Request bodies are limited (`MAX_REQUEST_BODY_BYTES`, 1 MiB, 413); password-reset and verification requests take the same path whether or not the account exists; user text is escaped in HTML email; SMTP never sends credentials over an unencrypted connection.
- An OCSP response from a delegated responder needs the OCSP-signing key usage and a valid period; logout revokes tokens signed before a `JWT_ALGORITHM` change; authentication settings that fall back to `.env` are logged and counted (`security_state_degraded_total`); LLM calls are refused with `llm_budget_unavailable` when limits cannot be read.
- GitHub Actions are pinned to commit SHAs with least-privilege permissions.
- **Action: a forged `X-Forwarded-For` no longer escapes per-client rate limits.** The bundled nginx configs appended the client's own header, so a client whose address sat inside `RATE_LIMIT_TRUSTED_PROXIES` (every host-local request arrives from the Docker gateway) got a new rate-limit bucket per request; nginx now replaces the header with the address it saw. A load balancer in front of nginx now goes in nginx's realip config, not `RATE_LIMIT_TRUSTED_PROXIES` (Configuration > Environment variables).
- The API server believes `X-Forwarded-For` and `X-Forwarded-Proto` only from `RATE_LIMIT_TRUSTED_PROXIES` (uvicorn's `--forwarded-allow-ips` was every private range), so a LAN host that reaches the API port can no longer set its own recorded address or escape rate limits. uvicorn now runs with `--no-proxy-headers` and the app resolves both itself, so PKI header mode and trusted-header sign-in judge the proxy that sent the identity headers, not the forwarded end user (which refused DN-only PKI logins arriving through a trusted nginx).
- Audit records for admin settings, chat projects and conversations, takedowns, quarantines, authentication-setting changes and verification resends name the client, not the reverse proxy: they resolve the address through the same trusted-proxy rule as rate limits and sign-in.
- Managed editions: deleting an account now hands organization content to an administrator, so code that creates organizations must call `set_owner`.
- LDAP sign-in fails closed. A directory login that hits any unexpected error (including a search filter that names a placeholder other than `{username}`) is now logged on the server and refused with the usual 401, instead of surfacing as a 500. The typed username is escaped and inserted as data only, and braces in the filter template are parsed by a fixed rule rather than Python's string formatting.

## [0.6.1] - 2026-11-03

### Security


- **Credential handling for protected media imports.** The site login supplied with a protected
  media URL import is no longer passed to the background worker as a task argument. It is held
  encrypted in Redis for a limited time under an opaque reference, read by the worker when it
  runs (including on retries) and deleted when the import finishes or fails. If the entry has
  expired the import fails with a clear message and can be submitted again. A test now fails if
  any Celery task takes or is called with a parameter named like a secret. The API field
  description now states how the value is held.
- **Download URL construction for MediaCMS imports.** The media path returned by the server is
  now resolved as a URL reference against the configured MediaCMS address, and any result that
  differs in scheme, host or port is rejected before a request (or the user's token) is sent.
- **Audit records in the database can no longer be changed or deleted by the application.**
  A trigger on the authentication-configuration log, the support-access records, the erasure
  ledger, the takedown records and the legal acceptance records refuses `DELETE`, `TRUNCATE`
  and any update outside each table's lifecycle columns, while deleting a user or organization
  still clears only the actor pointer. In a single-role installation this is an accident guard;
  setting `POSTGRES_APP_USER` and `POSTGRES_APP_PASSWORD` makes it enforceable by running the
  backend and workers as an unprivileged database role (grants re-applied on every start,
  startup refused if the role turns out not to be effective). The owner password is removed
  from every service except the backend. Settings > Audit Logs shows the measured state and
  `GET /api/admin/security/audit-integrity` reports it to a super administrator. Migration v453;
  see Operations > Audit record integrity.
- **MediaCMS source matching.** A source configured with a port is now recognised, and its
  stored-credentials hint shown, for URLs on that port: one rule (case-insensitive hostname plus
  port, with the scheme's default port when none is given) is used by the backend and the upload
  form. The "stored credentials" hint now also reflects the user's own and shared sources, not
  only system-level ones.

### Added

- **Erasure receipts.** Every erasure measures each store it touches before and after the destroy and
  stores a numbers-only receipt (migration v452); an erasure is complete only with a verified receipt.
  A store that cannot be measured is reported unverified, never zero, and a re-check runs a minute
  later. An erasure now also removes the lockout record, object prefixes and noncurrent versions,
  multipart uploads, temporary objects and derived cache copies. Receipts are read through
  `/api/admin/gdpr/erasure-receipt/...`; single-file erasure is available. See Operations > GDPR
  erasure.
- **Self-service account erasure (off by default).** A signed-in user can request erasure of their own
  account from Settings after re-entering a password or authentication code, receive a receipt, and
  withdraw the request during a grace period (default 14 days, at most 21). A super administrator
  turns it on with `gdpr.self_erasure_enabled` and sets `gdpr.self_erasure_grace_days`. A database
  restore never revives a cancelled request or erases early. Migration v455. See User guide > Erase
  my account.
- **Index-level erasure reconciliation.** After a restore, the reconciliation pass checks each search
  index for rows of an already-erased subject in one batched query per index; an unreachable index is
  reported unverified, not clean.
- **Per-upload voiceprint statement and per-file opt-out.** The upload form can record the uploader's
  statement about speaker voiceprints for that recording (`granted`, `declined` or unspecified;
  migration v454). The file's owner can change it with `PATCH /files/{uuid}/voiceprint-consent`
  (support-access grants are refused). A declined file contributes no new voiceprints and is left out
  of speaker-profile averages, and declining queues a purge of the voiceprints derived from that one
  file only; profiles are never deleted, and a file under a legal hold or takedown is left alone.
  `privacy.voiceprint_upload_consent_required` makes the statement mandatory. Only the owner and
  organization administrators see the state.
- **File-scoped voiceprint purge, voiceprint retention and last-use tracking.** Voiceprints derived from
  chosen files can be removed on their own; the average voiceprint of each affected profile is
  recomputed and no profile is deleted. An opt-in daily sweep (`privacy.voiceprint_retention_months`,
  off by default) purges the voiceprints of files whose profiles have gone unused, and every speaker
  profile now records when it was last used (`last_interaction_at`). Recordings under a legal hold or
  takedown are skipped by every voiceprint purge.
- **Required legal documents before processing (off by default).** Two system settings name the legal
  documents a file owner must accept before their files are processed; the check fails closed and
  covers upload, URL and playlist import, watch sources, reprocess, re-diarize and retry. Super
  administrators configure it in Settings > Legal. Acceptance records now also store the
  organization, user agent, locale and scope. See Configuration > Required legal documents before
  processing.
- **Token usage for every LLM-backed task run.** Summarization, topic extraction, speaker
  identification and the LLM redaction detector each write one usage event per task attempt
  (`summary.tokens`, `topics.tokens`, `speaker_id.tokens`, `redaction.tokens`); a retry that spends
  tokens is counted, a redelivery of the same attempt is not.
- **`scripts/check-image-hygiene.sh`.** A fail-closed check that an image carries none of the build
  machine's files; the release now gates on it.
- **Release rehearsal Scenario D.** The model downloader runs from an empty cache, CPU only, in the
  image under test, before the other scenarios; a change to `download-models.py` now triggers a full
  patch rehearsal. The release test stage runs on an isolated `--fresh` stack with a fail-fast
  preflight.

### Changed

- **Behaviour change: LDAP over plain `ldap://` now requires StartTLS or an `ldaps://` address.**
  A plain `ldap://` server address with StartTLS off used to bind unencrypted; binds that would be
  unencrypted are now refused, and the admin connection test says so. Transport security is decided
  from the effective connection, so an `ldaps://` address works with the SSL setting off and
  StartTLS runs whenever it is enabled on a non-TLS server. Administrators of an `ldap://` directory
  should enable StartTLS or switch to `ldaps://` before upgrading. See Authentication > LDAP.
- **Accounts awaiting approval:** if the approval setting cannot be read, new accounts are held and
  pending accounts get 503 instead of being admitted.
- The development stack's override disables password expiry for the seeded admin
  (`DEV_PASSWORD_MAX_AGE_DAYS`, default `0`); production values are unchanged.

- The storage-key uniqueness check (`GET /api/admin/data-integrity/storage/keys`) and the erasure
  ledger and receipts (`/api/admin/gdpr/erasures`, `/api/admin/gdpr/erasure-receipt/...`) are
  API-only in this release; there is no admin screen for them yet.
- URL-import thumbnails are stored per media file, avatars under a per-upload key, and the
  `media_file` object-key columns are unique (partial unique indexes, migration v456). The
  migration never blocks startup: shared legacy thumbnails are regenerated, and shared originals
  are reported by `GET /api/admin/data-integrity/storage/keys` and resolved with
  `python -m app.scripts.split_shared_storage_paths`.

- The OpenSearch voiceprint write guard now re-checks the recording's own consent state on every write
  when the document names a file, and consent hooks receive that file id there.
- Fixed: the voiceprint retention sweep queued its purge with a `reason` argument the task does not
  accept; it now passes `purge_reason`.

- **Behaviour change:** erasures of an organization member are now re-run automatically after a
  restore, limited to rows created at or before the original erasure (newer work is never touched);
  rows with no creation time are reported. The reconciliation result key `org_member_manual_review`
  is replaced by `org_member_needs_review`. On the first passes after upgrading, reconciliation
  re-checks every historical completed erasure, bounded per pass.


- **Behaviour change:** legal acceptance records are no longer deleted with the account. Every
  deletion path (admin delete, GDPR erasure, the first-run wizard) now keeps them, pseudonymised
  by the database: the user link, IP address and user agent are removed, and the record is
  deleted after `legal.acceptance_retention_days` (default 2190 days, minimum 365) by a daily
  sweep. The records are pseudonymised, not anonymous; operators state their own lawful basis
  (see Legal documents). The database also refuses rewrites of an accepted record. Migration
  v451; its downgrade deletes the pseudonymised records.
- **The web server base image is now `nginx:1.31.8-alpine3.24`** (frontend and documentation images), up from `nginx:1.31.2-alpine3.23`.

### Removed

- `scripts/test-model-download.sh`, superseded by the scenario above (it ran `:latest` with
  `--gpus all` and was not wired into any gate).

### Fixed

- **A legal hold or takedown now stops deletes that bypassed it.** Deleting the summary or a speaker of
  a held file, and the per-file voiceprint opt-out, are refused for held or quarantined files; a
  self-service erasure re-checks the last-super-administrator rule when it falls due and stays open
  when its receipt could not be stored; and the audit guard allows cancelling a self-erasure
  request. Legal-hold and takedown audit events carry the held files.
- **One quarantine read rule.** Chat, tags, search and task exemptions now use the same rule as the
  media routes, and the thumbnail fetch for URL imports is pinned to the validated target.
- **Account admission on optional-auth routes.** Routes that also serve anonymous visitors now treat a
  pending, rejected or expired account as anonymous, as the protected routes already refused it, and an
  approval status outside the known values is refused like a rejection.
- **Sign-in when the account lookup fails.** If the account behind a sign-in attempt cannot be looked up,
  the attempt is refused with a single 503 instead of being counted against the submitted name, so a
  correct password through an alias can no longer clear or skip the account's lockout.
- **Session limit and consent banner.** An unrecognised concurrent-session policy value is enforced as
  `reject` (with a warning) instead of issuing the session unchecked, and a refusal or eviction at the
  limit is now audited. A failed read of the consent-banner setting no longer switches the banner off
  once this process has seen it enabled.
- **Authentication configuration.** A secret written over an older row is stored and read back as a
  secret, and the admin connection test for LDAP and OIDC returns a clear message instead of a 500
  when its client library is missing. The LDAP connection test now binds the way sign-in does,
  including StartTLS.
- **LDAP.** Every connection has a read timeout (a directory that accepts and never answers no longer
  holds a worker), and sign-in and the directory sweep compare the administrator username in the same
  form. The SSL-plus-StartTLS startup warning names the mode actually used.
- **Automatic recovery resets go through the guarded retry reset**, and auto-labelling reports a
  suggestion failure apart from a skip and validates its settings switches.

- **LDAP: transport security is now determined from the effective connection.** Unencrypted
  binds are refused, and the admin connection test reports a mismatched address and TLS setting.
- **Building the object-key indexes at startup no longer waits indefinitely on another session.**
  The background `CREATE UNIQUE INDEX CONCURRENTLY` waits for every open transaction in the
  database; a single idle-in-transaction session could hold it, and startup, for as long as that
  session stayed open. Each statement now waits at most two minutes, reports the index as not
  built, and the next start retries.
- **A slow local embedding-model registration no longer leaves a duplicate model.** When the
  registration outlived its wait, startup registered the same model a second time from the remote
  registry, leaving two models of one name. The name is now looked up again before registering
  another, and a lookup by name prefers the deployed model over an undeployed duplicate.
- **Schema migrations follow the database settings in force when they run.** The migration
  connection was resolved once at import time, so a process that changed its `POSTGRES_*`
  settings before calling Alembic still migrated the database it had started with. It is now
  resolved on each call; an explicit `MIGRATION_DATABASE_URL` still takes precedence.
- **"Open AI settings" from the summary dialog now shows the settings.** The link opened Settings
  behind the summary dialog, so nothing appeared to happen; it now closes the summary dialog first.
- **Deleting a file now also clears its search-index coordination keys.** The search sweep and the
  reindex dispatcher keep short-lived Redis markers named after a file; deleting the file inside
  that window left them behind until they expired.
- **A refused action in a support session shows one toast, in the user's language.** The same refusal
  was reported twice, once translated and once as the server's English sentence. The sentence is now
  translated at the call site and identical toasts on screen collapse into one.
- **A deletion that skipped every recording now says so.** When each recording in a purge was under
  a legal hold or taken down, the purge status carried no reason and the dialog and the per-recording
  voice identification toast read as a failure. The status now has an optional neutral `reason`
  (`files_protected`), and both screens say nothing was deleted because the recordings are kept.
  Strings added in all 12 locales.
- **AI feature availability with an invalid personal LLM setting.** A saved LLM configuration with a
  non-numeric temperature or context size is now reported as unavailable consistently, so
  background processing no longer queues AI work that can only be skipped, and a saved AWS Bedrock
  model without a region is refused when chosen for a chat.
- **WebSocket sign-in for accounts that are not admitted.** The WebSocket handshake now applies
  the account approval and expiry checks, so a rejected, expired or (while approval is required)
  pending account no longer opens a socket.

- **AI features with a broken personal LLM configuration.** When a user had an active LLM
  configuration that could not be used (missing, invalid or incomplete), AI features could fall
  back to the server-wide provider. They now report the AI feature as unavailable for that user
  instead, and never use another provider.
- **WebSocket sessions after sign-out everywhere.** The WebSocket handshake now applies the
  per-user revocation time (sign out everywhere, password reset, administrator session
  termination, role change) like the HTTP routes, so a token issued before it no longer opens a
  socket.

- **Tag permissions.** Attaching or removing a tag on a single file now needs `editor` access
  to the file, the same as the bulk tag action. Every tag-changing route (rename, merge, delete,
  promote, attach, detach, clean up) now refuses a support-access grant, as creating a tag
  already did. `GET /api/tags/for-files` and the single-file attach and detach routes now answer
  a file the caller cannot open exactly as they answer an unknown file ("File not found").



- **The model downloader's speaker-detection step no longer fails on every CPU run.**
  `scripts/download-models.py` transcribed synthetic sine-wave audio through whisperx before
  fetching the PyAnnote weights; whisperx found no speech in it and transformers 5.x raised
  `IndexError: list index out of range` on the empty batch, so the step exited with "Failed to
  download PyAnnote models: list index out of range". It now downloads
  `pyannote/speaker-diarization-community-1` directly and loads it the way the backend does,
  with no transcription or diarization run. The backend itself never used whisperx and returns
  an empty transcript for audio with no speech.
- **The model downloader now fetches every PyAnnote model the backend can load in-process,**
  not only the community-1 diarization pipeline: the WeSpeaker speaker-embedding model (used
  for voiceprints whenever the native diarization sidecar is unavailable), and, when your token
  has accepted their agreements, the `speaker-diarization-3.1` fallback with the repos its
  configuration names and the v3 `pyannote/embedding` model (512-dimension installs). Before
  this, an offline deployment had none of them and those paths failed on first use. An optional
  model the token cannot read is reported in the summary and does not fail the download.
- **A hardlinked model cache no longer fails the whole NLTK download.** NLTK 3.10 refuses
  multiply-linked files, so a cache seeded with `cp -al`, `rsync --link-dest` or a dedup copy
  failed all six NLTK packages. The downloader now gives each linked file in `nltk_data` its
  own copy first, and when it cannot (a read-only mount) fails once with the command that
  fixes it. See [Offline installation](https://docs.opentranscribe.app/docs/installation/offline-installation).

- The v0.6.0 backend and lite images shipped the build machine's gitignored files:
  `/app/mutants` (mutmut-mutated source), `test.db`, `celerybeat-schedule*` and
  `.import_linter_cache`. `backend/.dockerignore` now excludes them, and the frontend and docs
  ignore files exclude stray databases. The `test.db` held no rows. The published frontend and
  docs images were clean.
- `ensure_opensearch_models` fetched every model group into a throwaway container against
  `:latest`, and hid downloader failures behind `grep || true`. It now runs only the `opensearch`
  group, uses the install's `OT_IMAGE_TAG`, and prints a warning with the exit status and the
  last output lines when the downloader fails.
- `download-models.py --only opensearch` no longer requires `HUGGINGFACE_TOKEN`; the OpenSearch
  models come from artifacts.opensearch.org, so `ensure_opensearch_models` failed on installs
  without a token.
- `backend/.dockerignore` excludes each denylisted name at any depth (for example
  `app/.pytest_cache`), not only at the context root.

- `presign_revoked` reported `true` when only the original's tag landed (a failed thumbnail or
  playback-rendition tag was ignored) or when nothing enforced the tag (no MinIO presign
  identity, no S3 bucket-policy Deny). It is now true only when every object is tagged and the
  tag is enforced; `presign_tag_cleared` likewise covers every object.
- Cache key hardening: extracted-audio cache keys now start with the file id. Keys written
  before this are removed when their file is deleted, erased or taken down, and swept once at
  startup (`derived/` keys of the old audio shape only, every version on a versioned bucket, at
  most 5,000 per start, rerun until a pass completes; counts are logged).
- The startup storage probe no longer reports a refused delete of its own probe object in the
  media bucket as a missing takedown permission (a takedown never deletes there); it is logged
  as a leftover object instead.
- A MinIO presign identity cached as working is re-checked by presigning with it when the
  provisioning probe fails, so a stale per-process cache cannot report revocation as enforced.
- The startup quarantine-tag backfill resolves enforcement once and logs one summary line
  instead of one line per file.
- The quarantine dialog shows a success only for files whose links were revoked, and only the
  warning for the rest.

- Every delete path on a versioned bucket (file delete, GDPR erasure, the per-file and admin
  derived-cache purges, the legacy cache reclaim and the storage orphan sweep) now removes every
  version and delete marker, through one helper (`services/storage_versions.py`). A plain delete
  there left the recording, burned-in video and extracted audio retrievable by version id, and
  object lock (the storage half of a legal hold) only works on versioned buckets. A version that
  survives (legal hold, retention) now fails the delete and is named; the per-file cache purge
  used to log such failures at DEBUG and report the erasure complete. Versioning is read once per
  bucket and cached; a missing read permission never fails a completed delete. New IAM actions:
  `s3:GetBucketVersioning`, `s3:ListBucketVersions`, `s3:DeleteObjectVersion` (see Object storage
  in the docs).
- A re-upload no longer destroys a held failed duplicate: `cleanup_failed_duplicates` now goes
  through the guarded purge (legal-hold refusal, shared-key check, thumbnail, playback and
  derived-cache removal) instead of deleting the media object and row directly.
- A delete whose object versions could not be checked (both versioning reads refused) is reported
  `unverified`, and file purge and GDPR erasure record it as partial (`storage_unverified`) rather
  than complete. "Versioning off" is no longer cached, a store without versioning
  (`NotImplemented`) is not treated as a denial, a missing bucket is "nothing to delete", and an
  empty prefix is rejected like `None`.
- The audit `source_ip` and `X-Real-IP` are stored stripped, and IPv6 scope-id forms
  (`fe80::1%eth0`) are rejected consistently.
- A file purge no longer deletes an object key another media file still references (a URL
  import's per-video thumbnail, shared when the same video is imported twice).
- A malformed `X-Real-IP` from a trusted proxy is no longer recorded as the client address.
- An audit event OpenSearch rejects outright is now logged at ERROR, not WARNING: it is out of
  the searchable trail for good.
- Organization legal-hold audit events (`content.hold.place` / `content.hold.release`) name the
  held files (`details.file_uuids`, ids only, capped at 100). The hold's file links are deleted
  with the file, so the audit trail was the only place left to say what a hold had covered, and it
  did not say.
- An audit event whose client address is not an IP (a proxy's `unknown`, a hostname) is no longer
  rejected by OpenSearch's `ip` mapping and dropped from the searchable trail; the raw value is
  kept as `details.source_unparsed`.
- Deleting an account through `DELETE /api/admin/users/{uuid}` or `DELETE /api/users/{uuid}` now
  records the deleted account as the event's typed `target_user_id`, like every other
  `admin.user.delete` emitter, so filtering the audit log by the subject finds it.
- Support-access use (`support_access.used`) and platform content access
  (`platform_admin.content.access`) events carry `resource_type` / `resource_uuid` as typed
  fields, so an administrator filtering the audit log by a file now sees staff access to it.

- Re-running speaker detection on a file published its task directly instead of going through
  the shared dispatch check; it now applies the legal processing requirement itself.

### Security

- Quarantine hardening for media URLs: list and detail responses no longer mint a thumbnail
  or download URL for a quarantined file (the check lives in `set_file_urls`, with a guard
  test against a second writer); the thumbnail route applies the same platform-bypass rule as
  the other media routes, so an admin the bypass does not reach no longer sees a quarantined
  public file of another tenant; a cached bulk or document export result is re-checked
  against quarantine on replay, and a takedown drops that cached result.
- Test isolation: a fixture that patched the OpenSearch client re-export left its fake on the
  package for the rest of the worker, which made a tenancy test order-dependent; the pinned
  entry is now removed after every test.
- Quarantine no longer reports a clean success when storage refuses to revoke already-issued
  media URLs. On `STORAGE_BACKEND=s3` an app identity without `s3:PutObjectTagging` logged a
  single WARNING while the API answered 200, and issued URLs kept working for
  `MEDIA_URL_EXPIRE_SECONDS`. The file is still quarantined in the database (that is what every
  read surface gates on); quarantine and release responses now carry `media_revocation`
  (`complete`, `reason`, `enforcement`, `missing_permissions`, `exposure_seconds`, per-object
  outcomes), the audit event is recorded with outcome `partial`, the log is an ERROR naming the
  missing actions, and the admin UI shows a warning (all 12 locales).
- On S3, startup now probes whether the app identity can read and write object tags and list
  and delete in the cache bucket, and logs an ERROR naming each missing action and its bucket; an
  unreadable bucket policy names `s3:GetBucketPolicy`. The probe uses a per-boot key and the
  bounded no-retry client, never blocks startup, and can be turned off with
  `STORAGE_TAG_PROBE_ENABLED=false`.
- A takedown now deletes the file's copies in the cache bucket (download renders under
  `derived/`, and bulk ZIP and DOCX/PDF exports, found through per-file markers) and reports
  them; a copy it cannot list or delete makes the revocation incomplete
  (`copy_removal_failed`). An export or render finishing during a takedown is deleted after its
  upload.
- The S3 bucket-policy check is conservative: a Deny narrowed by an extra condition, a `Not*`
  element, a named principal or a prefix resource reads as `enforcement_unverified` instead of
  enforced. The `{"AWS": ["*"]}` principal, `s3:Get*` and a `*` resource are recognised.
- A quarantine and a release that race now leave storage matching whichever committed last,
  and each tag write reads the tag set back so a concurrent overwrite is reported, not counted
  as applied. A playback rendition that finishes during a takedown is tagged through the same
  path, and a refused tag is an ERROR.
- Organization-admin quarantine and release responses carry only `action`, `complete`,
  `exposure_seconds` and a generic `reason`; storage permissions and the enforcer stay on the
  platform route and in the server log.
- The audit event of a quarantine or release of an organization's file records only
  `complete` and a generic `reason` under `media_revocation` (and a generic error code), so the
  organization's audit read and export carry no storage permissions, enforcer or failed
  objects. Events on personal files, which only platform admins read, keep the full detail.
- Quarantine and release no longer hold a database transaction open across their storage
  calls, use a bounded storage client with no transport retries, and stop re-applying after
  `TAKEDOWN_SETTLE_DEADLINE_SECONDS`; when the database changed again after the last state
  that could be applied the result is reported incomplete (`state_changed`), never complete.
- A watch source's import history no longer links a quarantined file.

### Documentation

- S3 permissions quarantine needs (`s3:GetObjectTagging`, `s3:PutObjectTagging`,
  `s3:GetBucketPolicy`, optional `s3:PutObjectLegalHold`, and the probe's `s3:PutObject` /
  `s3:DeleteObject` on both buckets) and an operator recipe to verify an
  issued URL goes 206 → 403 → 206: Production Deployment, Object Storage, environment variables,
  upgrading to 0.6.0, `docs/abuse-and-takedown.md`.


## [0.6.0] - 2026-10-31

### Overview

OpenTranscribe 0.6.0 is a refinement release: a refreshed interface, settings that say what
they will do, speaker data you can trust, and a processing pipeline you can compose. It is a
standard upgrade. Back up first, then update; the database migrations run on their own when
the backend starts. A few behaviours are deliberately different afterwards and are listed in
[Upgrade Notes](#upgrade-notes).

**A refreshed interface.** The gallery, navigation, file page, upload wizard, notifications and
Settings were reworked from a UX review (#739-#758) and two consistency rounds (#1243, #1244):
one modal, one form-field style, one slider, one date-range popover, one empty-state layout,
lighter type and a single accent colour. Settings opens instantly and loads each section on
demand, the app starts faster (#1131), notifications clear themselves on a retention policy
(#1217), and rate limits say how long to wait (#788).

**Settings that say what they will do.** Transcription and Speaker Identification are separate
tabbed sections, Privacy and Redaction are one, data tools are tabs of Data & Storage, and a new
**Processing pipeline** page shows where each step of the next recording runs and which
providers receive the audio (#1227).

**Speakers you can trust.** A speaker's name now comes only from a person or a voiceprint match,
never from an AI guess on its own. Unassigning a speaker is a correction that every automatic
path respects and that survives re-processing the file (#1233). Removing a speaker removes
every copy of its voice (#1214), and you can name a speaker inline from the transcript (#1086).

**A composable pipeline.** Transcription and speaker detection are chosen independently, local
or cloud, and one resolver plans every run (#1224, #1225): local Whisper with pyannote.ai,
another provider's speaker detection with any transcription (#1226), and a record on every file
of which provider and model did each step (#1229). Lite is cloud-only for transcription and
speaker detection (#1228).

**Captions done properly.** One server-side segmenter with broadcast rules and per-script line
breaking now drives the player's captions, subtitle downloads and burned-in video (#1244).

**Translations.** Every new string ships in all 12 languages, the English source copy was
rewritten so it translates cleanly (#1220), untranslated admin strings were translated with a
guard so it cannot recur (#1234), and native-level reviewers checked each locale.

**Data integrity and reliability.** Orphaned search documents and stored files can be found and
removed from the admin UI (#1212), a delete now leaves nothing behind in any store, durations
are a recording's real length again (#969), search indexing retries until a file is searchable
(#1182), GPU work is admitted by available VRAM and host memory with recovery from out-of-memory
(#1081, #1073), and a file is never stranded or failed because its worker died.

**Security and tenancy.** Tenant isolation for organizations with audited, time-boxed support
access (#1122, `TENANCY_MODE`), tenant-owned tags and collections (#1050, #1051), password
security levels following NIST SP 800-63B-4 (#1127), session timeouts for external sign-in
(#1106), stricter CSP, CORS and cross-origin headers (#1028-#1030), and third-party telemetry
off by default.

### Upgrade Notes

0.6.0 upgrades in place like any release. The full walkthrough is in the docs:
**Operations > Upgrading to 0.6.0**.

- **Back up first** (`./opentranscribe.sh backup`, or `./opentr.sh backup` in a clone). The
  migration chain is one-way: rolling back means restoring that backup.
- **Amazon Transcribe now requires `AWS_TRANSCRIBE_BUCKET` (behaviour change, #1235).** If you use
  the AWS provider and never set it, the old fallback bucket `opentranscribe-tmp-<region>` was
  being used; it is gone. Create a private S3 bucket in your own AWS account (same region as
  `AWS_REGION`), set `AWS_TRANSCRIBE_BUCKET` to its name and restart, or AWS jobs and the Test
  connection button will fail with a message naming the setting. The credentials must be able to
  read, write and delete objects in that bucket. If the bucket belongs to a different account than
  the credentials, also set `AWS_TRANSCRIBE_BUCKET_OWNER` to that account id. A deployment whose
  network has no route to STS (for example a VPC with no STS endpoint) must set
  `AWS_TRANSCRIBE_BUCKET_OWNER` too: without it the account id is looked up from STS, and jobs fail
  with a message naming the setting. Objects left in the
  old `opentranscribe-tmp-<region>` bucket, if you own it, can be deleted.
- **Twenty-three migrations, `v397` to `v449`, run automatically at backend start.** They add columns
  and tables. The data changes are small and targeted: on installs with organizations, `v420`,
  `v422` and `v430` move tags, collections and legacy speaker/vocabulary rows into the right
  tenant; `v433` resets watch sources holding exactly the old 1-20 speaker default to "use my
  default"; `v434` moves users who chose pyannote.ai with no key and local transcription to
  Automatic (what they already got); `v436` (lite only) moves a "this server" speaker-detection
  choice to Automatic when the user's provider returns speakers. No transcript, speaker or
  voiceprint is changed by any of them.
- **Speaker labels that came only from an AI suggestion revert to `SPEAKER_NN`** until a person
  accepts or types a name. The search-index maintenance task re-indexes the affected files in
  the background (startup, then every 6 hours, 100 files at a time); no manual reindex.
- **Unassigning a speaker now blocks it from rejoining** that cluster and profile automatically,
  including after re-transcription. Name the speaker explicitly to undo it.
- **`ENABLE_DIARIZATION` is no longer read.** Each user's *Speaker detection* setting decides
  (default Automatic). If you relied on `ENABLE_DIARIZATION=false`, choose *Off* in that setting.
- **Lite is cloud-only for transcription and speaker detection.** Local Whisper and this
  server's speaker detection are no longer offered on lite; users with a text-only cloud model
  must pick pyannote.ai or a provider that returns speakers.
- **pyannote.ai runs when chosen.** A user with a pyannote.ai key and local transcription used to
  get local speaker detection silently; pyannote.ai now runs and bills that key.
- **`TENANCY_MODE` defaults to `auto`.** An install with no organizations is unaffected. An
  install with active organizations becomes multi-tenant: administrators need a support-access
  grant to open tenant content. Set `TENANCY_MODE=single` to keep the previous behaviour.
- **Installs that use organizations: two one-off commands after upgrading**, in the backend
  container: `python -m app.tasks.tenant_backfill_task` (stamps older search and voiceprint
  documents with their organization, #1115; manual, also the Celery task
  `tenant_backfill_organization_id`) and
  `python -m app.scripts.backfill_tenant_stamps --sync-voiceprints` (copies `v430`'s stamps
  onto profile voiceprints and lists ambiguous rows, #1110). Installs without organizations
  skip both.
- **Notifications auto-clear** (read routine items after 24 hours, unread after 14 days, cap
  100; errors and actionable items are kept). Change it with *Keep notifications for* in the
  notifications panel; the choice is per browser.
- **API changes:** `GET /api/files/{uuid}` answers 404 instead of 403 for a file you cannot
  access; `DELETE /api/asr-settings/config/{uuid}` and `DELETE /api/asr-settings/all` answer 200
  with the resulting pipeline instead of 204; `GET /api/files/{uuid}/suggestions` answers 204 when
  there are none yet; `GET /api/system/stats` no longer has `diarization_enabled`; the admin
  quarantine list returns owner and organization UUIDs and emails instead of integer ids. No
  endpoint was removed.
- **An AI-suggested speaker name is never the speaker's name until you accept it.** A speaker's
  name in search, chat, summaries and exports now comes only from a name you typed or verified,
  or from a voice match to a profile or promoted cluster at 75% similarity or more. The AI
  speaker-identification result used to become the name on its own once its confidence reached
  75%, so a guess could be indexed and cited as a person nobody had checked. It is still stored
  and offered in the speaker editor and suggestion lists with its confidence, and accepting it
  sets the name. The speaker API's segment speaker now carries `suggestion_source` so the UI can
  tell the two apart. **Existing libraries correct themselves:** the next search-index
  maintenance passes (startup, then every 6 hours, 100 files each) re-index every completed
  file whose speaker label came from an AI suggestion; no manual reindex is needed. Legacy
  suggestions with no recorded source are treated as AI suggestions, except where the database
  proves a voice match (the speaker is linked to a profile of that name, or a stored voice match
  links it to a speaker of that name at the same similarity): the upgrade records those as voice
  matches, so they keep their name.
- **Privacy controls: nothing is deleted or rewritten on upgrade, but results can change (#1280).**
  Migration `v445` adds an empty `organization_policy` table, both deployment switches default on,
  and no stored voiceprint or gender value changes. The person-level gender switch is the
  existing **Voice Attributes** setting (`speaker_attribute_gender_detection_enabled`): anyone who
  had already turned inferred gender off now has stored inferred genders hidden everywhere,
  including from collaborators on their shared recordings (confirmed genders stay; turning the
  setting back on restores them). Four more things change: the gender migration and combined
  speaker analysis respect each owner's gender setting, the consistency repair and v4 migration
  skip scopes with voiceprints off, and a remote LLM no longer receives the speaker-name gender
  comparison. Review **Settings > Privacy & Redaction > Redaction Policy** after upgrading. Installs that
  use organizations: run the tenant backfill above (it is manual) before deleting stored
  voiceprints; it also stamps voiceprint documents that earlier releases rewrote without their
  organization (cluster documents, and speaker documents rewritten by the consistency repair,
  the v4 migration, a speaker merge or the index rebuild).
- **Speaker names now record whether a person or a voiceprint wrote them (#1280).** Migration `v449`
  adds `speaker.identity_source` and marks as voiceprint-made only the existing identities there is
  positive evidence a voiceprint wrote: a verified speaker linked to a profile, whose name equals
  both its profile-match suggestion and the profile's name, where the profile already existed when
  the speaker was created and another speaker had been linked to it earlier (a person who types a
  name creates the profile afterwards, so a typed name that a later re-match rewrote is not
  marked). Everything else is treated as a person's, so it stays visible while voiceprints are off
  and a purge leaves it alone. A person who assigned an existing profile to a later speaker can
  still be marked, and a purge clears a marked name for good (turning the switch back on only
  un-hides). The count marked and the count of ambiguous rows left unmarked are logged at upgrade
  (`v449: recognised N existing speaker identities ... left M ambiguous ones unmarked`) and kept
  in `system_settings` under `privacy.identity_source_backfill`; the query that reads it and the
  comparison with unproven rows are in Operations > Upgrading to 0.6.0. Summaries and topics a
  language model already wrote are not rewritten.
- **Every speaker name, link and suggestion now records who made it, when and from what.**
  Migration `v449` also adds `speaker.identity_source_at`, `identity_source_user_id` (the person;
  empty for a task, and set to empty if the account is deleted), `identity_source_detail` and
  `suggestion_detail` (JSON, ids and identifiers only). A typed name, an accepted suggestion (voice
  or AI, with the provider and model), a profile assignment, a batch assignment and a cluster
  promotion or merge record the person and how; a voiceprint match, propagation or cluster join
  records the confidence, threshold, matched profile or speaker, embedding model and task; an AI
  suggestion records its provider and model and is still never applied by itself. The speaker API
  returns them read-only as `identity` and `suggestion`; the person (`by`) is shown only to the
  file's owner, an organization administrator and a platform administrator whose reach covers the
  file (any administrator in a single-tenant deployment; in a multi-tenant one only under a
  support-access grant, recorded like any other platform access). An account under erasure is
  shown as `{"erased": true}` with no id, name or email. While voiceprints are off
  they are hidden with the machine identity they describe, a purge clears and counts them
  (`identity_provenance_cleared`, `suggestion_details_cleared`), and they never reach the search
  index or a language model. Only the current state is kept; the full change history is tracked in
  #1336 (v0.7.0) and a review of the queries these columns need in #1337. The foreign key to
  `user` is added last in `v449`, so logins and provisioning are blocked only briefly instead of
  for the whole backfill; a development or `--fresh` database stamped at the first shape of `v449`
  needs a downgrade to `v448` and a new upgrade (Operations > Upgrading to 0.6.0).
- **A voice-match suggestion on a speaker a person verified is no longer shown while voiceprints
  are off, is no longer recorded, and a purge clears it (#1280).** The matchers do not write a
  voice suggestion, its confidence or its detail onto a speaker a person verified (unless the
  match replaces that identity); while voiceprints are off the suggestion block of such a speaker
  is withheld, as for any speaker, and the name the person gave stays; the voiceprint purge clears
  the suggestion columns of such a row (never its name, verified mark, profile link or identity
  record), counts them in `suggestions_cleared` and `suggestion_details_cleared`, and the residual
  check measures them. A person's accepted-suggestion record keeps only that the suggestion was a
  voice match, not its similarity score.
- **Transcript export API:** `GET /api/files/{uuid}/export` accepts `format=md` and answers 400 for
  `docx` and `pdf`, which use the new asynchronous `POST /api/files/{uuid}/export/document`.
  Backend images are about 26 MB larger (Noto fonts). No migration.
- **`update` and `update-full` recommend a backup before upgrading.** They print the backup
  command and the newest backup in `./backups` before the stack is taken down, since the
  upgrade migrates the database and migrations are one-way.
- **The bundled object store is now Silo, not MinIO.** The `minio` service runs
  `docker.io/pgsty/silo` (a maintained fork of MinIO), pinned by digest, on the same data volume.
  The service name, `MINIO_*` settings, ports and bucket names are unchanged and `.env` needs no
  edit, but the image changes: offline and air-gapped installs must save and load the new
  reference. Snapshot the media volume and back up the database first. Downgrading to MinIO on a
  volume Silo has used is not guaranteed safe, so rollback means restoring the snapshot.
  See **Operations > Object storage** and **Upgrading to 0.6.0 > Object store: MinIO to Silo**.

### Added

- **Restricted organization collections (#1275).** An organization collection is shared by every
  member, which is wrong for a legal matter or an HR review. The creator or an organization admin
  can now restrict one (**Edit collection**, or when creating it): only its creator, the
  organization's admins and the people it is shared with can see the collection, open the files in
  it through it, search it, or scope a chat to it. Everyone else gets "not found", exactly as for
  a collection that does not exist: it is absent from every list, from a file's own collection
  list, from upload and auto-label targets (an AI-suggested collection that matches a hidden name
  is skipped, never created or joined), and from a support-access grant. Switching takes effect at
  once, with no reindex; members who lose sight of a collection are told so (the notice carries no
  name) and their list drops it. `PATCH /api/collections/{uuid}/visibility`; `visibility` and
  `can_change_visibility` on every collection response. Names stay unique per organization, so a
  hidden collection's name still blocks reuse (the one thing a member can infer). Migration
  `v446`.
- **Content-access auditing (#1277).** A super admin can now record who opens a recording,
  requests its media (a stream URL or a download) or exports a transcript, subtitles, a summary
  or a chat: **Settings > Audit Logs > Content access auditing**. It is off by default because it
  writes many events (about 34 KB a day per active user, shown on the switch); a repeat view
  within 15 minutes is recorded once, downloads and exports never are. Events carry the file or
  collection by id (`resource_type`, `resource_uuid`), never a name, title or text, and name the
  resource's tenant (`tenant_scope`), so an organization admin sees events about their
  organization's files and never a member's personal ones. New capability keys
  `audit.content_access`, `org.audit_logs` and `org.legal_hold`.
  Adding or removing files in a collection (by hand, by the AI auto-labeller or by bulk grouping)
  is always recorded as `collection.membership.change`, and collection and tag shares now carry
  the typed resource fields and no longer put the collection's name in the event.
- **Organization legal holds (#1276).** An organization administrator can hold files, or a whole
  collection (its files now and every file added later), from **Settings > Legal holds**
  (capability `org.legal_hold`, off in the community edition). A held file cannot be deleted, purged
  by retention, erased with an account or reprocessed; a held collection cannot be deleted and a held
  file cannot be taken out of it. Releasing a hold keeps its record, frees only the files nothing else
  holds, and retries any account or erasure request that was waiting on them. The reason is visible to
  the organization's administrators only and is never copied into an audit event; placing, releasing
  and every refusal are audited (`content.hold.place`, `content.hold.release`,
  `content.hold.refused`). Files and collections show a **Legal hold** badge saying who holds them.
  New: `GET/POST /api/org-admin/holds`, `GET /api/org-admin/holds/{uuid}`,
  `POST /api/org-admin/holds/{uuid}/release`, and a `hold` field on `GET /api/files/{uuid}` and on
  collections. The bulk delete reports a held file as `FILE_UNDER_LEGAL_HOLD` per file.
- **Organization audit log (#1277).** An organization administrator now has **Settings > Audit
  log** (capability `org.audit_logs`, off in the community edition): the organization's own events
  filtered by member, event, outcome, dates and a file or collection id ("everything that happened
  to this file"), with names and titles resolved at read time inside the organization only, plus a
  CSV or JSON export of up to 10,000 rows. New: `GET /api/org-admin/audit-logs/export`, and
  `user_uuid`, `target_user_uuid`, `resource_type` and `resource_uuid` filters on
  `GET /api/org-admin/audit-logs`. The platform export `GET /api/admin/audit-logs/export` now
  shares the organization export's reader and writer, so the two cannot drift: it gains the
  tenant and resource columns, always writes a header row, and reports a cut-off in
  `X-Export-Truncated`. Every export is itself an `audit.export` event.
- **Word and PDF transcript export (#1278).** The transcript **Export** menu now offers
  **Word Document (.docx)** and **PDF Document (.pdf)** beside the existing formats. A new
  **Document Export Options** dialog sets timestamps, speaker names, comments, line numbers
  (restart each page, continue, or none) and page size (A4 or US Letter); choices are remembered per
  browser. A PDF page is a fixed grid of 25 numbered lines, so "page 3, line 12" means the same
  thing everywhere; Word uses its own line numbering. Arabic and Hebrew lay out right to left per
  turn, Arabic, Indic scripts and Thai are shaped, and Chinese, Japanese, Korean and Thai wrap by
  character. The document is built on the server by a background job
  (`POST /api/files/{uuid}/export/document`, then the existing export stream), so the redaction
  policy and the administrator export floor are applied when the job runs and cannot be bypassed
  from the browser; a refusal says why (scan unfinished, policy unavailable, too long, fonts
  missing). Gated by the `exports.documents` capability (default on, enforced on the server).
  New dependencies: python-docx (MIT), fpdf2 (LGPL-3.0, unmodified), uharfbuzz (Apache-2.0); the
  backend images now carry about 26 MB of pinned Noto fonts (SIL OFL 1.1), recorded in `NOTICE`.
  See [Document export](docs-site/docs/features/document-export.md).
- **Markdown transcript export (#564).** A **Markdown (.md)** entry exports the transcript with
  YAML front matter (title, language, participants, export date, redaction state) and
  speaker-labelled turns, escaped so transcript text cannot become Markdown structure.
- **Takedown notice records (#1254).** Quarantining a file now writes a durable record in the same
  transaction: the legal notice it acts on (type, date received, an opaque reference, the internal
  basis, who handled it) and, per file, its outcome (open, counter-notice, upheld, released), or an
  explicit "no notice (operator action)" reason. The quarantine request must say which, so a
  quarantined file without a record cannot exist (a wire change on
  `POST /admin/files/{uuid}/quarantine`). The records survive a purge, an account deletion and an
  organization erasure, and hold no requester name or contact detail. New: a Takedown notices panel
  and a compliance export (CSV or JSON, spreadsheet-formula safe, audited), a "My takedown notices"
  section so an owner whose file vanished can always see why and how to dispute it, and an optional
  email to owners (one per owner per notice, with a delivery log). Migrations `v443` and `v444`.
- **Privacy controls for voiceprints and inferred gender (#1280).** One restrict-only policy
  answers two questions for a person and organization: may voiceprints exist and be matched, and
  may gender be inferred. The deployment, the organization and the user each hold a switch, an
  extension may add a platform ceiling, and any layer that is off turns the feature off; a read
  that fails counts as off. A switch hides data and never deletes it, and it is enforced three
  times: the pipeline plan schedules no speaker-recognition step (the pipeline view says so),
  every stage that makes or uses a voiceprint checks again when it runs, and every OpenSearch
  write of a speaker, profile or cluster document is refused for a forbidden scope. Reads follow:
  voiceprint-based suggestions, clusters and shared-profile matching disappear, inferred gender
  serializes as null, and the cluster actions that would create voiceprints answer 409
  `voiceprints_disabled`. Admin batch jobs skip forbidden scopes and report `skipped_by_policy`.
  New screens: a deployment card (Settings, Privacy & Redaction, Policy), an organization
  **Privacy policy** panel for organization administrators, and a "Recognize speakers across my
  recordings" switch beside Voice Attributes. Wherever gender is shown or configured, the interface
  now says it is inferred automatically from voice and can be turned off (gender inference stays on
  by default); the copy is in all 12 languages. New routes: `GET /api/privacy/effective`,
  `GET|PUT /api/privacy/me`, `GET|PUT /api/admin/privacy-policy` and
  `GET|PATCH /api/org-admin/policy`. A consent hook (`register_voiceprint_consent_hook`) lets a
  consent implementation veto creating or sharing a voiceprint. Both deployment switches default
  on and an upgrade changes no stored data: the new `organization_policy` table (migration `v445`)
  is empty until an organization saves a choice. The person-level gender switch is the existing
  Voice Attributes setting, so someone who had turned it off already has inferred gender hidden
  (see the upgrade notes). See [Privacy
  controls](https://docs.opentranscribe.app/docs/features/privacy-controls).
- **Privacy policy details across the API and admin tools (#1280).** While gender is off for a
  recording's scope, every response that embeds a speaker returns the inferred gender and its
  voice-versus-name alignment (the stored `attribute_confidence` keys `gender`, `alignment` and
  `alignment_hint`) as null: the file detail, `GET /api/files/{uuid}/segments` and the responses of
  a segment text edit and a segment speaker reassignment. `GET|PUT /api/user-settings/speaker-attributes`
  answers for the active organization: `gender_detection_enabled` is the effective value and the new
  `gender_locked_by` is `platform`, `instance`, `organization` or null (a person's own switch is
  never reported as a lock). Plan previews, which name no recording (the pipeline view and the ASR
  switch previews), are judged in the organization the request works in; a real recording is judged
  in its own organization. `GET /api/embeddings/migration/status` carries `policy_skipped`
  (`files_total`, `files_skipped`, `scopes_total`, `scopes_skipped`, `locked_by`);
  `POST /api/embeddings/migration/start` answers 409 `voiceprints_disabled` only when every
  recording is in a scope with voiceprints off, and otherwise names what it will skip. The
  consistency check reports `skipped_by_policy` and no longer counts a missing voiceprint in such a
  scope as missing. The organization audit log labels `org.policy.change`,
  `privacy.voiceprints.purge` and `privacy.gender.purge`. A gender purge leaves a speaker profile's
  gender alone, because only a person confirming it sets that value. The organization redaction
  floor is stored and served by `/api/org-admin/policy`; its screen follows in v0.7.0 (#1279). A
  community install has no organization layer, so that route answers 404 there.
- **A voice-matched speaker name follows the voiceprint switch (#1280).** While voiceprints are off
  for a recording's scope, a name that only a voiceprint match supplied is no longer printed as the
  speaker's name: not in the file detail or segment pages (`resolved_display_name`, `status_text`,
  `resolved_speaker_name`, which used to be computed before the redaction ran), not in the
  `txt`/`json`/`csv`/`md`/`srt`/`vtt` exports, the Word and PDF documents, the captions or the
  subtitle downloads, and not in the search index or the speaker roster chat resolves names
  against. The speaker shows as its diarizer label until a person names it; a name a person typed or
  verified stays. One function, `canonical_speaker_label_for_row`, decides it everywhere. Changing a
  voiceprint switch (a person's, an organization's or the deployment's) queues the existing debounced
  re-index for the files such a name decides, so the search index follows the switch both ways.
- **Speaker matching can no longer be judged in the wrong organization (#1280).**
  `SpeakerMatchingService.find_and_store_speaker_matches` takes its tenant from the speaker's own file,
  so a caller that left the organization out (the batch script did) is still held to that
  organization's voiceprint switch; the argument is now only a hint that can narrow the answer.
  The embedding-only `match_speaker_to_known_speakers`, `match_speaker_to_profiles` and
  `match_speaker_to_profile` refuse a call that names no organization instead of treating it as personal.
- **Removed an unused speaker-suggestion path (#1280).** `speakers._process_single_speaker`, the
  single-speaker twin of the list builder, had no caller; with it went
  `SmartSpeakerSuggestionService.consolidate_suggestions`, `_get_profile_suggestions_optimized` and
  `_execute_profile_knn_search`, which only it reached. The speaker list uses the batched path, which keeps
  the voiceprint-policy and tenant gates; their tests now drive that path.
- **Delete stored voiceprints and inferred gender (#1280).** Once a switch is off, an organization
  administrator, a super admin or the person themselves can permanently delete what it hid:
  `POST /api/org-admin/policy/purge`, `POST /api/admin/privacy-policy/purge` (personal workspaces,
  or everything on a single-tenant deployment; refused with 403 in a multi-tenant one) and
  `POST /api/privacy/me/purge`. The request must carry `"confirm": "PURGE"` and the interface makes
  the person type it. A purge is refused (409 `policy_still_enabled`) while its switch is still
  on, runs in the background as `privacy.purge_voiceprints`, repeats itself about a minute later
  to catch a write that raced the switch, and is audited with counts only
  (`privacy.voiceprints.purge`, `privacy.gender.purge`). Profiles, names, avatars and
  assignments a person verified are kept. Backups and search snapshots keep their copies until they
  rotate. Progress: `GET /api/privacy/purge/{task_id}`.
- **An organization's redaction floor is stored in core (#1279).** An organization's forced
  categories, PII entities, custom words, toxicity threshold and export and LLM-egress masking are
  kept in `organization_policy` and combined with the floor a registered resolver returns,
  strictest wins, so a deployment that already supplies floors from its own tables keeps working.
  It can be read and changed with `GET|PATCH /api/org-admin/policy` (the `redaction_floor` field,
  available while the `redaction.policy` capability is on); each change is audited as
  `org.policy.change` with field names only. The Settings screen for the floor is not in this
  release.
- **Missing authentication email is now obvious (#1240).** When no email configuration is
  designated and no `SMTP_*` settings exist, password resets, invitations and verification links
  cannot be delivered. The Auth Email tab now names the cause (never designated, deleted, or
  disabled), carries a marker so you do not have to open it to find out, and escalates when
  email verification is required (new local accounts cannot sign in). A super admin sees the same
  notice on the Invite form, the first-run wizard summary lists whether authentication email is
  configured, and a failed invitation explains that the invitation was saved as pending and where
  to fix mail. `GET /api/admin/auth-config/email/designation` gains `deliverable` and
  `verification_required`. New docs page, [Email delivery](https://docs.opentranscribe.app/docs/authentication/email-delivery),
  covers why a relay or your own mail provider is needed (blocked port 25, SPF/DKIM/DMARC) and
  how to set up SMTP, Google Workspace, Microsoft 365 (Graph) and Exchange; three pages that sent
  you to the wrong screen for the designation are corrected.

- **Download and switch local transcription models from Settings (#1246).** A super admin can
  download any model on the shipped list (`GET /api/admin/local-models`, `POST .../download`,
  `POST .../download/cancel`) from **Settings → Transcription → Local models**, with a disk-space
  check, live byte progress, cancel, and one download at a time across the deployment. Setting a
  downloaded model active asks only the Whisper workers to restart, after running jobs finish, and
  the screen confirms the switch when every restarted worker reports the new model. One catalog
  (`app/core/local_whisper_catalog.py`) now feeds the Settings list, the server's allow-list and
  `scripts/download-models.py`, which stays for first-time setup. `/asr-settings/local-model/set`
  now refuses a model that is not on the list (400) or not fully downloaded (409), model discovery
  no longer counts a half-finished download as present, and `/local-model/restart` answers 409
  `gpu_worker_not_found` instead of signalling every worker when no Whisper worker answers.
- **Which cloud transcription providers users may choose (#1246).** A super admin can enable
  only some cloud providers for plain users (`GET`/`PUT /api/admin/asr-providers`) and can
  forbid users from adding keys of their own; the credentials users then rely on are the
  administrator's shared ASR configurations, which the same endpoint lists as "key set" flags
  per provider and per organisation. A provider that is not enabled is refused by the pipeline
  plan, so dispatch, switching the active configuration and the speaker-detection choice all
  refuse it with a fixed sentence (`asr_provider_not_allowed`, `diarizer_provider_not_allowed`),
  and creating or re-pointing a configuration answers 409. Admins and the server's own
  `ASR_PROVIDER` default are never blocked. With nothing set, every provider stays available.

- **Amazon Bedrock accounts in the UI**: a Bedrock LLM configuration now carries its own AWS
  region and, optionally, an access key (key ID, secret and session token). The credentials are
  write-only: stored encrypted at rest, never returned by any endpoint, never logged and never
  echoed in an error (a validation error no longer repeats a submitted key). Blank fields use
  the server's own AWS credentials (an IAM role is the better choice on AWS), and a shared
  configuration's credentials are used for the users it is shared with without being sent to
  them. Test connection runs with the credentials you typed and tells apart rejected
  credentials, access denied, a model not enabled for the account, a base model id that needs
  an inference profile, and an unavailable region, each as a fixed sentence. Administrators
  also see whether the server's credential chain resolves
  (`GET /api/llm-settings/bedrock/server-credentials`, admin and super_admin), by source kind
  only.

#### UI and UX

- **The Hugging Face access token can be entered in Settings.** Every other credential for a
  model or processing step already could; this one was only readable from the server
  environment. Settings > Speaker Identification > Speaker Engine (super admin) has a
  "Hugging Face access token" card with a status chip (saved in Settings / from the server
  environment / not set), Save, Replace, Remove and Test. The token is write-only: stored
  encrypted, never returned (not even a suffix), never pre-filled, and the audit log records
  that it was set or removed, not the value. A saved token wins over the server environment's,
  and a running worker uses a new one at its next model load (within about a minute, no
  restart). New super-admin endpoints: `GET/PUT/DELETE /api/admin/hf-token` and
  `POST /api/admin/hf-token/test`. Every model loader now resolves the token through one
  function (`services/huggingface_token.get_hf_token`), and a structural test fails any other
  reader of the environment variable.
- **Rate limits say how long to wait (#788).** A 429 carries the real time until the limit
  resets in `Retry-After` (exposed to the browser), toasts say "Try again in N seconds", the
  login button counts down, chat shows a countdown banner, and a rate-limited retry stays
  disabled until the wait is over.

- **Filter the gallery by owner (#966).** `GET /api/files/owners` lists the owners of files you
  can already see, and the file list takes an `owner=` filter, shown in the sidebar's Ownership
  section.

- **Downloads and processing times in the notifications panel (#569, #753).** A download gets
  one row that moves through preparing, downloading and done or failed (a row left over from a
  reload becomes an error). Completed transcription, summary and topic notifications show
  *Completed in* how long processing took, and every notification type has its own icon.

- **A *Skip to main content* link**, and an accessibility scan that now covers 8 surfaces in
  both themes (#785).

- **Settings sections can open full screen.** File status opens full screen with *Back to
  Settings*, and the browser's Back button reopens Settings on the same section.

- **Icons on the gallery Tags and Collections buttons.** They reuse the tag and folder glyphs the
  notifications panel already uses, so the toolbar's three buttons all lead with an icon.

- **Notification auto-clear, as an inbox retention policy (#1217, UX review item 15).**
  Notifications used to persist until dismissed. A pure prune pass
  (`$lib/notifications/retention`, injected clock, no timers) now runs on app load, when a
  notification is added, and when the panel closes — never while it is open, so rows do not
  vanish mid-read. Read, successful, informational items are removed 24 h after they were marked
  read; unread ones after 14 days; the list is capped at 100, dropping the oldest read
  informational rows first, then the oldest unread ones. Errors, warnings, in-flight items,
  actionable/system notices (shares, takedowns, reindex, migration, group changes) and any
  unclassified type are never removed. Every notification type is classified in one map with a
  test that fails on an unclassified type. A **Keep notifications for** control in the panel
  footer offers 24 hours after reading (default), 7 days after reading, or Never auto-clear (the
  100 cap still applies to routine successful items); the panel says how many were cleared the
  next time it is opened. The notifications and this choice are stored per browser. All 12
  locales.

- **Transcription notifications carry the OpenTranscribe logo (UX review item 14).** The
  notifications panel showed a generic document glyph for `transcription_status`; it now shows the
  product mark (`assets/logo-icon.png`, decorative `alt=""`), with the tag glyph already shared by
  topic and auto-label notifications and the folder glyph by collection notifications.

- **One shared slider (`ui/RangeSlider`) and one slider stylesheet
  (`styles/range-slider.css`).** Every slider in Settings (toxicity threshold, forced-toxicity
  threshold, auto-label confidence, speech-detection sensitivity, repetition penalty) and the
  two chat generation controls now share one rounded design: label, live value badge, filled
  native slider and hint, with a visible keyboard focus ring and a disabled state. The design
  lives in `--slider-*` custom properties that the audio player progress and volume bars also
  read, replacing about 40 repeated values in `VideoPlayer` and `PlyrMiniPlayer` with no visual
  change. Structural tests fail on a raw `type="range"` input or on thumb rules declared outside
  the shared stylesheet.

#### Settings

- **Per-user switches for the automatic AI suggestions (#1148).** After a transcription the app
  automatically asked the configured AI provider for speaker names and for tag/collection
  suggestions, with no way to stop either. *Settings -> Speaker Identification -> Voice
  Attributes* now has **Suggest speaker names automatically with AI**
  (`auto_llm_speaker_identification`) and *Settings -> AI & Chat -> Auto-Labeling* has **Suggest
  tags and collections automatically after transcription** (`auto_topic_extraction`). Both
  default to on, so nothing changes until a user turns one off; both state that transcript text
  goes to the AI provider and are disabled with an explanation when none is configured. Resolved
  user > system default (`auto_llm.*` system settings) > on, by one helper used by every automatic
  dispatch and by the post-transcription recovery sweep, which no longer re-queues a step the user
  turned off. Manual buttons and explicit reprocess stage lists are unaffected. The Voice
  Attributes note that said turning detection off also stops AI name suggestions is gone: they
  are decoupled.

#### Speakers and speaker data safety

- **Name a speaker inline from the segment's speaker menu (#1086).** Typing a name in the
  segment speaker dropdown names that speaker for the whole file and suggests matching profiles
  as you type. Blank names, `SPEAKER_NN` labels and the current name are refused; the old *Add
  speaker* entry is now *New speaker for this segment...*.

#### Pipeline composition and lite

- **One resolver decides how a recording is processed, and `GET /api/user-settings/pipeline`
  shows it (#1224).** Transcription and speaker detection are now planned together by one pure
  function (`services/pipeline_plan.py`) instead of string checks spread over the pipeline: for
  the user's transcription engine (local GPU, local CPU, cloud) and stored speaker-detection
  choice it decides which detector runs, where (this server or a named cloud vendor), on which
  queue, how speaker turns are merged into the text (word or segment timing), and that
  voiceprints are always computed on this server. The new read-only endpoint returns the four
  steps (transcription, speaker detection, speaker identification, AI features) with where each
  runs, whether audio leaves the server, and any blocking or advisory issue as a stable code
  plus a fixed sentence. A new speaker-detection source, `asr_config`, names another saved
  provider's speaker detection (`diarization_asr_config_uuid`, covered by the #1109 lock). The
  ASR catalog and `/asr-settings/status` now report `supports_diarization` per model,
  `timestamp_granularity` (`word` / `segment` / `none`) and the speaker-count hints each
  provider actually sends.

- **Every transcription / speaker-detection combination the plan allows now runs (#1225).**
  Dispatch resolves the pipeline plan once and every stage reads it from the chain context:
  - **Local Whisper + pyannote.ai** runs pyannote.ai after the transcript is saved, on the
    `cloud-asr` queue (no GPU slot held while the vendor works). It used to run this server's
    detector silently.
  - **The tiny/base CPU models detect speakers** through the same post stage. They used to
    force speaker detection off.
  - **Automatic + a text-only cloud model** detects speakers on this server after the
    transcript is saved: per word with word timestamps, per segment with segment timestamps
    (reported as the `segment_timing_only` warning). A model with no timestamps stays refused.
  - **A cloud speaker-detection failure is non-fatal**: the transcript is kept without
    speakers, and the reason is recorded as a fixed sentence.
  - **One voiceprint interface** (`services/voiceprint_extractor.py`:
    `extract(audio_path, turns) -> per-speaker 256-d vectors`), free when this server's engine
    already produced vectors, otherwise the CPU embedding stage, exactly once per run.
  - **One metering terminus per run.**
  - The ASR-side switches (`set-active`, `clear-active`, first-config auto-activation, the
    promotion on delete) re-plan too. A switch that would make the stored speaker-detection
    choice unrunnable is refused with the settings PUT's 409, and the responses carry
    `pipeline_issues`. `POST /api/asr-settings` reports `auto_activated`.
  - A plan refusal is reported with the new `pipeline_not_runnable` reason, in all 12 locales.

- **Another provider's speaker detection, with any transcription (#1226).** Speaker detection
  can be set to a saved ASR configuration (source `asr_config`, from #1224): that provider is
  asked to transcribe with its speaker labels on, its speaker turns are kept and its text is
  thrown away (never stored or logged). Every catalog model that returns speakers works this
  way (Deepgram, AssemblyAI, OpenAI `gpt-4o-transcribe-diarize`, Google, Azure, AWS,
  Speechmatics, Gladia, pyannote.ai STT), each verified through its own response parser.
  **That provider bills a full transcription for it**, on top of whatever transcribes the
  text, and the audio is sent to it; the pipeline view already warns
  (`diarizer_double_billing`). With cloud transcription it runs in parallel with the
  transcription; with local transcription (GPU or the tiny/base CPU models) it runs in the
  post stage on `cloud-asr` after the transcript is saved. Choosing a configuration with the
  same provider and model as the transcription uses that provider's own speakers, with no
  second call. A configuration that is gone, no longer shared, text-only or whose key no
  longer decrypts fails the file with a fixed sentence (reason `pipeline_not_runnable`, never
  retried automatically); a vendor failure keeps the transcript without speakers, as for
  pyannote.ai.

- **Settings > Processing pipeline, and speaker detection that says what it will do (#1227,
  #1219).** A read-only page, first row of the Transcription & Speakers group, shows the next
  recording's four steps (transcription, speaker detection, speaker identification, AI features)
  with where each runs (this server, or the named cloud vendor), one note naming every vendor
  that receives the audio, the speakers and timing badges of the transcription model, whether the
  speaker range is used, and the plan's problems as fixed translated sentences keyed by the
  server's stable codes, each with a link to the tab that fixes it. On a lite deployment it says
  there is no GPU and shows a stored local selection as a blocking problem. The Speaker Detection
  card gains *Another provider's speaker detection* (a picker of your saved providers that return
  speakers, with the double-billing and audio-sent note, only where you may bring your own
  provider keys), a *where it runs* chip, and before-you-save notices for Automatic with a
  text-only model (speakers will be detected on this server), a model with segment timing, a model
  with no timestamps, and lite; the local option is not offered on lite and a source the
  administrator locked is shown read-only instead of hidden. The transcription provider list and
  config editor show *Speakers included* / *Text only* and *Word timing* / *Segment timing* /
  *No timing* per provider and model, and *Speakers via adapter (extra billing)* on a provider
  used only for its speakers; lite hides the local model controls. 60 new strings in all 12
  languages. Deleting, activating or clearing a provider reports what it did to the pipeline
  (speaker detection reverted to Automatic when the deleted provider was its source, and any
  blocking problem it leaves, each by its code), creating a first provider that was not made
  active says so and why, and a refused change shows its own sentence. On lite the provider
  editor offers no local provider and the Speaker Engine tab shows the read-only reason instead
  of the local engine controls. Toasts now wrap to three lines before they are cut.

- **Each file shows how it was processed (#1229).** The file page has a new collapsible
  **Processing** section beside File details, and the file status details list the same rows:
  for transcription, speaker detection, voiceprints, summary, topics and speaker-name
  suggestions, which provider and model completed the step and whether it ran on this server
  or in the cloud (plus the transcript's timing granularity). Recorded per step in one new
  column, `media_file.processing_provenance` (Alembic `v437`), written by a single atomic
  statement so steps finishing together cannot overwrite each other; it never holds a URL, key
  or configuration id. `GET /api/files/{uuid}` and `GET /api/my-files/{uuid}/status` carry it
  as `processing_steps`, display-ready. Files processed before this show what was recorded at
  the time and **Not recorded** for the rest, never a guess. The pyannote.ai speaker-detection
  service now records itself as `pyannote.ai` (it used to record `pyannote`, the local engine's
  id, so a cloud run displayed as the local engine), and a cloud transcription provider that
  returned its own speakers is now recorded as the speaker detector. The old models row under
  File details (with its untranslated "Whisper:" label) is replaced by the new section.

- **pyannote.ai API key form (#1204).** *Settings -> Speaker Identification -> Speaker Detection*
  has a write-only key field (never shown again once saved, stored encrypted) with test
  connection and remove, shown when users may bring their own provider keys. Choosing the
  pyannote.ai cloud service without a saved key is refused with an explanation instead of
  silently producing a transcript with no speakers.

#### Captions

- **Captions are cut on the server, with broadcast rules, and play in the file page (#1244).**
  One segmenter (`services/captions/`) now produces every caption: the player track, the
  subtitle download (`GET /api/files/{uuid}/subtitles`, SRT / WebVTT / TXT), the bulk subtitle
  ZIP, the burned-in video and the SRT/VTT transcript export, so the player and every download
  agree. Rules: at most 2 lines of 42 characters (16 for CJK), 17 characters per second reading
  speed (10 for CJK), 1 to 7 seconds per cue, a pause of 1.5 s or more always ends a cue, a
  2-frame gap between cues. The speaker's name appears on the first cue of each turn; a name too
  long to share a line gets its own. New `GET /api/files/{uuid}/captions` serves the WebVTT track
  the player shows (gated like a transcript read, `Cache-Control: no-store`); the player follows
  the redacted/original toggle and the viewer's CC choice, and each line takes the direction of
  its own text.

- **Per-script line breaking (#1244).** Japanese kinsoku, katakana words and number + counter kept
  whole, Thai/Lao/Khmer/Myanmar broken only at word boundaries the recognizer reported or at
  Thai syllable-safe points, display-column width for wide scripts. Dictionary-free, so a
  Chinese or Japanese break can still fall inside a word. When word timing no longer matches the
  text, cue times are interpolated by character position and the WebVTT says so in a `NOTE`.

#### Translations

- **Admin-settings strings translated in every language, with a guard so it cannot recur (#1234).**
  About 130 long strings (SAML, content redaction, proxy, redaction policy, embedding consistency,
  local auth, SCIM tokens) had been copied from English into seven locales because `check:i18n`
  only counts keys. They are translated, and `untranslated.test.ts` now fails when a long value in a
  non-English locale equals the English one unless the key is allowlisted with a written reason.

#### Media and transcription

- **AIFF, WMA, ALAC, AVI, WMV and other formats browsers cannot play now play (#1044, Alembic
  `v421`).** Preprocessing queues an AAC/M4A rendition for exactly those files
  (`media.create_playback_rendition`, CPU queue) and records it in `media_file.playback_path`;
  the original stays the download. `/stream-url` reports whether the original, a converted copy
  or the audio track is playing. Uploads also accept FLV, AMR, AC-3 and MP2. Files uploaded
  before this play once they are reprocessed.

#### Data integrity tooling

- **Orphaned-data cleanup in the admin UI, and a storage sweep (#1212).** Storage objects whose
  `media_file` row was removed outside the app (raw SQL cleanup, a database restore or reset
  against a persisted object store) were never reclaimed. New admin routes
  `GET /api/admin/data-integrity/storage/counts` (dry run), `GET .../storage/status` and
  `POST .../storage?confirm=true[&force=true]` delete them as a background task, with the same
  guards as the search-index reconcile: refused when PostgreSQL holds no files, a 10% ratio
  guard that `force` overrides, a per-file PostgreSQL re-check right before deletion, and a
  one-hour grace period for recent objects. Audited as `admin.data_integrity.storage_purge`
  with counters only. *Settings -> Data Integrity* now shows orphaned search documents and
  stored files (counts and bytes) and has a **Remove orphaned data** action behind a
  confirmation dialog; a refused sweep is explained and can be overridden after a second
  confirmation.

- **Repair for durations shortened by #969.** `POST /api/admin/media-duration-backfill`
  (`super_admin`, dry run by default) restores each file's real container duration where it had
  been overwritten by the speech extent. It never lowers a duration and re-indexes what it changes.

- **Reviewable, forced reconcile of orphaned search documents.** *Data Integrity* counts now list
  the orphaned keys (up to 200), and a reconcile the ratio guard refused can be forced with
  `POST /api/admin/data-integrity?force=true&confirm=true` (`force` without `confirm` is a 400).

#### Reliability, GPU and operations

- **VRAM admission per GPU stage, and recovery from CUDA out-of-memory (#1081).** Each stage
  reserves its estimated peak from a per-worker budget (total VRAM x `GPU_VRAM_BUDGET_FRACTION`,
  0.85, minus what the loaded models hold) and waits in line when it does not fit, up to
  `GPU_VRAM_ADMISSION_TIMEOUT_S` before the task is requeued. On a CUDA OOM, Whisper retries with
  half the batch (`GPU_OOM_MAX_HALVINGS`, 2). A broken CUDA context requeues the task and
  restarts the worker (`GPU_POISONED_MAX_REQUEUES`, 2), after a context probe so a transient
  error does not.

- **GPU concurrency is capped by host memory (#1073).** A GPU worker runs at most
  (memory limit - `GPU_HOST_BASELINE_MB`) / `GPU_PER_TASK_HOST_MB` tasks at once
  (`GPU_HOST_MEMORY_ADMISSION=false` logs the decision without enforcing it), with gauges
  `gpu_worker_concurrency_{configured,host_memory_cap,effective}`. `GPU_CONCURRENT_REQUESTS` now
  also sets the worker's thread concurrency, so the two always agree (#1072).

- **Per-task worker metrics (#1161).** With `WORKER_METRICS_PORT` set, every Celery worker serves
  `celery_task_total{task,outcome}` and `celery_task_runtime_seconds{task}`.

- **`ENGINE_SHARED_VOLUME_ENABLED` (#1151)** turns off the shared-volume WAV handoff between the
  worker and the speaker engine for multi-node deployments (it follows `PIPELINE_SCRATCH_SHARED`
  when unset).

- **diar-native 0.3.3**, with its CUDA memory settings (`SPEAKRS_CUDA_MEM_LIMIT_MB`,
  `SPEAKRS_CUDA_CONV_SEARCH`, `SPEAKRS_CUDA_CONV_MAX_WORKSPACE`) passed through.

- **Celery queue-wait metrics (#1172).** Every task message is stamped with its publish time
  (header `x-ot-published-at`). Workers with `WORKER_METRICS_PORT` set now serve
  `celery_task_queue_wait_seconds{queue, task}` (publish, or ETA if later, to task start; buckets
  0.1 s to 2 h) and `celery_task_queue_wait_missing_total{queue}` (messages from an older
  producer); the backend's `/metrics` and `/metrics/queues` serve
  `celery_queue_oldest_message_age_seconds{queue}`, the age of the oldest message still waiting.
  Labels are bounded to the configured queues and registered tasks plus `other`. Caveats
  (producer/worker clock skew; redelivered messages include the failed attempt) are in
  Operations → Monitoring.

- **`API_MEDIATED_UPLOAD_ENABLED` server setting (#1008).** Default `true` (no change). Set
  `false` to keep every file byte out of the API process: `POST /api/files` answers 404 before
  reading the body, `/api/system/capabilities` advertises `api_mediated_upload_enabled`, the
  browser never falls back from the presigned path to that route (a failed presigned attempt
  is retried on the presigned path), and `/files/prepare` answers 503 instead of handing out a
  fallback when it cannot plan a presigned upload. Presigned single-PUT and multipart uploads
  are unchanged.

#### Security, tenancy and sign-in

- **Support-access grants and `TENANCY_MODE` (#1122).** New `TENANCY_MODE` setting (`auto`,
  `multi`, `single`; default `auto`). New API under `/api/support-access`,
  `/api/org-admin/support-access` and `/api/users/me/support-access` for requesting, approving,
  denying, revoking and auditing time-boxed platform access to a tenant, plus a break-glass route
  for `super_admin`. New tables `support_access_grant` and `support_access_use` (migration
  `v432`), and the `X-Support-Access-Grant` request header.

- **Deployment-locked settings via capability keys (#1109).** New capabilities, all `True` by
  default (no change for self-hosted installs), let an operator's capability resolver lock
  values the deployment owns. Each is enforced on the server, not just hidden:
  `transcription.model_choice` (a client `whisper_model` on prepare/complete/reprocess is
  ignored, so a request can no longer route a file to CPU transcription),
  `transcription.diarization_source` and `transcription.advanced` (writes are ignored, reads
  report the default, and the transcription task ignores values stored before the lock),
  `speaker_attributes.migration`, `media_sources` and `audio_extraction` (their routes return
  404; per-user media sources are not used for downloads), and `admin.flower` (the Flower
  `auth_request` probe denies). The UI hides each control, and the upload and reprocess model
  pickers show "managed by your deployment" instead. None of these has a platform-admin
  bypass, and the task-time checks run without a request, so a resolver should answer them
  per deployment rather than per tier.

- **Password security levels in the admin UI (#1127).** Settings -> Authentication -> Local has a four-card picker (Basic / Standard / Hardened / Custom) that previews the exact rules before saving, and controls for the individual values under Custom (length, composition, expiry, history, minimum age), the breached-password check (level default / on / off, with installed-list status), the optional online lookup, and MFA for administrators. New `basic` level: 8 characters, no composition rules, no expiry or history; opt-in only. `standard` and `hardened` are the new names of `nist` and `stig`, which keep working as aliases. Defaults are unchanged: existing installs stay on `hardened`, new installs get `standard` from `.env.example`. Saves are validated server-side and audit-logged.

- **Breached-password list is now an on-demand download built from Have I Been Pwned (#1107).** No password list is shipped in the repository. `./opentranscribe.sh download-models password-blocklist` builds the top 100,000 most-breached passwords as SHA-1 hashes only from the Pwned Passwords range API (no licensing or attribution requirement) into the model cache; the offline package includes it. If none is installed the check is skipped with one startup warning. `PASSWORD_BLOCKLIST_PATH` accepts hash files and legacy plaintext files.

- **Idle and absolute session timeouts for external identity-provider sessions (#1106).** A
  token whose sign-in time is older than `SESSION_ABSOLUTE_TIMEOUT_MINUTES` is refused with
  `session_expired` (`EXTERNAL_SESSION_ABSOLUTE_TIMEOUT_ENFORCED`, default on), and the browser
  adds an idle warning with *Stay signed in* focused first. `GET /api/auth/methods` reports both
  timeouts. Built-in sessions are unchanged.

- **MFA can be required for administrators** (`MFA_REQUIRED_FOR_ADMINS`, default off; needs MFA
  enabled), passwords are NFKC-normalised, and an optional online breached-password lookup
  (`PASSWORD_HIBP_ENABLED`, default off) complements the downloaded list (#1107).

- **`user.platform_super_admin_link_authorized` (#993, Alembic `v397`).** An escape hatch for a
  deployment with its own audited admin-grant process to let an externally authenticated
  `super_admin` sign in. Defaults to false and nothing in this repository sets it.

- **Locked-account management and the quarantine queue in the admin UI.** Administrators can
  see and unlock locked accounts, and review, quarantine and release taken-down files from the
  existing takedown backend (#576).

#### Test and CI

- **`--purge` for the eval corpus injector (#1222).** `python -m app.scripts.corpus_injection
  --corpus C --user U [--seed S] --purge --yes` removes what a previous injection wrote for that
  one (corpus, seed, owner) namespace through the same destroyer every delete path uses, so
  OpenSearch chunks, speaker embeddings and clusters go with the rows. A file is selected only
  when its uuid matches the one the injector derives, `--dry-run` lists, and a bare `--purge`
  refuses. `scripts/cleanup-test-data.py` now also sweeps files stamped with a registered test
  seed. The synthetic and search-quality fixtures tear down through it.

- **Test runs clean up after themselves, and `./opentr.sh test-cleanup` sweeps what an
  interrupted one left (#1195).** `scripts/cleanup-test-data.py` gains store planes for leaked
  test OpenSearch indexes and ingest pipelines, MinIO buckets and test objects, scratch Postgres
  databases, `/tmp` trees and labelled throwaway docker resources, plus speaker profiles and
  clusters in the row sweep. Only registered test shapes are ever candidates; production names
  are refused, a mixed-stack port set is refused, and everything younger than the liveness
  cutoff (now registered by every pytest run) or `--min-age-minutes` is kept.
  `scripts/cleanup-test-leftovers.sh` runs its Tier A pass once or in the background against
  one named stack. The gate scripts now also sweep at the END of a run, from an EXIT trap.

- **Accessibility and visual gates.** The axe baseline is a per-surface, count-keyed ratchet
  over 8 surfaces in both themes, and the visual baselines were re-captured for the new UI with
  web fonts awaited, model-output chips masked and capture refused against an empty corpus
  (#973).

- **`dev-<git-sha>` image versions** are accepted by the build script and never move `:latest`.

### Changed

- **Bundled object store: MinIO to Silo.** MinIO removed its Docker Hub images, `quay.io` now
  refuses anonymous pulls and the community repository is archived, so `docker-compose.yml`
  pins `docker.io/pgsty/silo:RELEASE.2026-10-26T00-00-00Z` by digest (multi-arch, anonymous pull).
  It keeps the `MINIO_*` variables, the `/minio/*` routes and MinIO's on-disk format.
  The offline docs and the backup guide reference the new image and client. NOTICE now
  attributes MinIO and Silo.

- **Transitive dependencies are now pinned to the versions the release image was built and tested
  with.** 50 packages (the OpenTelemetry family, pyannote-core/metrics/pipeline, thinc/spacy
  support libraries, uvloop, tornado, pyjwt, ...) were unpinned, so every image build floated to
  the newest release and the dev venv, CI and the image disagreed. `check-dependency-parity.sh`
  now also reads direct-URL installs (the pyannote fork, `en_core_web_sm`) by version instead of
  reporting them as missing from the venv.

- **Switching voiceprints off now hides names and links a voiceprint made, wherever they are shown
  (#1280).** An auto-accepted match, a retroactive match, an upload-time cluster join and a
  profile link added by propagation are recorded as voiceprint-made and hidden while the speaker's
  file has voiceprints off: the speaker shows its diarizer label and no profile link, in the speaker
  list and name directory, a profile's occurrences, and every other place a name is printed. A name
  a person typed, accepted, assigned or confirmed (including promoting a cluster to a profile) is
  never hidden. Merging two speakers keeps the survivor's own origin; clearing a name keeps a
  machine link as a link and nothing else.
- **Cross-recording speaker views, previews and prompts follow each recording's voiceprint switch
  (#1280).** A speaker's "other recordings" list, its administrator debug twins, the speaker
  preview, the speaker-merge notification and the topic-suggestion prompt used to read the raw
  name and profile link, so a recording that only a voiceprint link connected, a voiceprint-made
  name, or the match confidence showed while voiceprints were off. Each recording is now judged by
  its own switch. Skipping a voice suggestion in the Inbox no longer makes it count as a person's
  confirmation: it stays hidden while off and a purge clears it. A voiceprint link added to a name
  a person typed hides, and a purge removes, the suggestion and confidence of that match with it.
  A profile rename no longer writes the new name into a speaker whose link is hidden.
- **A purge finishes what it started and measures what it reached (#1280).** A cluster centroid
  document the first pass could not delete is carried to the second pass instead of being forgotten
  with its deleted cluster row, so a purge can no longer report success with a centroid still
  indexed. An organization purge also deletes and measures documents carrying its own stamp that
  have no database row; the query that selects clusters outside the scope is an anti-join instead
  of `NOT IN`, which did not finish on a million speakers; a person's purge no longer deletes a
  promoted cluster another member owns; and `speaker_links_removed` no longer counts markers whose
  profile was already deleted.
- **A purge now reverts, deletes and verifies (#1280).** Stored voiceprints are selected by what
  the database says belongs to the purged scope (the recording's tenant, the profile's, the
  cluster's members'), not by the stamp on each search document, so a document written before the
  tenant backfill is found by its organization's purge and is out of reach of a member's personal
  one. A purge reverts voiceprint-made names and links to unnamed and unlinked, removes those
  speakers from promoted clusters, deletes speaker matches with either side in the scope
  (counted separately when the other side is another scope's), and trims a cluster that also holds
  another tenant's speakers instead of deleting it. Every pass reports the exact count removed per
  store (what OpenSearch reports, not the number of ids asked for), then measures what it should
  have removed in a fresh session after an index refresh. Anything left makes the purge fail; a
  check that could not run is "not verified", never clean. The audit events carry the actor, the
  scope's ids, the targets, the per-store counts and the residual, and `GET /api/privacy/purge/{id}`
  returns the same (`counts` is now grouped per store, plus `residual`, `residual_ok`,
  `residual_unverified` and `audit`). The purge dialog shows them in all 12 languages.
- **The admin gender migration, the embedding consistency repair and the v4 embedding migration
  now honor the privacy policy (#1280).** The speaker-attribute (gender) migration and the
  combined speaker analysis used to write gender for every file; they now skip files whose owner
  has gender prediction turned off or whose deployment or organization forbids it, and a forced
  reset leaves those files alone. The consistency repair no longer re-creates missing voiceprints
  for a scope with voiceprints off. The v4 migration skips such files and reports `skipped_by_policy`
  at finalize, so the index that goes live holds no voiceprints for those scopes (their old
  documents stay in the preserved backup index). With the default switches on, none of this
  changes anything.
- **The speaker-name step no longer sends a gender comparison to a remote LLM (#1280).** The
  voice-versus-first-name gender cross-reference is added to the speaker-identification prompt
  only for a local provider (loopback, private network or a compose hostname), matching how masked
  text is handled. Remote providers get the prompt without it, even with gender inference on.
- **A held file can no longer be reprocessed or retried, and a refusal says who holds it
  (#1276).** The 409 `FILE_UNDER_LEGAL_HOLD` that a delete of a held file already answered now also
  carries `held_by` (`platform`, `organization` or both), and a reprocess or retry of a held file
  answers it too, because regenerating the transcript replaces the evidence a hold keeps. Editing
  the transcript is still allowed. "Held" now means held by the operator OR by an organization
  hold: delete, cancel-upload, account deletion, the retention sweep, GDPR erasure (which defers
  the file, and keeps an organization's row while it has an active hold), the duration backfill
  and the completion clock all ask one place, `hold_guard`, and a scan test fails on any new
  reader of `media_file.legal_hold`. Releasing the operator's hold no longer lifts the storage
  object lock while an organization hold still covers the file. New tables `content_hold` and
  `content_hold_file` (`v447`); the screens and API to place a hold follow in the same release.
- **The capabilities endpoint knows who is asking (#1274).** `GET /api/system/capabilities` now
  resolves the caller optionally. A platform surface a deployment hides from tenants (for example
  the quarantine and takedown-notice queues) is still shown to platform staff, an active
  `super_admin`, because the server already lets them use it; tenants, plain admins and anonymous
  callers get exactly what they got before, and the community response is unchanged for every
  role. Gates that admit no staff bypass (`NO_PLATFORM_BYPASS`) are never overlaid. The response
  is now `Cache-Control: private, no-store` with `Vary: Cookie, Authorization`.
  `CLOUD_SEAM_VERSION` is now 10; see `docs/design/v060_downstream_changes.md`.
- **The bundle-budget build gate shows its margin, and derived builds can pass a capped allowance
  (#1255).** `npm run build` now prints the exact headroom of both the root layout node and its
  static closure on every run, pass or fail, and flags anything under 512 B as `LOW`; a failing
  run used to name only the metric that failed. A deployment that replaces `$lib/cloud` can set
  `BUNDLE_BUDGET_ALLOWANCE_NODE_BYTES`, `BUNDLE_BUDGET_ALLOWANCE_CLOSURE_BYTES` and a required
  `BUNDLE_BUDGET_ALLOWANCE_REASON` at build time instead of skipping the gate; the allowance is
  capped in core, printed on every run, and a malformed value or misspelled name exits 2. The
  base budgets are unchanged. The seam module's header now lists what an overlay must keep cheap
  and why, and `seamContract.test.ts` pins its exports and static importers.
- **Local server detection is a disclosure**: in the LLM configuration form, "Local LLM servers"
  is hidden for providers that never run locally (OpenAI, Anthropic, OpenRouter, Bedrock) and
  collapsed for Ollama, vLLM and Custom, with the result in its summary line ("1 running",
  "none detected") and Rescan inside. With no provider chosen yet it opens by itself when a
  server is reachable. "Use this" behaves as before.
- **Bedrock**: the form no longer says the region and credentials are "configured by your
  administrator"; the default model is now an inference-profile id
  (`global.anthropic.claude-haiku-4-5-20251001-v1:0`), because newer Claude models refuse a bare
  on-demand model id. A Bedrock stream or test error no longer repeats raw provider text that
  could contain a credential.

#### Speakers and speaker data safety

- **An AI-suggested speaker name is never the speaker's name until you accept it.** A speaker's
  name in search, chat, summaries and exports now comes only from a name you typed or verified,
  or from a voice match to a profile or promoted cluster at 75% similarity or more. The AI
  speaker-identification result used to become the name on its own once its confidence reached
  75%, so a guess could be indexed and cited as a person nobody had checked. It is still stored
  and offered in the speaker editor and suggestion lists with its confidence, and accepting it
  sets the name. The speaker API's segment speaker now carries `suggestion_source` so the UI can
  tell the two apart. **Existing libraries correct themselves:** the next search-index
  maintenance passes (startup, then every 6 hours, 100 files each) re-index every completed
  file whose speaker label came from an AI suggestion; no manual reindex is needed. Legacy
  suggestions with no recorded source are treated as AI suggestions.

- **The Speakers page: Review, groups-only Clusters, one gender badge.** The *Inbox* tab is
  renamed *Review* (old `?tab=inbox` links still work). The Clusters tab lists groups only,
  matching what *Re-cluster All* builds (one-speaker clusters still drive matching but are not
  listed unless they are named or promoted to a profile), and when it is empty while speakers wait for review it points to Review.

#### UI and UX

- **Every dropdown and popover opens toward the side with room (#1245).** The gallery owner filter
  used to open downward and fall below the fold. One shared placement rule now flips a panel above
  its trigger when there is no room below, caps its height so it scrolls inside, keeps it on screen
  (right-to-left included) and stops a scrolling sidebar or dialog clipping it. A test fails for a
  new dropdown that skips it.
- **A refreshed interface (#1243, #1244).** Every dialog is built on one modal with one width
  scale; one stylesheet styles every text input, textarea and select; the date range picker is a
  popover shared by the gallery and file status; empty states share one layout and action row;
  every menu and export item has an icon; one rounded slider design. Type is lighter (semibold is
  the heaviest weight, and chat and search no longer read as all-bold), link-coloured text uses
  one token, section headings are sentence case, and the stray indigo and purple accents are
  gone.

- **Navigation (#754).** The bar reads Gallery, **Transcript Search**, **AI Chat**, Speakers.
  **File status** moved into **Settings > System** (its own page and links still work), and the
  duplicate *All files* tab is gone.

- **Gallery toolbar and status (#747, #749, #750, #967).** The toolbar has two rows: title
  search with Add media, Collections and Tags; then the file count, Select items, sort and view.
  An empty library and "no files match" are told apart. The filter panel collapses, takes typed
  dates, has file-type icons and duration chips. Grid and list share one status indicator with a
  real tooltip, and list columns give way by list width so Status is never clipped.

- **The file page is organized around editing speakers (#748, #755, #756).** Player, then an
  actions bar (Export, Edit speakers, Download), then the speaker editor or tags and
  collections, analytics and metadata. Comments sit under the transcript. *Jump to current
  playback position* replaces the scrollbar minimap that could rewind playback, and the search
  page and file page open transcripts in the same view.

- **Settings is regrouped (#861, #1243).** Account, Transcription & Speakers, AI & Chat, Media &
  Output, Billing & Team, Administration, System. The search box is a fixed pill and the sidebar
  scrolls to the active row. File Retention, Media Cache, Database Backups, Data Integrity,
  Search & Indexing and Speaker Embedding System are tabs of one **Data & Storage** section.
  Every tabbed section keeps its tab strip in view while it scrolls, and the Speaker Engine tab
  explains itself in a third of the words with the detail under *How it works*. Old section
  links still open the right tab.

- **Upload wizard.** *Generate AI summary* is a positive switch, the last step is *Review*, and
  the tags step fits its content (#751).

- **New application and docs icons**, from the clean OpenTranscribe mark.

- **Upload wizard and tray polish (UX review items 4, 6, 9, 12).** The Tags and Collections steps
  now use the same searchable multi-select dropdown as the filter sidebar, **Create collection**
  opens the gallery's own create-collection dialog (name, description, default summary prompt)
  instead of a private inline field, the button on the step before Review now says **Review**
  (the redundant "Review with defaults" button is hidden on that step), and the upload tray's
  active count is a white pill with blue text (5.17:1; the old amber was 3.10:1 on the header).
  The queued/completed counts are white (5.17:1, were 3.51 and 3.68). Adds two strings
  (`uploader.selectTagsPlaceholder`, `uploader.selectCollectionsPlaceholder`) in all 12 locales.

- **Gallery filter sidebar and list, from the UX designer review (#750, #747, #749).** The
  sidebar sections now follow the list columns: Type, Speakers, Duration, Date, Status, Tags,
  Collections, Language (only with more than one language), Ownership. **Ownership is one
  section**: All/Mine/Shared chips plus the searchable owners dropdown. The **file-size filter is
  removed from the UI** (owner decision; size is a proxy for duration) and the dead filename
  search block in the sidebar is deleted; the API's `min_file_size`/`max_file_size` parameters
  are unchanged. The gallery toolbar reads **Tags, Collections, Add media** (Add media
  rightmost). The sort control's direction arrow now points **down for descending and up for
  ascending**, on the gallery and on `/search`. List-view headers are title case at weight 500
  instead of uppercase 600, the status column uses the same size as the other columns, and the
  grid's speaker count is translated (it was a hardcoded `spk` in every language). Unused filter
  locale keys are removed from all 12 locales.

- **Faster start and navigation (#1131).** Modals load on demand (the root layout went from
  217 KB to 15 KB gzipped), startup requests run concurrently, nginx serves precompressed assets
  with HTTP/2 on TLS, and the logo banner is a quarter of its old size. Settings paints at once
  and loads each section lazily with a skeleton, prefetching the rest while idle and on hover.
  The session check shows a navbar-shaped frame with *Retry now* instead of a spinner, the
  gallery preloads during sign-in, and route code is warmed after sign-in.

#### Settings

- **File status and the task health monitor are one Settings row with two tabs (#1245).** *Status*
  (everyone) shows what is happening to your files; *Recovery* (admins) finds stuck work and restarts
  it. The old Task Health link still opens Recovery. The four recovery actions are standard
  secondary buttons, each with a title and a one-line explanation of what it does and that it
  covers every user, and the retry card and the actions card share one card style.
- **Organization Context help moved into an info icon (#1245).** The large "How it works" card at
  the bottom is gone; the same four points open from an icon beside the title. The Create and Edit
  Collection dialogs lose their tinted intro card too. Every info icon is now a real button that
  opens on hover, focus or tap, closes on Escape and stays on screen.
- **Settings: Watch Sources tabs and merged Privacy & Redaction.** Watch Sources is split into
  Sources, Email Notifications and Global Settings tabs (the last two for `super_admin` only),
  and its Save button is the standard right-aligned action. *Content Redaction* and *Redaction
  Policy* are now two tabs of one **Privacy & Redaction** entry; the policy tab is shown locked
  to admins and absent for plain users, and the old `redaction-policy` section id still
  deep-links to it. *Engine Configuration* became the **Speaker Engine** tab of Speaker
  Identification (same `super_admin` gate). The User Management *Invite user* and *Add user*
  buttons use the standard primary/secondary styles with a proper gap.

- **Settings: Transcription and Speaker Identification are two tabbed sections.** The
  Transcription group is now **Transcription & Speakers** with two rows. **Transcription** (words)
  has the tabs Language, Provider & Model, Vocabulary and Accuracy & Cleanup; **Speaker
  Identification** (who spoke) has Speaker Detection, Voice Attributes, Speaker Engine and
  Maintenance. Speaker detection, speaker count and the engine used to be split across
  *Transcription Settings*, *Speech Processing* and *Speaker Attributes*; the speaker engine
  is now a tab (locked for admins, `super_admin` to change, hidden from plain users) and the
  attribute bulk jobs moved to Maintenance with a link to *Speaker Embedding System*. Each
  tab saves and resets only its own fields (`DELETE /api/user-settings/transcription?group=`),
  keeps unsaved edits when you switch tabs, and marks a tab with `●` while it is dirty. The old
  section ids `asr-provider`, `custom-vocabulary`, `engine-settings` and `speaker-attributes`
  still deep-link and still work in settings search; they open the right tab. **Auto-Labeling
  (Tags & Collections)** moved to the AI & Chat group. Tab arrow keys now mirror in right-to-left
  languages. The acoustic backchannel re-check controls state that they apply to local GPU
  transcription, not cloud ASR.

- **A refused speaker-detection save is explained by its reason (#1227).** The settings form
  used to read every 409 on a pyannote.ai selection as "save your key first". It now reads the
  server's `detail.code` and shows that code's own sentence (no timestamps, missing provider,
  provider returns no speakers, lite limits), and a refusal with no known code gets the generic
  message instead of a wrong specific one.

#### Pipeline composition and lite

- **Lite is cloud-only for transcription and speaker detection (#1228).** A lite
  (`--lite`, no GPU) deployment no longer detects speakers on this server: lite's
  rediarize-on-CPU path is removed. Speakers come from a transcription provider that returns
  them, or from pyannote.ai; voiceprints for cross-file speaker identification are still
  computed on this server's CPU. Every local option is refused with a stable code and a fixed
  message instead of failing later: choosing "this server" for speaker detection
  (`local_diarization_unavailable`), Automatic with a text-only model
  (`automatic_needs_speaker_provider`), switching to, creating or keeping only a local
  transcription config, clearing the active cloud config, a per-file Whisper model, the
  admin's local-model and local-engine settings (`local_asr_unavailable`). The transcription
  settings no longer offer "this server" on lite.
  - Lite users who had "this server" with a cloud model that returns speakers are moved to
    Automatic by migration `v436_lite_local_speaker_detection_to_automatic`, so they keep
    getting speakers (from their transcription provider). Others keep their choice and see
    what to change in Settings; their files are refused with that message until they do.
  - No transcript, speaker or voiceprint changes: files diarized on lite's CPU before this
    keep their speakers. The migration is data-only, idempotent, a no-op on the full image,
    and its downgrade is a no-op.

- **Billing: users with a pyannote.ai key and local transcription are now billed by
  pyannote.ai (#1225).** Choosing pyannote.ai with the built-in model used to run this server's
  detector without saying so. It now does what it says, so every file such a user transcribes
  is sent to pyannote.ai and billed to their key.
  - Users who chose pyannote.ai **without** ever saving a key are moved back to Automatic by
    migration `v434_reset_unusable_pyannote_source`, so their behaviour is unchanged. Without
    that, every one of their files would fail.
  - Users with cloud transcription keep their choice.
  - The migration is data-only and idempotent. Downgrade is a no-op.

- **The docs describe the shipped pipeline, and say so from the code (#1230).** A new
  Installation → Deployment Variants page compares Full (GPU), CPU-only and Lite (cloud-only):
  where transcription, speaker detection and voiceprints run, what each needs, the billing and
  privacy rules when audio goes to a provider (including the second bill when another vendor
  is used only for speakers). Its published-image table, its provider speakers/timing table and
  its transcription x speaker-detection validity matrix are generated by
  `scripts/generate-pipeline-docs.py` from `docker-build-push.sh list-platforms`,
  `ASR_PROVIDER_CATALOG` and `resolve_pipeline_plan`; CI's backend job runs `--check` and
  `test_pipeline_docs_tables.py`. The transcription-pipeline, cloud-asr,
  transcription-enrichment, speaker-clustering, celery-queues and system-overview diagrams at
  `/architecture` show the plan-driven flow (inline or post-stage speaker detection, the vendor
  adapter, one merge, voiceprints always on this server, per-file provenance, lite's missing
  gpu workers), and each render now carries the sha256 of its spec:
  `scripts/check-architecture-diagram-drift.py` (pre-commit, and
  `test_architecture_diagram_drift.py`) fails when a spec changes without a re-render.
  Speaker diarization, transcription, environment variables, deployment configuration,
  installation, user-guide (settings, file Processing section, speaker unassign rules), admin
  panel, runbook and FAQ pages were corrected: no page claims a wav2vec2 alignment step, that
  lite detects speakers locally, or that `ENABLE_DIARIZATION=false` turns speaker detection
  off (it no longer does; choose Off in Settings).

- **One merge of speaker turns into text (#1226).** The cloud path that pairs a cloud
  transcription with a separate speaker detector (pyannote.ai, or another provider) used its
  own merge: each word took the turn covering its midpoint and words never got a speaker. It
  now uses the same overlap-based `assign_speakers` as local diarization and the post stage,
  at the plan's merge granularity (word, or segment for `whisper-1`, `gpt-4o-transcribe-diarize`
  and Azure). Measured on two real 10-minute recordings, the two rules agree on 99.69% and
  99.91% of words, and the new one matches the hand-labelled reference more often. Visible
  difference: a word-timed segment that spans a speaker change is now split at the change,
  and a word in a pause between turns gets the nearest speaker instead of none. A segment
  whose words all belong to one speaker is stored under that speaker, even when the vendor's
  segment interval (padded with silence) overlaps someone else's turn more.

- **AssemblyAI receives the speaker range (#1226).** Without a fixed speaker count, the
  minimum and maximum are sent as `speaker_options`; before, only a fixed count reached
  AssemblyAI. Speechmatics and Gladia still receive no speaker hints.

- **Deleting an ASR configuration returns the pipeline it leaves (#1236, #1226).**
  `DELETE /api/asr-settings/config/{uuid}` and `DELETE /api/asr-settings/all` answer 200
  instead of a bare 204, with `config_uuid` (the config now active), `pipeline_issues` (like
  `set-active`), `deleted` and `diarizer_source_reverted`. Deleting a configuration that
  someone uses for speaker detection resets that choice to the default for every user who had
  it; `diarizer_source_reverted` says whether the caller's was reset.

- **Re-processing refuses a run that cannot run before deleting anything.** A transcription
  re-run or a speaker re-detection whose pipeline is refused (for example a lite deployment
  with "this server" chosen) now answers 409 while the transcript and speakers are intact,
  instead of deleting them and then failing.

- **Manual "re-detect speakers" uses the file owner's current choice** (pyannote.ai, this
  server, or another configured detector) instead of always this server's engine. It runs on
  the plan's queue and never meters.

- **Saving a speaker-detection choice is checked against the pipeline plan (#1224).**
  `PUT /api/user-settings/transcription` resolves the plan for the settings being saved and
  answers 409 with `detail: {"code", "message"}` (a stable code and a fixed sentence) when a NEW
  choice cannot run: pyannote.ai with no key (`pyannote_key_missing`, previously a bare-string
  409), any speaker detection with a model that returns no timestamps such as OpenAI
  `gpt-4o-transcribe` (`asr_no_timing_for_speakers`; there is no forced alignment), another
  provider that is missing or returns no speakers (`diarizer_config_missing`,
  `diarizer_config_no_speakers`), and on lite local speaker detection or Automatic with a
  text-only model (`local_diarization_unavailable`, `automatic_needs_speaker_provider`).
  Re-saving an unchanged stored choice is never refused. Local transcription with pyannote.ai is
  a valid, accepted combination.

- **pyannote.ai speaker detection defaults to `precision-3` (#1153).** A stored `precision-2` is
  mapped to `precision-3` with a warning; the vendor retires `precision-2` on 2026-10-17.

- **A missing pyannote.ai key fails the file before the billable transcription call (#1204)**,
  with reason `diarization_not_configured`, never retried automatically. The key has its own
  routes: `GET/PUT/DELETE /api/user-settings/diarization/pyannote` and `POST .../test`.

#### Translations

- **English source strings rewritten so they translate cleanly (#1220).** The 11 translation
  reviewers of #1193 flagged copy that only works in English. Engine settings prose no longer
  leaks env var names, badge values or internal terms (the `ENGINE_DIARIZER_BACKEND` detail is a
  separate admin line); quarantine copy says plainly what is hidden and uses "quarantine"
  throughout; the orphaned-data panel uses one noun pair ("orphaned media files" / "stored
  items"); the upload model options, the break-glass confirmation (one sentence per access
  level) and the language-default values are whole strings or templates instead of fragments
  glued together in code; `common.orphaned` now names the noun; the support-session toasts say
  what happened. Removed keys: `uploader.highQualitySuffix`, `uploader.fastProcessingSuffix`,
  `supportAccess.breakGlass.confirmSummary`. All 12 locales carry translations of the changed
  keys, re-reviewed by native-level reviewers (the `de` "fur" typo is fixed too); the Spanish
  tu/usted mix is not decided here.

#### Search and AI chat

- **Search result sources are a multi-select: title, transcript, summary, speaker (#760,
  #1197).** On/off chips replace the single source choice, with a shared collapse toggle and no
  duplicate *Search files* box.

- **Summaries are searched as their own plane (#963).** A summary is indexed as a
  `doc_type: "summary"` hybrid leg inside the transcript index (rebuilt from
  `media_file.summary_data`, never a second store of record), replacing the PostgreSQL
  full-text summary leg.

- **Chat cites summaries.** An overview built from a file's summary returns `kind: "summary"`
  citations (#464).

- **Chat context expansion is on by default (#523)**, and the candidate pool scales with the
  size of the scope (capped at 500) with a relevance floor in diversity sampling (#975). Large
  scopes take about a second longer per turn.

#### Security, tenancy and sign-in

- **Tags and collections belong to one tenant (#1050, #1051; Alembic `v420`, `v422`).** In an
  organization, tags and collections are shared by its members; in the personal workspace they
  stay the owner's. Existing organization data is moved, split or merged into the right tenant
  by the migrations; on an install with no organizations only index shapes change.

- **Content dedup, watch sources, share targets, shared media sources, LLM and ASR
  configurations and summary prompts are scoped to the owner's organization.**

#### Reliability, GPU and operations

- `celery_queue_reserved` excludes orphaned transcription stages; new gauges
  `celery_queue_orphaned`, `celery_queue_oldest_unacked_age_seconds`,
  `transcription_runs_without_lease` and `transcription_files_infra_requeued` are for alerting.

- Transcription lease defaults: `TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS` 30 -> 15 and
  `TRANSCRIPTION_HEARTBEAT_TTL_SECONDS` 300 -> 90. New: `BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS`,
  `BROKER_ORPHAN_STALE_SECONDS`, `TRANSCRIPTION_MAX_INFRA_REQUEUES`,
  `TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD`, `CELERY_WORKER_SOFT_SHUTDOWN_TIMEOUT`,
  `CELERY_WORKER_SOFT_SHUTDOWN_ON_IDLE`. `CELERY_VISIBILITY_TIMEOUT` stays at 6 h on purpose.

### Fixed

- **The installer no longer aborts when one image fails to pull.** `setup-opentranscribe.sh` printed
  "will use cached versions" and then exited, because the failed `docker compose pull` tripped `set -e`.
  It now carries on, and a host with a warm image cache installs normally.
- **Upgrades no longer fail on a host that runs an unrelated `opentranscribe-*` container.**
  `opentranscribe.sh`'s teardown check took the compose project from the first container whose name
  started with `opentranscribe-`, so an unrelated site on the same host made a routine `down` report
  "Teardown failed and 1 container(s) remain". It now counts only this project's containers.
- **The purge audit event is searchable again.** Its `details.scope` was an object, which OpenSearch
  rejected where other events had indexed `scope` as text, so the event fell to the fallback file. The
  field is now `details.purge_scope`.
- **A fresh install no longer leaves the `password-blocklist` model directory root-owned**; the installers
  now create it with the other model-cache directories.
- **The lite image builds for arm64 again, and a failed image build now fails the release build.**
  `requirements-lite.txt` pinned a `+cpu` torchcodec the PyTorch CPU index does not publish for
  aarch64, and the build script reported success anyway because it swallowed the `docker buildx`
  failure, so only the scan stage noticed the missing image.

- **Turning voiceprints off now hides a voice-made name everywhere it was printed or indexed
  (#1280).** The search index, the speaker summary text in it, the facts and digest, the
  summarization prompt, exports and captions, the chat "who said" lookup, the gallery and
  collection speaker filter, and the profile appearance counts now follow the file's voiceprint
  switch. A name a voiceprint wrote is replaced by the diarizer label (for example `SPEAKER_00`),
  and the profile link a voiceprint added is neither shown, counted nor indexed; a name a person
  typed or confirmed is never touched. Nothing is deleted by hiding: turning the switch back on
  restores it. The choice is made once per file, not once per segment, and an unreadable policy
  hides. A summary generated earlier is stored as written (regenerate it to drop a name from the
  text); its copy in the search index is masked.
- **A voiceprint switch change rebuilds the search labels, and says what it did (#1280).** The
  rebuild is recorded before it is queued, survives a broker or worker failure, and is finished
  by the periodic search maintenance; each request and each finished scope writes a
  `privacy.labels.resync` audit event with the number of files selected, queued, already pending
  and failed. The same maintenance now compares the indexed speaker labels of voice-named files
  with what the policy implies and re-indexes files that disagree. A speaker rename on a file
  whose voiceprints are off rebuilds the file instead of rewriting labels the index may not hold.
- **A failed privacy scope read no longer aborts the request's transaction, and a consent hook
  can refuse a single file (#1280).**
- **A personal voiceprint search no longer matches an organization recording's voiceprint (#1280).**
  A speaker document written before the tenant backfill has no organization stamp and so read as
  personal. Speaker searches in personal scope now also exclude the documents of the owner's
  organization files by file id (and match nothing if those files cannot be listed).
- **A purge could miss an organization's unstamped voiceprint and reach it from a member's
  personal purge (#1280).** Documents are now selected by the ids of the scope's speakers, profiles
  and clusters (see Changed).
- **A speaker's organization comes from its file (#1280).** Speakers are created without their
  own organization, so three places that read it got the wrong answer: renaming a speaker profile
  inside an organization skipped every speaker in that organization (and a personal rename
  matched speakers of every organization), and two permission checks for platform support access
  treated an in-organization speaker as personal (and the cross-tenant access record named no
  organization). Each now uses the organization of the speaker's file. A new test fails if code
  is added that filters or authorizes on the speaker's own organization column.
- **Speaker identification lists only the file's own profiles (#1280).** The known-speaker names
  sent to the language model now come from the tenant of the file being identified (an
  organization file: that organization's profiles; a personal file: your personal profiles)
  instead of every profile you have in any tenant.
- **A rewritten voiceprint cluster keeps its organization (#1280).** Updating a cluster's
  centroid rewrote the whole search document without its `organization_id`, so the cluster no
  longer matched its organization's tenant filter. The stored value is now carried over. Installs
  that use organizations can re-stamp documents rewritten earlier with the tenant backfill listed
  under Upgrade Notes.
- **Speaker embedding audio loading falls through to the WAV reader when torchaudio cannot
  load.** When ffmpeg failed and `torchaudio.load` raised the torchcodec `RuntimeError` ("Could
  not load libtorchcodec"), the loader re-raised instead of trying the scipy reader. Any
  `RuntimeError`, `OSError`, `ValueError` or `ImportError` from torchaudio now logs a warning
  naming the torchaudio loader and continues to the next one.
- **The prompt sharing toggle is scoped to the caller's tenant.** The owner can toggle their own
  prompt. In an organization, an organization admin (or a write support grant) can change sharing
  on a member's prompt; the platform admin role alone cannot. A personal workspace is its own
  tenant, so in a multi-tenant deployment another person's personal prompt answers 404. A prompt
  in another tenant answers 404. A deployment without organizations keeps administrator access.
- **A superseded task row no longer stays "in progress" forever (#1185).** A late write from an
  older run could leave a row `pending` or `in_progress` after a newer run of the same step had
  completed for the same file, so monitoring alerted for good while recovery did nothing (the
  file was completed and nothing was running). The periodic health check now marks such rows
  `failed` with the reason `superseded by <task id>`, logs each one, and counts them in
  `task_rows_superseded_total{task_type}`. A new gauge, `task_rows_superseded_active`, counts the
  rows the next sweep will resolve using the same query, so an alert always matches something
  recovery can act on. The database now also refuses a second active row for one file and step
  (partial unique index `uq_task_active_per_file_type`, migration `v448`): starting a step again
  supersedes the file's older active row of that step, and a retry never reopens an old row
  beside a newer active one. The migration resolves rows that already violate this first (the
  rule above, then the newest active row of a group wins and its older siblings are failed as
  superseded) and never deletes a row.

- **Turning off bring-your-own ASR providers no longer removes local-model pinning, and an inactive
  ASR configuration no longer runs (#1207).** The super_admin local-model routes
  (`/api/asr-settings/local-model/*`, same paths) now sit behind `asr.model_selection` instead of
  `asr.user_providers`, and the Provider tab stays for a super_admin when only the latter is off.
  `UserASRSettings.is_active` is now honoured: an inactive configuration falls back to the
  deployment default for jobs and as a speaker detector, `POST /api/asr-settings/set-active` refuses
  it (409 `asr_config_inactive`), and it is not auto-activated or promoted.
- **Chat and Watch Sources settings tabs work with a keyboard and a screen reader (#1210).** Each
  tab now controls a real `tabpanel` named by it (the panels were missing, so `aria-controls`
  pointed at nothing), the chat tab ids are namespaced (`chat-general`, `chat-advanced`), and the
  Advanced chat panel keeps its unsaved edits when you switch tabs. Watch Sources accepts an
  `initialTab`, and `watch-sources-email` / `watch-sources-global` open those tabs for a
  super_admin (settings search finds Email Notifications directly).
- **Transcript edits on a legally held file are now audited, and tag-share events no longer carry the
  tag name (#1307).** Editing a held file's transcript stays allowed (a hold blocks destruction, not
  correction), but it left no trace. Each edit of a segment's text or times, and each speaker
  reassignment, made while the file is held now writes a `content.transcript.edit` event with the
  segment id, the fields changed and who holds the file, never the text. Sharing or unsharing a tag
  wrote the tag's name into `resource.share` / `resource.unshare` events, where an audit reader who
  cannot see the tag would learn it; the name is gone and the tag is identified by id, as
  collections already were. Existing events keep the name they were written with.
- **Falling back from the native diarization sidecar to PyAnnote is no longer silent (#1184).**
  Every fallback run logs a WARNING with the reason, a worker that starts without the sidecar
  logs an ERROR, and a new counter `diarization_runs_total{backend,reason}` records every run.
  **Require Diarization Sidecar** (`engine.diarizer_require_sidecar`) now also refuses the
  fallback when the engine is first built, and drops a fallback engine that was already cached,
  not only when a request fails mid-job. The system status reports `unavailable` while strict
  mode is refusing work. Default behaviour is unchanged apart from the logging and metric.
- **Amazon Transcribe no longer falls back to a guessable bucket name (#1235).** Without
  `AWS_TRANSCRIBE_BUCKET` the provider used `opentranscribe-tmp-<region>`; S3 bucket names are
  global, so audio could be uploaded to a bucket owned by someone else. The setting is now
  required (the connection test and every AWS job fail at once with a message naming it), and
  every S3 call carries `ExpectedBucketOwner`. **See Upgrade Notes.**
- **A registered external provider whose `auth_type` the database does not admit now fails with a
  message that names the fix (#866).** `external_sync` wrote the provider's string straight into the
  CHECK-constrained `user.auth_type`, so a provider outside the core set failed its first login with
  a bare CheckViolation. The admitted set now has a single home (`DB_ADMITTED_AUTH_TYPES`) that the
  model CHECKs are rendered from, a test pins the newest migration to it, registering an unlisted
  provider logs a warning, and the first JIT login checks the live constraint. A test also forbids
  any new migration from rewriting unlisted `auth_type` values to `local`. Editions that register a
  provider must widen both CHECKs in their own additive migration, as before.
- **A large "summarize everything" turn now pulls fewer sections per recording (#991).**
  `sections_budget` divided a character budget by a file count and compared the result with a
  section count, so it returned its ceiling of three sections per file until a scope passed 4,000
  recordings. It now divides by the cost of one section per file: 1-5 recordings get three
  sections each, 6-8 get two, and 9 or more get one. Chat turns over small scopes are unchanged.
- **Export failures are no longer silent (#1278).** A transcript export or clipboard copy that the
  server refused (redaction scan unfinished, policy unavailable) used to log to the console and
  leave a button that did nothing; each now shows a translated message. The gallery's bulk export
  and the new document export share one stream consumer.
- **Non-ASCII file names export correctly (#1283).** Transcript downloads send an RFC 6266
  `filename*` name and the browser saves under it, instead of dropping or mangling non-Latin
  characters. An unknown export format is now refused instead of being served as CSV.
#### Speakers and speaker data safety

- **Unassigning a speaker is a correction nothing silently undoes (#1233).** Unassigning a
  speaker from a cluster now means that section is no longer that person: it also leaves the
  cluster's promoted profile (a name that came from the profile is cleared, a name the user
  typed is kept), and the blacklist is recorded both against every remaining member and
  against the profile, while the cluster and profile stay for everyone else with their centroid
  and embedding rebuilt. Splitting speakers out of a cluster does the same. Every path that can
  assign a speaker honours that blacklist: upload-time clustering, Re-cluster All (which also
  takes back a profile link the user had already unassigned under the old rule), voice matching
  after a label, profile propagation, re-matching, cluster merge (a blocked member stays put and
  is reported) and Inbox batch Assign/Accept (refused with a per-speaker error); a speaker merge
  carries the source's corrections to the target. Naming one speaker explicitly lifts its own
  correction. Every assignment path now leaves membership, `member_count`, the centroid and the
  profile embedding consistent: joining a profile's cluster updates the profile embedding,
  Re-cluster All's profile matching links the profile it joins, a cluster a speaker is dropped
  from is rebuilt, a segment reassignment rebuilds the clusters its drifted voiceprint belongs
  to, and the profile embedding built after labelling a speaker now includes that speaker. A
  transcript reindex that cannot be queued after a speaker change is reported instead of only
  logged, and a failed queue attempt no longer blocks the next one for the debounce window.

- **Speaker corrections: the edge cases (#1233, review pass).** Undoing a wrong unassignment
  from the Inbox works: its per-speaker **Accept** and **Assign to profile…** now lift the
  correction for that one speaker (`batch-verify` gained `override_unassignment`, accepted
  only for a single speaker), where before the server refused them and the Inbox still showed
  success. Every bulk refusal is reported (`blocked_speaker_uuids`; a merge that leaves
  corrected speakers behind says how many), and a bulk **name** now honours corrections too.
  A correction survives re-running the file (speaker detection, transcription or a retry),
  which used to delete it with the speakers and let the voiceprint stage match the same audio
  straight back: it is kept by its time spans (new table `speaker_correction_carryover`,
  Alembic `v438`) and given to the new speaker holding mostly that audio. Automatic matching
  never renames a speaker that already has a name or another profile; giving a cluster member
  another name or profile takes it out of that cluster; rejecting a suggested identity is a
  correction; a segment moved to another speaker leaves the old speaker's voiceprint (and both
  rewritten voiceprints keep their organization, which they used to lose); suggestions no
  longer offer an identity the user ruled out. A latent foreign-key failure in clearing a
  transcript that still has its segments (today always preceded by the retry reset, which
  removes them first) is fixed.

- **Removing a speaker removes every copy of its voice (#1214).** Deleting a speaker, the
  orphan cleanup after reassigning its last segment, a speaker merge, cluster unassign, split,
  merge and delete, profile delete, profile reassignment, batch profile assignment, a retry
  reset and a reprocess all left the cluster centroids and profile embeddings that averaged
  the voice in place (a retry never removed the voiceprints at all, and an emptied cluster's
  centroid outlived its row). One shared cleanup now runs after each: the voiceprint is
  erased and verified, every affected centroid and profile embedding is rebuilt from the
  remaining members (or erased when it cannot be), an emptied cluster is deleted with its
  centroid, promoted or not, and the file is re-indexed so no index plane names the removed
  speaker. A file purge now also rebuilds the profiles its speakers belonged to. Deleting a
  profile clears the profile's name from the speakers and cluster it was applied to. A
  failure answers 503 with a fixed message instead of being logged and dropped.

- **Speaker cards pick up *Show predictions on speaker cards* immediately** after saving it in
  Voice Attributes, instead of after the preference cache expired.

- **AI "names" that are not names are refused (#1149).** An LLM answer such as "Unknown (not
  Robert)" is no longer stored as a suggestion, one already stored is ignored when a label is
  computed, and a long confirmed name wraps inside its pill instead of being cut off.

- **Cluster centroids are rebuilt when a file is deleted (#1211).** A deleted file's speakers
  stayed averaged into the surviving clusters' centroids.

- **The gender-detection and show-on-cards switches do what they say (#1200).** Neither was read
  by anything, and gender from the speaker engine was stored with detection turned off.

- **A speaker whose attributes held metadata hints no longer fails the file's speaker list with
  a 500 (#1026).**

#### UI and UX

- **The upload wizard sends what you chose (#1121).** Its model choice and "no summary" choice
  never reached the server, and bulk and extracted-audio uploads dropped the speaker range.

- **Upload tray:** drag direction, stacking order, remembered collapse state and status colours
  that failed contrast.

- **Contrast and labelling (WCAG AA):** status text has its own colour tokens, separate from
  fills; dark error badges and the speakers review badge pass AA; the model-discovery buttons
  moved out of form labels.

- **In-transcript search highlighting is back**, and a missing file shows a not-found page and
  tab title (#1082).

- **The notifications panel is mounted once (#1222).** `Navbar.svelte` mounted a second copy while
  it was open, so the panel's markup, click-outside listener and scroll lock doubled. The layout
  mount stays.

#### Settings

- **Speaker Embedding System no longer 403s for admins (#1208).** Every migration route needs
  `super_admin` while the section is open to admins, so admins got "Admin access required"
  after a burst of failing requests. The migration panel now renders locked for an admin
  ("Only a super admin can run or monitor the speaker embedding migration") and makes no
  migration calls; the consistency panel beside it is unchanged.

#### Pipeline, transcription and media

- **A speaker-gender result with no label or no confidence no longer fails the whole
  transcription.** The code defaulted a missing confidence, but a present null reached
  `float(None)` and every such file ended in an error. That speaker is now left to the later
  attribute step.
- **The Recovery tab's stuck-task and inconsistent-file counts and lists were always empty.** The
  panel read the wrong shape from the health endpoint (#1245).
- **Pressing Enter on a focused button in Settings could confirm a hidden unsaved-changes dialog
  and close Settings.** Closed confirmation dialogs now ignore the keyboard.
- **A cloud transcription provider that cannot be started no longer falls back to local
  Whisper (#1236).** A saved key that no longer decrypts, a refused endpoint or a removed
  config used to send the file to this server's Whisper against the user's choice (or, on
  lite, fail with an internal error). The file now fails with a clear message telling the user
  to check the provider's settings.

- **Segment-timed models beside a cloud speaker detector get the right speaker per segment
  (#1236).** With `whisper-1` or Azure transcribing and pyannote.ai detecting speakers, a
  segment took the speaker at its midpoint: a short interjection in the middle of a long
  segment won it, and a pause there left it with no speaker. It now takes the speaker who
  talks most in it.

- **On lite, the GPU-worker restart no longer signals every worker.** With no GPU worker to
  find, `POST /asr-settings/local-model/restart` fell through to a shutdown broadcast to all
  workers; on lite it is now refused.

- **Re-detecting speakers re-splits segments at speaker changes (#1225).** `rediarize_task`
  saved the new speakers without `finalize_segments`, so a segment spanning two speakers kept
  one label. It now goes through the same boundary smoothing, re-segmentation and merge as
  every other transcription path.

- **A retry replays the file's own request (#1203).** Single and bulk retry, the SPA's retry
  button and the recovery sweep re-ran a file with defaults: a file submitted with a Fast
  (tiny/base) model came back on the GPU model, its speaker range was dropped, and a file using
  `local` or `pyannote` diarization was switched to the provider's own. The per-file model,
  range and "skip diarization" are now stored on the file (migration `v433`, new
  `media_file.requested_*` columns) and replayed.

- **The saved speaker range is honoured everywhere (#1198).** Watch sources no longer pass 1/20
  on every import (new sources have no range of their own, and existing sources holding exactly
  1/20 are set to "use my saved range" by migration `v433`); cloud ASR with `local` diarization
  hands its range to the GPU re-diarize instead of falling back to the env default; the
  reprocess dialog starts from the saved range; and "use system defaults" now really sends the
  system range. One helper, `resolve_speaker_range`, decides: per file, then saved, then env.

- **Upload: URL import, in-wizard recordings and the extracted-audio fallback keep the speaker
  range and model (#1201).** `POST /files/process-url` accepts `min_speakers`, `max_speakers`,
  `num_speakers` and `whisper_model` (playlists included). The Speakers step is no longer offered
  when speaker detection is off or the Fast model is chosen, and now follows the Model step.

- **The API no longer accepts per-file options it drops (#1202).** `disable_diarization` now
  reaches the pipeline from `/files/{uuid}/reprocess`, the bulk reprocess action, `/files/prepare`
  and `/files/complete`; bulk reprocess also forwards its speaker range. **Behaviour change for API
  clients:** a `whisper_model` that is neither the deployment's model nor tiny/base is now a
  `422` (it used to be accepted and silently replaced), and `disable_diarization` is a `422`
  when the request cannot honour it (re-diarize-only or downstream-only stages, or a bulk action
  other than `reprocess`).

- **In-process diarization crashed on CPU-only hosts** (#1007). The pinned pyannote fork's
  cache-release hook called `torch.mps.empty_cache()` whenever CUDA was absent, so every
  diarization on a CPU worker without a GPU failed with `Cannot execute emptyCache() without
  MPS backend`. The fork now releases the MPS cache only when an MPS backend exists, and the
  pin (`requirements.txt` and `Dockerfile.blackwell`) moves to that commit. Rebuild images or
  reinstall `backend/venv` to pick it up.

- **WAV files play again (#1044).** MIME aliases such as `audio/vnd.wave` are stored as
  `audio/wav`, and raw ADTS `.aac` uploads are no longer rejected.

- **A silent but valid file is reported as having no speech, not as corrupted (#1189).**

- **Each GPU task decodes with its own language, translation and accuracy settings, and custom
  vocabulary reaches local Whisper (#1117).** They used to come from whichever config the
  worker preloaded.

- **The garbage-segment cleanup setting is honoured (#1199):** user setting, then the system
  default, then the built-in value; the accepted word-length range is 20 to 200.

#### Captions

- **Caption and export leaks and defects found while rebuilding captions (#1244).** The `blur`
  redaction style put the original word in clear into SRT, WebVTT, TXT, JSON and CSV exports
  (every plain-text surface now masks `blur` as `label`); `/segments` paging ignored the
  organization's redaction floor; SRT timestamps were truncated instead of rounded; and the
  WebVTT `STYLE` block made ffmpeg 6.1 (used by Plex and Jellyfin) drop every cue, so it is gone.

#### Translations

- **Licence, NOTICE and repair-ETA copy are whole sentences (#1222).** The About dialog glued the
  licence and NOTICE links onto a sentence with `*Suffix` keys, and the embedding-repair ETA was
  a "— ETA" tail after the percentage; neither could be translated for a language with a different
  word order. Each is one string with a `{{license}}` / `{{notice}}` placeholder (rendered by
  `$lib/i18n/slots`) or its own element, in all 12 locales (provisional translations pending a
  native review).

- **Dropped accents restored in the Spanish, French, Portuguese and German copy (#1222).** The
  reprocess, Bedrock, speaker-attribute and uploader strings had lost their diacritics
  ("transcripcion", "Parametres", "nao", "Uberprufen"). `lib/i18n/accents.test.ts` now fails on
  the words that are never valid unaccented. Italian and Dutch were scanned and are clean.

- **Native-speaker review of the v0.6.0 strings in all 11 translated locales**, followed by a
  second review of the rewritten #1220 source strings (ar, de, es, fr, it, ja, ko, nl, pt, ru,
  zh).

- **Navigation no longer flashes raw translation keys.** The app shell waits for the locale to
  load before it renders, and translated text re-renders once it has.

#### Data integrity

- **A delete leaves nothing behind in any store.** A pending or requeued file is destroyed
  through the same purge as a completed one; chat citations that quote a destroyed file are
  removed; a user who owns speaker clusters or settings can be deleted again (it was a 500); an
  account deletion erases its cluster centroids and caches; GDPR erasure deletes speaker-profile
  avatars. A live test now proves a delete leaves no row, object, index document or cache key.

- **The voiceprint orphan sweep has the same guards as the index sweep:** refused on an empty
  database, candidates re-checked before deletion, and a ratio guard.

- **A media file's duration is its real length again (#969).** Completed files had their
  container duration overwritten by the end of the last word, cutting trailing silence, music
  or applause; ExifTool's group-prefixed tags also meant an audio file's container duration was
  never captured. Durations now come from the container (ffprobe), with the speech extent only
  as a last resort, and `media_file.duration_source` records which one (Alembic `v431`).

- **Search indexing retries until a file is searchable (#1182).** A completed transcript whose
  indexing failed is retried with backoff for up to 6 hours (`SEARCH_INDEX_RETRY_HORIZON_S`), and
  a `search_index_sweep` beat task re-dispatches any completed file still missing from search
  every 10 minutes. New metrics `search_indexing_failures_total`,
  `search_indexing_retries_total` and `search_indexing_files_awaiting_reindex`.

#### Reliability, GPU and operations

- **A file is never stranded or failed because its worker died.** A worker killed while it held
  a transcription stage (out of memory, SIGKILL at the end of a stop grace period, node loss, a
  container restart) left that stage in the broker's unacked set for the 6 h visibility
  timeout, kept counting it in `celery_queue_reserved` (holding autoscaled GPU capacity up with
  nothing to run), and recovery then marked the file ERROR instead of retrying it — in a load
  test with workers restarted under load, 84 of 418 files ended that way. An orphan reaper now
  puts the exact interrupted stage back at the head of its queue within about three minutes (a delivery is treated as orphaned after 120 seconds, swept every 60), and
  re-dispatches the file when the message itself is gone. Every pipeline stage holds a lease
  while it runs; a second delivery of a running or finished stage stands down.

- **A file's waveform and redaction scan are re-run when their worker dies mid-run.** The
  worker-loss replay allowlist named the bulk waveform backfill task
  (`media.generate_waveform_data`) but not the per-file one the pipeline dispatches
  (`media.generate_waveform`), and did not include `redaction.detect`. Both are acked on
  receipt, so a worker killed mid-run lost them for good: the file kept no waveform, or its
  redaction status stayed in progress and the summary and topic tasks waiting on it deferred
  until they gave up. Both are now replayed. A test now fails if the per-file pipeline
  dispatches a task that is neither replayable nor excluded for a stated reason.

- **A cancelled file is no longer run again after its worker dies.** When the worker holding a
  stage of a file in `CANCELLING` died, the orphan reaper read the run as current, spent one of
  the file's infrastructure requeues and put the stage back at the head of its queue; if the
  stage's message was gone too, the lost-run recovery dispatched a brand-new run with no
  cancellation flag, so the cancelled file was transcribed after all. Both now leave the run to
  `reconcile_cancellation`, and the stage's delivery is dropped.

- **Non-transcription tasks held by a dead worker no longer wait out the 6 h visibility
  timeout.** The orphan reaper only considered transcription stages, so a utility, CPU or
  enrichment task (or a countdown task a worker was holding until its time) stayed in the
  unacked set, counted as reserved work, until it was redelivered six hours later. It is now
  put back at the head of its queue once no live worker has reported holding it for
  `BROKER_ORPHAN_UNTRACKED_STALE_SECONDS` (600) after delivery or its ETA, at most
  `BROKER_ORPHAN_MAX_REQUEUES` (5) times per message. A task the worker-loss replay sweep
  already tracks is left to that sweep.

- **Two failure classes with one retry policy.** Unusable input (corrupt or undecodable media,
  no audio, no speech, empty or too short, unsupported format, DRM) fails at once and is never
  retried. Infrastructure failures (out of memory, lost connection, timeout, worker lost) and
  unclassified ones are requeued within minutes with backoff and jitter, ahead of files
  submitted after them, until the admin retry limit — and only then fail, with a reason that
  says they were interrupted and retried. Worker losses use their own per-file cap
  (`TRANSCRIPTION_MAX_INFRA_REQUEUES`) and never spend the retry limit.

- **A stage that stands down for a graceful shutdown keeps its place in line.** It used to be
  requeued at the back of its queue, behind everything submitted while it ran.

- **A task whose worker was killed stayed `in_progress` forever (#1067).** After an OOM kill,
  14 speaker-attribute and 2 speaker-clustering tasks were left with nothing running.
  Speaker attributes were acknowledged on receipt, so the message was gone. Clustering
  acknowledges late, but a container-level kill leaves its message in the broker until the
  6 h visibility timeout. Tasks that are safe to run twice now heartbeat while they run, and
  a new `system.reclaim_lost_tasks` sweep re-sends any whose heartbeat has lapsed, under the
  same task id, within about `TASK_HEARTBEAT_TTL_SECONDS` (120 s) plus the 2-minute sweep
  interval. After `TASK_REPLAY_MAX_ATTEMPTS` (2) re-sends the task is marked failed. The
  health check no longer fails a task the sweep is handling. Transcription is never re-sent
  this way. The speaker-attribute dedupe guard now records its owner and is taken over from
  a dead one, instead of making the retry skip itself for 2 h.

- **Speaker gender detection could OOM-kill the CPU worker on long meetings (#1066).** Each
  detection gave wav2vec2 a speaker's longest merged speaking turns whole, and in a meeting
  those run to minutes. One process peaked at 1.7 GB on a 60 s clip and 5.5 GB on 300 s, and
  one 40-minute AMI meeting took 4.1 GB. Clips are now capped at
  `SPEAKER_ATTRIBUTE_MAX_CLIP_SECONDS` (default 20 s, from the middle of the turn), both when
  fetched and when inferred. At most `SPEAKER_ATTRIBUTE_MAX_CONCURRENCY` (default 2)
  detections run at once per worker host; the rest re-queue themselves. A CPU worker unloads
  the model after each detection. The same meeting now peaks at 1.6 GB and finishes in 97 s
  instead of 258 s, with the same predicted genders.

- **A failed transcription no longer stores the raw exception, and retry policy no longer
  reads error prose (#959).** The preprocessing, transcription, diarization and rediarization
  failure handlers now classify the exception once and store only the fixed user-facing
  sentence in `last_error_message` / the task's `error_message`; the raw text is logged at
  ERROR. Automatic retries read the stored `error_category` instead of re-matching stored
  text, so rewording a message can no longer change retry behaviour. GPU out-of-memory
  failures get their own `gpu_oom` category, which drives the GPU-OOM retry backoff; files
  that failed with a GPU OOM before upgrading are not picked up by that backoff
  automatically. Two responses that still echoed the stored text were fixed: task rows in
  `GET /api/my-files/{uuid}/status` and the 409 for re-adding a URL that previously failed.
  A new pre-commit gate, `scripts/audit-error-disclosure.py`, fails on any new read edge that
  skips sanitization.

- **Task recovery no longer fails or duplicates transcriptions that are waiting for a GPU
  worker** (#1020). Recovery decided a transcription was dead from the checking process's start
  time and its age since dispatch, so restarting a worker or the API, or simply waiting an hour,
  failed a queued file or dispatched a second pipeline beside the first. Each run now carries a
  queued marker and a worker heartbeat in Redis, and only a run with neither is recovered; the
  duration budget is measured from when a worker started the run. Recovery cancels the run it
  replaces, and every pipeline stage stands down when its run has been failed or replaced, so
  exactly one transcription runs. Step 5.7 no longer resets transcription rows, and its reset
  counter survives the next failure, so the stuck/reset cycle ends after two attempts. The
  thresholds are now environment variables (`TRANSCRIPTION_QUEUE_MAX_WAIT_SECONDS`,
  `TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS`, `TRANSCRIPTION_HEARTBEAT_TTL_SECONDS`,
  `TASK_MAX_DURATION_TRANSCRIPTION_SECONDS`, `TASK_MAX_DURATION_DEFAULT_SECONDS`,
  `TASK_RECOVERY_STALENESS_SECONDS`, `TASK_RECOVERY_ORPHANED_HOURS`).

- **Workers recover from a silently dropped Redis connection (#1144)** through TCP keepalive, a
  finite socket timeout (`CELERY_REDIS_SOCKET_TIMEOUT`, `CELERY_REDIS_CONNECT_TIMEOUT`) and
  unlimited reconnects. They used to stop consuming forever.

- **A run that fails after its cancel was requested is recorded as cancelled (#1163)**, with no
  error notification.

- **The PyAnnote fallback is never kept in VRAM beside diar-native.** It is not preloaded while
  the sidecar is starting and is released once the sidecar serves again.

- **Redaction falls back to CPU after a sticky CUDA fault** instead of failing every scan, and
  the toxicity and profanity detectors are warmed at startup, so the first transcript edit after
  a restart no longer waits about 12 seconds (#1190).

- **An out-of-memory error is recognised only as a whole word**, so messages containing "boom"
  or "zoom" no longer trigger the OOM retry policy.

- **S3 storage backend no longer logs a misleading "ROOT MinIO credential" ERROR from every
  process on its first presign** (#1005). On `STORAGE_BACKEND=s3` there is no MinIO admin API, so
  quarantine cannot revoke already-issued presigned media URLs by itself. The backend now checks
  once at startup whether the media bucket carries the quarantine Deny bucket policy and logs a
  single backend-aware WARNING if not, naming `MEDIA_URL_EXPIRE_SECONDS` as the exposure window.
  The production-deployment docs describe the bucket policy and the TTL trade-off.

- **The default model download failed on CPU-only hosts** such as a `docker build` stage that
  bakes models into an image (#1003). `scripts/download-models.py` now makes
  `torch.mps.empty_cache()` a no-op when no MPS backend exists (the pinned pyannote fork calls
  it whenever CUDA is absent and it raised `Cannot execute emptyCache() without MPS backend`),
  and the WhisperX step falls back to `cpu`/`int8` when `USE_GPU=true` but no GPU is present.
  `Dockerfile.prod` and `Dockerfile.lite` now create `DIAR_MODELS_DIR`'s default `/models`
  owned by `appuser`, which previously could not create it (EACCES).

#### Search and AI chat

- **Every matching file is reachable across search result pages (#1078, #1079)**, fuzzy
  matching no longer runs on the shingled field (over-long highlights, #1084), a speaker rename
  rebuilds the summary plane too (#1188), and an unparseable date bound is a 400 on both search
  legs.

- **`REDIS_USE_TLS` is honoured by the cache, pub/sub and download-limiter clients (#1058).**

- **`GET /api/files/{uuid}/suggestions` answers 204 when a file has no AI suggestions yet
  (#1194)** instead of 404.

- **Chat showed a raw i18n key and the raw provider exception when the LLM provider failed
  (#1049).** Observed with AWS Bedrock during a transient `ServiceUnavailableException`: the
  banner read `chat.errors.provider_error` and the message read "Bedrock error: An error
  occurred (ServiceUnavailableException) when calling the ConverseStream operation (reached max
  retries: 4)...". A capacity failure (Bedrock throttling/503, HTTP 429/502/503/504, Anthropic
  `overloaded_error`) is now the new `provider_unavailable` error code ("The AI provider is
  temporarily unavailable. Please try again in a moment."), anything else stays
  `provider_error` with a generic sentence, and both are translated in all 12 locales. Provider
  text is logged server-side only — it is no longer sent in the SSE frame or stored on the
  message row. The code is persisted in `msg_metadata.error_code` so a reloaded thread renders
  the same message. Every `ChatErrorCode` now has a `chat.errors.*` string (`timeout`,
  `quota_exceeded`, `rate_limited` and others were missing; the unused camelCase
  `quotaExceeded`/`rateLimited` keys were renamed to the codes the client emits).

- **Bedrock calls now retry through short capacity blips (#1049).** Every Bedrock client,
  streaming included, uses botocore's `adaptive` retry mode with 8 attempts instead of the
  default (`legacy`, 5). Configurable with `BEDROCK_RETRY_MODE` and `BEDROCK_MAX_ATTEMPTS`.

- **An env-configured Bedrock provider was reported unavailable, disabling chat and summary
  actions (#1046).** `GET /api/llm/status` answered `available: false` because its probe GETs
  `{base_url}/v1/models`, and Bedrock is an SDK provider with no `base_url`. Every surface gated
  on that status (the chat composer, "Generate summary" and retry, the LLM reprocess options, and
  `POST /api/files/{uuid}/summarize`, which returned 503) was disabled, while background summaries
  through the same provider succeeded. The probe now reports an SDK provider as healthy once it
  is configured, the same verdict `is_configured_for_user` gives. `/api/llm/status` also returns
  `context_window`, so chat's token panel no longer reads `/api/llm-settings/status`, which is
  not mounted when `llm.user_settings` is disabled. With that capability off, the chat model
  picker and its configurations lookup are hidden, and the no-LLM empty state tells the user to
  contact an administrator instead of linking to a settings section that is not shown.

- **The post-transcription sweep no longer re-dispatches topic extraction every 10 minutes
  when `LLM_PROVIDER` is set without credentials** (#1017). Three fixes: a topic-extraction
  run that finds no usable provider now records no task row (it used to leave one
  `in_progress`, with `active_task_id` pointing at it, on every dispatch); `missing_topics`
  honours the same recently-attempted cooldown as the other post-transcription checks; and
  the sweep's "LLM configured" check is now `LLMService.is_configured_for_user`, which
  requires what the tasks require (provider set **and** its credentials or endpoint present)
  instead of a bare `LLM_PROVIDER` check. Summarization and speaker identification already
  closed their rows on the no-LLM path and are unchanged.

- **Speaker identification no longer logs an ERROR and traceback on every file when no LLM is
  configured** (#1004). Having no provider is a deployment choice: `ai.identify_speakers` now
  skips at INFO with `{"status": "skipped", "reason": "LLM not configured"}`, the same way
  `ai.extract_topics` does, and still closes out its task record. ERROR is reserved for a
  configured provider that actually fails.

#### Security, tenancy and sign-in

- **An existing `transcripts` index never received the tenant field's mapping (#1115).** The
  `organization_id` mapping added for the legacy whole-document index in #1027 was applied only
  when the index was created, so on an upgraded deployment the field appeared through dynamic
  mapping on the first stamped write. Backend startup now adds `organization_id: integer` to an
  existing index that lacks it (an additive mapping change, no reindex) and logs an index whose
  field was already mapped dynamically. After deploying, run
  `python -m app.tasks.tenant_backfill_task` to stamp documents written before the field existed.

- **Legacy speaker profiles, speaker collections and vocabulary terms had no tenant, and
  their names were unique across tenants (#1110).** Migration
  `v430_per_tenant_speaker_and_vocab_names` stamps each unstamped row with its tenant where
  that is unambiguous (a profile from the files its speakers are in, a collection from its
  member profiles, otherwise the owner's single organization) and leaves the rest personal.
  Profile, speaker-collection and vocabulary-term names are now unique per user **per
  tenant** (personal counts as one tenant), so one name can be used in two organizations
  and a duplicate no longer reveals that the name exists elsewhere. After upgrading, run
  `python -m app.scripts.backfill_tenant_stamps` in a backend container: it lists the rows
  whose evidence spans tenants (left for an administrator to decide) and, with
  `--sync-voiceprints`, copies the new stamps onto the profiles' voiceprint documents so
  organization voice matching finds them. Community installs have no organizations:
  nothing is stamped and the uniqueness rule is unchanged.

- **`GET /api/auth/saml/metadata` returned 500 with SAML disabled (#998).** It now returns
  404 when SAML is off, and a configuration python3-saml rejects (on any SAML route) is a
  503 with one log line instead of an unhandled 500 and traceback.

- **`POST /api/files` had no size limit while the body streamed (#999).** FastAPI spooled
  the whole multipart body to `/tmp` before the handler's size check ran, so one oversized
  or endless chunked request could fill the temp volume. A `Content-Length` over
  `MAX_UPLOAD_BYTES` (plus a small framing allowance) is now refused with 413 before any
  byte is read, and chunked bodies are counted and cut off with 413 as soon as they pass
  it. The speaker-profile avatar upload is capped the same way. The no-op
  `app.router.default_max_upload_size` assignment is removed. Presigned single-PUT and
  multipart uploads are unaffected, so multi-GB uploads work as before.

#### Docs and tests

- **Test leftovers from the #1195 pass (#1222).** The PKI e2e leg stops its prod stack from one
  EXIT trap, so Ctrl-C or a failed start no longer leaves it on the stock ports. Standalone
  `benchmark_parallel.py --upload` sends `bench-parallel-<hex8>` names (registered with the sweep)
  and deletes its uploads. The Dockerfile `TARGETARCH` build test labels and removes its image. The
  LDAP/Keycloak e2e fixtures stop an overlay only when they started it. Redis db 15 is confirmed
  to be used by nothing else.

- **Tests no longer leak stores on failure (#1195).** Twenty-odd fixtures created an OpenSearch
  index, bucket, container or temp file and then did fallible work before the `try` that
  removes it; every pytest process left an `opentranscribe_test_*` tree in `/tmp`; the speaker
  rename e2e test left an `E2E Propagated <hex>` profile; release rehearsals' `--cleanup` never
  removed the TEST_ROOT tree; `run-dev-tests.sh` could leave a GPU-holding vLLM and its
  overlays up after an early exit; and `probe_chat_rag.py` left its conversations, chat flags
  and active LLM changed. An AST guard now fails any new creation without a teardown path.

- **Docs point at real Settings entries (#1209).** Every "Settings -> X" path in the docs site now
  names a sidebar entry that exists, and a unit test keeps it that way.

- **The mypy pre-commit hook now sees the same types as `backend/venv` (#1271).** The hook runs in
  an isolated environment holding only its `additional_dependencies`, and a package that ships
  `py.typed` but was missing there (pydantic, FastAPI, Starlette, httpx, requests, numpy, pytest,
  redis, minio, opensearch-py and about twenty more) was `Any` to it. Over the same 2,269 files the
  hook reported 0 findings and `backend/venv/bin/mypy` reported 55 in 23 files, so the hook was
  green on code the venv rejected. The 55 are fixed with real types (no `type: ignore`, `cast` or
  `Any`): wire-shaped test input goes through `model_validate`, fakes became real `httpx`,
  `requests`, `urllib3` and OpenSearch objects, and SSE tests decode `iter_lines()` as UTF-8
  instead of `decode_unicode=True`. The hook is then aligned: mypy `v2.3.1` (it was `v2.1.0`),
  every dependency an exact pin equal to `backend/requirements*.txt`, and `types-redis` dropped
  because its 4.6 stubs shadowed redis 8's own inline types. `redis` 8's real types then flagged
  an unchecked `zincrby` result, a non-generic `Redis[Any]` annotation and a bytes-only decode in
  the engine metrics reader (which now accepts `str` hashes too instead of silently dropping the
  host). `backend/tests/unit/test_precommit_mypy_env_parity.py` derives the contract (every typed
  import under `backend/` must be a hook dependency or on a short reasoned `EXEMPT` list), and
  `scripts/mypy-hook-negative-control.sh`, run by CI, feeds the real hook deliberately mistyped
  code and fails unless every line is rejected (0 of 3 caught before, 3 of 3 after).

### Security

- **The bundled object store moves off a build with published, unpatched HIGH advisories.** The
  last community MinIO release line has HIGH-severity advisories whose fixes exist only in the
  commercial line and in forks. Silo's release notes describe fixes for them. See MinIO's
  advisory pages at https://github.com/minio/minio/security/advisories.

- **Alpine images take current security fixes.** The frontend and docs `apk upgrade` layer was
  cached from the first build and shipped `brotli-libs` 1.2.0-r0 (CVE-2026-111497); it now has a
  daily `APK_SECURITY_REFRESH` cache key, like the Debian images.
- **nltk 3.10.4 (GHSA-j456-xh4h-cpf2).** Pinned in every requirements file. The advisory concerns
  `WekaClassifier`, which this app never imports; the bump clears the release scan gate. 3.10.4
  also reads a group- or world-writable (or foreign-owned) `nltk_data` tree as an absent corpus,
  which a bind-mounted model cache created under umask 002 is, so the API and every worker now
  run `ensure_nltk_data_private` at start (and `download-models.py` before it downloads) to remove
  the group/world write bits from files the process owns. A tree owned by another account is
  reported once with the `fix-model-permissions.sh` remedy.
- **Image OS packages are patched by the existing `APT_SECURITY_REFRESH` build argument.** A bare
  `docker build` reuses a months-old `apt-get upgrade` layer (the 2026-10-27 trial build still
  carried curl, libexpat, libbrotli1, libpcre2, librsvg2 and openssl findings); building with
  `--build-arg APT_SECURITY_REFRESH=$(date -u +%F)`, which `docker-build-push.sh` and the release
  `build` stage already do, clears them.
- **A failed audit of a transcript edit on a legally held file is logged as an error.** The edit
  has already committed when the audit runs, so it cannot be refused; the log line now carries the
  file's uuid at ERROR level instead of a warning, and the function's documentation says it is
  best-effort.
- **`check-requirements-resolve.py --only <variant>` no longer skips the drift check.** Selecting
  `requirements-lite.txt`, `-ci.txt` or `-dev.txt` also resolves `requirements.txt`, the reference
  the comparison needs.
- **A personal tag is shared only inside the personal workspace.** In a multi-tenant deployment a
  personal tag can be shared with organization-less users and with groups made only of them;
  sharing it with a member of an organization is refused (422). A single-tenant deployment keeps
  sharing with every account.
- **Deleting all ASR configurations treats shared ones like a single delete.** Members who run on
  a shared configuration are assessed first (the call is refused, and nothing is deleted, if one
  would be left with a pipeline that cannot run) and their active pointer is cleared with it.
- **`super_admin` is an administrator for the summary switch.** With the system-wide AI summary
  switch off, a `super_admin` can generate a summary and sees `can_generate` as the `admin` role
  already did.
- **The degraded-embeddings re-embed is deployment-wide and says so.** `POST
  /api/search/reembed-degraded` needs a `super_admin` in a multi-tenant deployment (any admin in a
  single-tenant one), and `GET /api/search/degraded-embeddings` reports file counts for the
  caller's own tenant unless the caller holds that right. Pinning or restarting the local Whisper
  model was already `super_admin` only; a test now pins it.
- **Deployment-wide maintenance operations need a super admin in a multi-tenant deployment.**
  Reindexing and stopping a reindex, repairing the search indices, switching the embedding or
  neural model and registering, deploying or undeploying one (`/api/search/reindex`,
  `/reindex/stop`, `/repair-indices`, `/models`, `/models/neural/*`), the orphan sweeps for the
  search indices and for storage, the speaker and profile embedding repairs, the imohash
  recompute, the derived-cache clear and the manual retention run (`/api/admin/...`) all act on
  every tenant's data, so they now follow the same rule as the degraded-file re-embed: any
  administrator in a single-tenant deployment, only a `super_admin` otherwise (403 for a plain
  administrator, before anything runs). Single-tenant deployments and `super_admin` accounts see
  no change. Read-only status and counts endpoints are unchanged.
- **Editing a shared (system) tag leaves the watch sources that mean a tenant's own tag alone.**
  A stored watch-source tag name resolves to the source's own tenant's tag first and to the shared
  tag only when the tenant has none. Renaming, merging or deleting a shared tag therefore rewrites
  the stored names of the sources whose tenant holds no same-named tag of its own, and nobody else's.
- **Tag edits, the shared tag vocabulary and watch-source assignment follow tenant boundaries.**
  Renaming, merging or deleting a tag rewrites the stored watch-source tag names of that tag's own
  tenant only. In a multi-tenant deployment the shared (system) vocabulary, tag promotion and
  `DELETE /tags/cleanup?scope=all_users` need a `super_admin` (a single-tenant deployment keeps
  its instance-wide behaviour), and promotion folds only the promoted tag's own tenant. Assigning
  a new watch source to another account is refused there unless the request's bypass allows a
  write in that tenant. Unsharing or deleting a shared ASR configuration now assesses the members
  who use it (409) instead of silently moving them to the default. The platform access matrix
  now scans every route for an inline role test, so a handler that takes the request context and
  also asks `current_user.is_admin` needs a written entry.
- **Platform staff access is now a committed, tested matrix (#1281).** Every route and code site
  through which `admin` or `super_admin` can act on a tenant's data is listed in
  `docs/security/platform-access-matrix.tsv`, derived from the route table and an AST scan, and
  `scripts/generate-platform-access-matrix.py --check` plus a unit test fail when a new path
  appears without a row. Per chokepoint kind the tests prove that no grant, a pending, expired or
  revoked one, a grant for another tenant and a personal grant on an organization resource are
  all refused, and that a platform admin holding no grant sees none of three tenants' content
  on any parameterless GET. Two platform routes were brought into line with the rest of that
  surface: the speaker cross-media diagnostic stays inside the active tenant and the caller's own
  rows unless the request holds a grant, and the degraded-embeddings listing records a
  platform metadata-access event like the other platform listings.
- **An organization admin could read a member's personal-file events (#1277).** The org audit
  read attributed any event without an organization stamp to every organization its actor
  belonged to, so `transcript.view_unredacted` on a member's personal file was readable by the
  admins of each organization the member joined. Events now say whose tenant their resource
  belongs to, and the org read refuses an event that names its own tenant.
- **Organization collections now open the organization's files everywhere, not only in the
  collection list (#1275).** A member of an organization collection used to see a colleague's
  file listed there and then get an error opening it; the gallery left it out; search and chat
  returned none of its text (a chat scoped to the collection resolved the files and answered
  from nothing). One rule now decides all of them: a member of an organization collection they
  may see reads the organization's files in it, read-only, on the file page, in the gallery,
  tags, search and chat. Search needs no reindex: the index filter gains a second arm on the
  chunk's `collection_ids`, computed per request, and adding or removing a file from an
  organization collection now refreshes those ids (it used to do so only for shared
  collections). `CLOUD_SEAM_VERSION` 12.
- **A revoked access token no longer resolves on optional-auth routes (#1274).** Logout-all, a
  password reset and an admin session termination stamp a per-user revocation epoch that is the
  only thing that ends a still-valid access token. `get_optional_current_user` did not pass the
  token's issue time to that check, so such a token still resolved to its user on every route
  that accepts an optional credential (media and thumbnails, the capability bypass, the
  capabilities endpoint). It now behaves like the strict dependency.
- **Platform administrators no longer read or change tenant content by UUID in a multi-tenant
  deployment (#1122).** `admin` and `super_admin` used to skip every tenant gate, so one admin
  credential could read, edit, delete and re-run any tenant's files, collections, speakers and
  tasks, and see PII that the owner's redaction policy masks. In multi-tenant mode (any active
  organization, or `TENANCY_MODE=multi`) the role now carries no implicit content access: staff
  reach a tenant only through a time-boxed support-access grant that the tenant approves, or a
  `super_admin` break-glass opening with a ticket. Every request under a grant is recorded in a
  fail-closed use log the tenant can read, and chat, search, content creation, downloads, exports
  and `/admin` routes refuse a grant. Single-tenant installs are unchanged. **Behavior change for
  self-hosted installs that created organizations:** by-UUID content verbs now need a grant. Set
  `TENANCY_MODE=single` to restore the old instance-wide access (cross-tenant access is then
  audited). See Operations -> Support Access & Break-Glass.

- **An `editor` share could permanently delete another user's file (#1103).** Every delete
  path (`DELETE /api/files/{uuid}` and the bulk `delete` action) resolved the file with the
  editor permission, so anyone a collection was shared with as an editor could destroy the
  files in it. Delete is now its own right: the file's owner, an organization admin of the
  file's organization, or a platform admin. Editors keep every edit right. A refused delete
  answers 403 (the bulk action reports a per-file `FORBIDDEN` result and carries on with the
  rest of the batch) and is audited as `file.delete.denied`. The gallery list now carries
  `can_delete` per file and disables **Delete** when no selected file can be deleted.

- **`url_ingest: False` did not disable URL import (#1109).** The capability was declared but
  read by nothing: `POST /api/files/process-url` and `GET /api/files/youtube/quota` stayed
  reachable and the upload dialog always offered the URL tab. Both routes now return 404 when
  the capability is off (for every account, including platform admins), and the URL tab is
  hidden.

- **A partial capability-resolver result granted features instead of withholding them (#868).**
  `get_capabilities()` merged a registered resolver's result over the community defaults, which
  are `True` for almost every key, so a resolver that omitted a tier-gated key on some code path
  silently granted it. The merge now fails closed: only a key the resolver returns as exactly
  `True` is on. An omitted known key, a non-bool value, a `None`/non-dict result, or a resolver
  that raises now denies (logged, once per distinct problem) rather than defaulting on or
  propagating. The default community resolver's result is unchanged. `CLOUD_SEAM_VERSION` is now
  **6**: a custom resolver that relied on omission meaning "community default" must return every
  key it grants — start from `{**COMMUNITY_CAPABILITIES, ...}` to keep that behaviour on purpose.

- **The CSP allowed WebSocket connections to any host (#1028).** `connect-src` was
  `'self' ws: wss:`; bare scheme sources let script open a socket to any host, and `ws:` a
  plaintext one. It is now `'self'`, which under CSP Level 3 still matches the app's own
  same-host notifications socket. `npm run build` now fails if the emitted CSP carries a bare
  `ws:`/`wss:`/`http:`/`https:` source. The reverse-proxy template's CSP header got the same
  change. Deployers who rewrite that directive with `sub_filter` must update the match string.

- **Production defaulted `CORS_ORIGINS` to the Vite dev origins (#1029).** A hardened
  deployment that leaves it unset now allows no cross-origin origins (same-origin needs
  none). Development keeps `http://localhost:5173` / `http://127.0.0.1:5173`. The resolved
  list is logged at startup. The documented comma-separated form
  (`CORS_ORIGINS=https://a,https://b`) also used to fail at startup with a settings parse
  error; it now parses, as does a JSON list.

- **Frontend nginx sends `Cross-Origin-Opener-Policy` / `Cross-Origin-Resource-Policy:
  same-origin` (#1030)** on every response, including the static-asset and HTML locations
  that re-declare their headers. HTML and static assets now carry one `Cache-Control` header
  each, not two. `Cross-Origin-Embedder-Policy` is deliberately not sent, because it would
  block presigned media.

- **Anonymous local-account routes did real work with local authentication disabled
  (#997).** With `local_enabled` off, `verify-email` / `verify-email/resend` now return 404,
  `register` is refused even when the env fallback says open, and `password-reset/*` serve
  only the active `super_admin` break-glass account — every other caller gets the usual
  generic answer with no reset work and no audit write. Invitations and `/token` are
  unchanged (they also serve external identity providers and LDAP).

- **Audit indexing no longer costs a HEAD round trip per event (#997).** The audit index's
  existence is checked once per monthly index per process, and the audit writer's OpenSearch
  client uses a 2 s timeout with no retries, so a slow OpenSearch can no longer hold every
  audited request for the library's default timeout.

- **SAML and OIDC handlers no longer block the event loop (#997).** Their synchronous config
  loads, user sync, lockout, audit and session work now run in the threadpool.

- **`GET /api/files/{uuid}` answers 404, not 403, for a file you cannot access (#1060)**, so
  the response no longer confirms that the file exists. The file page shows a not-found state.

- **Third-party telemetry and update checks are off by default.** pyannote usage metrics,
  huggingface_hub telemetry, the Deno and MinIO update checks, MinIO callhome, the player's CDN
  placeholder video and the npm update notifier no longer phone home; each can be opted back
  into from `.env` (see the Privacy block in `.env.example`).

- **Upload content sniffing is stricter (#1241).** Multi-byte container signatures are checked,
  the detected type must agree with the declared type and the extension, and control and
  bidirectional-override characters are stripped from filenames.

- **Host hardware telemetry follows the `system.hardware_stats` capability.** `/api/system/stats`
  answers 404 and the WebSocket GPU telemetry is not sent when it is off.

- **`pip` is removed from the production, lite and Blackwell runtime images (#1139).**

### Removed

- **`GET /api/asr-settings/config/{uuid}/api-key` (#1246).** It returned a saved cloud ASR key
  in the clear to the configuration's owner, and nothing in the interface used it. ASR
  credentials are now write-only like every other credential: responses carry `has_api_key`
  and `has_access_key_id` only. A script that read keys back must keep its own copy.

- **The legacy single-task transcription path is gone (#1225).** `transcription.process_file`,
  `legacy_task.py` and `background.py` (superseded by the 3-stage chain long ago) are deleted,
  along with `DiarizationProviderFactory.create_for_source` / `create_for_user` and the
  dispatcher's `_resolve_gpu_queue`. The plan is the only place that decides which detector
  runs and on which queue.

- **The hybrid map-tier chat summary (`chat.rag.map_tier_hybrid`) was measured and deleted
  (#532).** It cited 0.29 of in-scope files against 0.74 for the existing path.

- **The PostgreSQL full-text summary search leg** is replaced by the indexed summary plane
  (#963).

- **`ENABLE_DIARIZATION`.** Speaker detection follows each user's *Speaker detection* setting;
  the installer no longer writes the variable, `.env.example` drops it, and
  `GET /api/system/stats` no longer reports `diarization_enabled`. See Upgrade Notes.

## [0.5.1] - 2026-09-19

### Changed

- **Dependency maintenance pass across all seven grouped Dependabot updates.** Consolidated onto
  one branch, merged progressively with individually-tested merge commits rather than seven
  separate PR merges, so a conflict in one group never masked or was masked by another. Two of
  the reverted pins now have a permanent `ignore:` entry in `.github/dependabot.yml`
  (`sentence-transformers`, `typescript`: both semver-major) so Dependabot stops re-proposing a
  bump already known to break the build, plus a third scoped by version range (`fastapi`, capped
  below `0.137.0` — see Fixed).
- Added `backend/tests/unit/test_dependabot_yml_validity.py`: `.github/dependabot.yml` itself had
  no test coverage despite having previously broken silently — it now validates as YAML, every
  required update-entry field is present, and every pip `ignore[].versions[]` entry is a valid
  PEP 440 specifier.

### Fixed

- **`fastapi` 0.141.1 broke route mounting**: a grouped Dependabot bump exceeded a cap already
  documented in the pin's own comment (`<0.137`), and `/api/openapi.json` dropped from 395 paths
  to 3 — every route handler silently failed to mount. Reverted to `0.136.3` and capped via
  `dependabot.yml`'s `ignore:`.
- Four more dependency-resolver conflicts hidden inside the same grouped bumps, none caught by
  CI alone (only a real Docker build / `npm install` / full test gate surfaced them):
  `tokenizers` (reverted to 0.22.2), `sentence-transformers` (reverted to 5.7.0 across all four
  requirements files), `numpy` (reverted to 2.4.6), `presidio-anonymizer` (reverted to 2.2.362),
  and frontend `typescript` (reverted to `^5.9.3` — an `npm install` ERESOLVE conflict against
  `svelte-check@4.7.6`).
- **`./opentr.sh rebuild-backend`/`rebuild-frontend` reported success on a failed rebuild.**
  `docker compose up --build`'s exit code was never checked (the script deliberately runs under
  `set -uo pipefail`, not `set -e`); a broken dependency pin would rebuild the container, fail
  silently, and leave the previous (stale) container running while the script printed success.
  Both commands now check the exit code explicitly.
- **`scripts/verify-install-paths.sh`'s GitHub API helper could fail on a real response with no
  malformed data at all** — `gh_api()` piped `curl`'s output through `grep -m1` to pull
  `tag_name`/`default_branch` out of the JSON. `grep -m1` exits at its first match while `curl`
  may still be writing, so `curl` can receive SIGPIPE and report a spurious failure once GitHub's
  response is large enough to hit the race (measured: the repo API response is large enough in
  CI, though not always locally). Fixed with a bash herestring (`<<<`), which is backed by a temp
  file rather than a live process, so there is nothing to SIGPIPE.
- **The publish stage's security scan re-scanned an image already scanned before publish**
  (issue #937). `50-scan.sh` scans every declared leg before publish; `docker-build-push.sh`'s
  post-push `run_security_scan` scanned again, unconditionally, against the tag it just pushed
  — roughly 25 minutes of the v0.5.0 publish stage spent re-measuring content already measured
  earlier the same morning. `security-scan.sh` now reuses the prior report when the local
  image's digest (`docker image inspect --format '{{.Id}}'`) matches Trivy's own recorded
  `Metadata.ImageID` **and** the scan policy (severity threshold, fail-on-critical) is unchanged
  — a stronger claim than a second scan, not a weaker one, since nothing before this proved the
  image that got *pushed* is the image that got *scanned*.
- **The build stage never reused the local builder's cache when rebuilding the same legs on the
  remote multi-arch builder** (issue #938). `docker-build-push.sh` already had a registry
  build-cache mechanism (`--cache-from`/`--cache-to`, opt-in via `BUILD_CACHE_REGISTRY`), but
  `40-build.sh` and `80-publish.sh` never named that variable in their invocations, so an
  operator opting in got no cache reuse with no indication why. Both stage scripts now thread
  it through explicitly; the default stays off (unmeasured optimization).
- **The smoke stage's fresh-install rehearsal left a running stack behind, which then blocked
  its own next invocation** (issue #939). `85-smoke.sh` now tears the fresh-install rehearsal
  down on exit (reusing `test-fresh-install.sh --cleanup`'s existing ownership-stamp mechanism),
  and its `live-stack-stopped` precondition now names the actual blocking container's compose
  project and gives a context-appropriate hint instead of a blanket one.
- **The publish-time security scan examined `:latest`, not the tag it had just pushed.**
  `80-publish.sh` sets `PUSH_LATEST=false` (`:latest` moves later, in `promote`), so `:latest`
  was never the release being published — it was either absent (`lite`, published for the first
  time in v0.5.0, which is the only reason anyone noticed) or **the previous release**, whose
  report was then filed under the new version. `docker-build-push.sh` now scans the version tag
  in push mode.
- **The smoke stage's capability probe read docker's pull chatter as `torch.version.cuda`.**
  `docker run --pull always … 2>&1` folded docker's `Status: Downloaded newer image for …`
  into the same capture as the container's stdout; a CPU-only image prints an empty version, so
  `tail -n 1` returned the status line. The visible effect was a correct `lite` image failing,
  but the same bug made the **CUDA check unfalsifiable** — a backend shipping without CUDA would
  have been reported as "capability confirmed" (issue #680's failure mode with a green tick).
  The probe now pulls separately, reads stdout only, and prefixes the value with a sentinel so
  "empty version" and "printed nothing" are distinguishable.
- **The GitHub Release could not be created for a large changelog.** The body was passed as
  `--notes "$notes"`, and Linux caps a single argv entry at `MAX_ARG_STRLEN` (128 KiB), so `gh`
  exited `Argument list too long`. It now goes through `--notes-file`, and — since GitHub
  independently rejects a body over ~125,000 characters — an oversized section is published as
  its `Overview` plus `Upgrade Notes` with a link to the full entry.
- **A trimmed release body shipped dead anchor links.** The first version of that trim kept
  `Overview` alone, while the Overview links to `[Upgrade Notes](#upgrade-notes)` twice — for
  the AGPL-3.0 §13 redistribution obligations and the breaking-change list — so both resolved to
  nothing. `Upgrade Notes` is now kept too, and any anchor left without a heading is rewritten to
  an absolute CHANGELOG link.
- **CHANGELOG housekeeping**: `0.3.3` was dated `2025-01-13` (tagged `2026-01-14`), which placed
  it before `0.2.0`; and every version heading except `0.1.0` lacked the link-reference
  definition its `[x.y.z]` bracket implies, so they rendered as literal text rather than links.
  The one definition that existed still pointed at the pre-rename `davidamacey/OpenTranscribe`.

### Security

- **Fixed (issue #951): vendored `pcre2` CRITICAL CVEs via `psycopg2-binary`.** The wheel's
  `manylinux` build bundles its own copy of several shared libraries; on the arm64 wheel, the
  vendored `pcre2` was built against an AlmaLinux 8 base (`10.32-3.el8_6`) carrying three
  unpatched CRITICALs (CVE-2022-1586, CVE-2022-1587, CVE-2025-58050), invisible to a version
  bump since the wheel's own PyPI version never changes. Confirmed by inspecting the wheel's
  `.libs/` directory directly. Switched `psycopg2-binary` → `psycopg2` (source build) across
  every Dockerfile and CI workflow that installs it — a source build links the system's own
  `libpq`/`pcre2` instead of vendoring a copy, so the vulnerable artifact no longer exists at
  all. Verified in a full rebuild + rescan of every v0.5.1 release image: `lite-arm64` dropped
  from 4 CRITICAL findings to 1 (the remaining one, `libxml2` CVE-2026-6653, is unrelated — see
  below). Needs `libpq-dev` at build time; added to every affected Dockerfile and CI workflow.
- **Consolidated the week's 5 Dependabot PRs (#945-949)**, merged progressively with
  individually-tested merge commits. Caught 4 more real dependency-resolution conflicts the
  same packages this file's Fixed section above already reverted once, in the *previous* week's
  batch — Dependabot re-proposed all of them because no permanent `ignore:` rule existed for
  three of the four until this pass:
  - `numpy` 2.4.6 → 2.5.3: `ResolutionImpossible` vs presidio-analyzer/anonymizer's own
    `numpy<2.5.0` metadata. Reverted, `ignore:` rule added.
  - `tokenizers` 0.22.2 → 0.23.2: `ResolutionImpossible` vs `transformers==4.57.6`'s own
    `tokenizers<=0.23.0,>=0.22.0` metadata. Reverted, `ignore:` rule added.
  - `presidio-anonymizer` 2.2.362 → 2.2.364: `ResolutionImpossible` vs `cryptography==50.0.1` —
    2.2.364's own wheel METADATA declares `cryptography<49.0.0`. Reverted, `ignore:` rule added.
  - `requirements-lite.txt`'s `fastapi` pin was still `0.141.1` — the exact version already
    documented as broken in this file's Fixed section above. The original fix only touched
    `requirements.txt`/`requirements-ci.txt`; this file was missed. Reverted to `0.136.3`
    (matching the other two files); the existing `ignore:` rule already covers it going forward.
- **Fixed a pre-existing, unrelated test bug** surfaced while verifying the above:
  `test_security_reports_are_regenerable.py`'s filename matcher split a report's name on every
  hyphen and required exactly 3 parts, so `*-scan-verdict.json` (a legitimately tracked,
  currently-written artifact whose tool name itself contains a hyphen) was rejected as an
  orphan. Fixed the parser and registered the tool name, with 3 new guard cases.
- **`security-reports/SECURITY-ADVISORY.md` fully refreshed for v0.5.1** (previously last
  updated for v0.4.0). One CRITICAL remains across all 7 image legs — `libxml2` CVE-2026-6653 —
  confirmed to have no fix anywhere in Debian's repos as of 2026-09-20, so no dependency or
  base-image action can close it today. Its reachability is assessed honestly (ffmpeg's
  `libavformat`/`libavfilter`/`libavdevice` link it directly, and process every uploaded media
  file — a real if narrow path, unlike this document's other accepted-risk entries for packages
  this application never exercises), not reflexively dismissed. See that document for the full
  before/after CRITICAL counts, the HIGH-severity composition breakdown, and 3 further HIGH
  findings identified but not yet fixed (`transformers` major-version CVEs, deliberately
  deferred to v0.8.0's planned backend work; `msgpack`, confirmed not importable in the running
  app; `setuptools`, one flagged version not present in the shipped image at all).

## [0.5.0] - 2026-09-13

### Overview

This is OpenTranscribe's largest release to date, spanning the full transcription
pipeline, RAG chat, authentication, and operations.

**Core transcription & diarization.** **Diarization boundary correction** (issue #193) ships a
default-on word-boundary smoother plus an experimental acoustic backchannel re-check that
measurably reduce speaker mislabeling at turn seams. A **native diarization engine** now replaces
PyAnnote as the default on-box backend, and transcription and diarization run concurrently instead
of back-to-back (43% faster on a 66.5-minute test clip). **Content redaction** adds PII/profanity/
toxicity detection with read-time masking across every display and export surface, served by a
dedicated `celery-redaction` worker. The **cloud ASR provider suite** — AWS Transcribe,
Speechmatics, AssemblyAI, Gladia, and pyannote.ai — is now production-verified end-to-end. A
refactored **combined transcription engine** adds an optional multi-GPU split and a **hybrid
mode** (CPU transcription + GPU/MPS diarization) for small GPUs and Apple Silicon, alongside a
rebuilt **media download architecture** (presigned-URL streaming, async bulk export, bounded
derived-asset caching), CrisperWhisper model support, and an Engine Configuration admin-UI
cleanup.

**RAG chat & search.** Chat is rebuilt around **corpus-scale retrieval** — digests, map-reduce,
and a query planner replace the old single-pass approach — with a live **query-execution trace
panel**, an **honest retrieval-quality notice**, automatic LLM **context-window discovery**, and
a per-model **reasoning/thinking display**. **Multilingual search and chat** is now a one-click
switch, measured rather than assumed. Search gained a **unified in-app foundation** (PR #282),
working **tag search** (previously broken), and a first-class **Amazon Bedrock** LLM provider,
plus **tag management and sharing** and a **community Q&A panel extractor** for summarization.

**Identity, compliance & security.** This release folds in a full **authentication and identity
overhaul** (local/LDAP/OIDC/SAML/PKI/proxy/MFA/SCIM), **GDPR compliance hardening** (an erasure
ledger, legal-hold re-erasure, restore-path coverage), **FedRAMP AC-2** account-inactivity
expiration enforcement, and a **security hardening wave** of roughly twenty fixes closing SSRF
gaps, a quarantined-file data leak, session-cap and session-switching defects, tenant-isolation
gaps in comments and groups, an irreversible-admin-deletion gap, and FIPS/PKI validation holes —
most found by adversarial review rather than user reports.

**Platform & operations.** Production installs now ship a **backup/restore command** with
release-rehearsal coverage for both the upgrade and rollback paths, **watch sources** gained
per-file management and email notifications, deployments get **fresh/isolated environments** and
**in-app scheduled backups**, and the docs site, i18n (12 locales, four new this release), and
release engineering (`scripts/release.sh`) all saw substantial investment.

**Licensing.** OpenTranscribe ships the full **GNU AGPL-3.0** licence text, surfaces it in-app,
and carries the **§13 network-use source offer** (issue #862) — so a user interacting with a
hosted instance over a network can find the corresponding source. Every first-party package
manifest and every production image now declares `AGPL-3.0-only`, and the SBOM reports it
(#886). **If you redistribute or host this software, read [Upgrade Notes](#upgrade-notes).**

**Release-blocker wave.** The final pass before this release closed 32 milestone issues in one
merge (PR #921): raw exception text no longer reaches users on a failed upload, `/api/search`
and the directory endpoints are rate-limited, account enumeration is closed, the summary-search
leg gained filters/ranking/pagination, and a class of exception-echo leak invisible to the
existing scanner was swept and gated. Detail in the sections below.

**This release contains breaking changes** — see [Upgrade Notes](#upgrade-notes) before pulling.

### Added

- **`--with-pipeline-smoke`: the first real end-to-end pipeline test.** Every other e2e test
  either checks an upload merely lands in the backend (`test_upload.py`, never waits for
  completion) or drives the UI against a file that was already `status == "completed"` from an
  earlier session. `tests/e2e/test_full_pipeline_smoke.py` uploads a real-speech fixture, waits
  for real WhisperX transcription + diarization to finish, confirms OpenSearch indexed a word
  pulled from the actual transcript, then asks a real local vLLM (`--with-llm-test`, not the
  deterministic mock) a real question through the chat UI and asserts on a genuine answer.
  Strict opt-in (`RUN_PIPELINE_SMOKE=1`, never in `--full`/`--fast`), wired into
  `run-dev-tests.sh` as `--with-pipeline-smoke`, which brings up `--with-llm-test` on a GPU
  separate from this project's own and tears it back down if it started it. Found and fixed two
  real bugs while building it: `GET /files/{uuid}/segments` withholds transcript_segments until
  the independent async redaction step finishes even after transcription status reads
  `"completed"`; an LLM config's `model_name` must be vLLM's `--served-model-name`, not the HF
  repo id, which silently passes creation/activation but reports `available: false`.
- **`scripts/run-dev-tests.sh` overlay orchestration** (#630). Auth/LLM test overlays
  (`--with-mock-llm`, `--with-keycloak-test`, `--with-ldap-test`) now start/stop automatically
  based on which phase is requested, generalizing the mock-llm-only auto-start pattern to a
  declarative table (`scripts/lib/dev-test-overlays.sh`) with per-overlay DB-config
  reconciliation (`auth_config.oidc_enabled`/`ldap_enabled` restored to their prior value on
  exit) and an honesty test enumerating every `opentr.sh --with-*` flag as either
  managed-or-explicitly-exempt-with-a-reason. Fixed a real bug found while verifying this live
  from a git worktree: `compose_project_name()` fell back to `basename $REPO_ROOT`, which
  resolves to the *worktree's own directory name* rather than the main checkout's, so the
  live-stack preflight silently found no containers at all under this repo's own standard
  worktree workflow — now detects the actual running project via the `postgres` container's
  compose-project label. Also fixed `test_gpu_scale_smoke_live.py`'s
  `test_gpu_scaled_worker_is_registered_with_expected_concurrency`, which failed
  unconditionally on any single-GPU host instead of skipping (it checked only that Flower
  itself was reachable, not that the deployment was actually started with `--gpu-scale`) — the
  exact "auto-skip the multi-GPU portion on one GPU" behavior this effort set out to provide.
- **Signature-scoped automatic test-data cleanup** (#629). `scripts/cleanup-test-data.py`
  sweeps orphaned e2e-owned media, collections, tags, watch sources, speaker profiles, and chat
  conversations left behind by interrupted test runs — Tier A (unambiguous signature, e.g.
  `e2e-owned-<8hex>.<ext>`) auto-executes via `--execute-unambiguous`, Tier B/C stay dry-run/
  report-only. Media deletion goes through the HTTP purge API, never raw SQL, since MinIO
  objects/OpenSearch docs are unreachable from Postgres and child-row FKs are
  `ON DELETE NO ACTION`. `scripts/testrun-registry.sh` adds a flock-based liveness marker so a
  sweep never deletes rows from a run still in flight, even after a crash. Wired as an
  unconditional Phase-0 step in `run-integration-tests.sh`/`e2e/run-e2e.sh`
  (`OT_SKIP_TEST_DATA_SWEEP=1` escape hatch). Verified live: correctly identified and removed 2
  real orphaned media files in the dev database end-to-end.
- **Release-rehearsal coverage for `opentr.sh backup`/`restore` and `opentranscribe.sh
  update --rollback`** (#598). `test-upgrade.sh` proved the forward upgrade path but never
  exercised the documented recovery path — exactly what an operator reaches for in a real
  emergency. Five new phases (13-17), landing on top of #599's restore fix: phase 12 asserts
  the rollback precondition (`# OT_PREVIOUS_IMAGE_TAG`) a real `update --version` records —
  phases 07/08 now invoke that command instead of a hand-rolled `.env` rewrite, since the old
  rewrite never recorded it and a `--rollback` at the end of the scenario used to exit 1 with
  "no previous version recorded". Phase 15 restores the phase-06b pre-upgrade backup over
  damage inflicted through the real API and asserts **content digests**, not row counts (a
  delete+insert pair leaves counts unchanged) — including that a table introduced by a
  post-FROM migration does not survive the restore, derived from a table-list diff rather than
  a hardcoded name. Phase 16 runs the real `update --rollback` and asserts the FROM image
  actually **serves** the restored FROM database through its own API (login, file list,
  transcript text) — not merely that the command exited 0. Phase 17 proves the documented
  recovery loop (roll back → re-upgrade) completes cleanly. A `ROLLBACK_INJECT_FAULT`
  self-check (`truncate`/`no-damage`/`stale-oracle`, wired into the new
  `selftest-rollback-fault-injection.sh`, ~1 minute against a throwaway isolated Postgres
  container) deliberately breaks the tail so its own failure detection is exercised for real —
  a leg that silently asserts nothing looks exactly like a leg that passes. Along the way:
  restoring a plain-format `pg_dump` truncated mid-`COPY` was measured to replay with exit 0
  and silently wrong data (psql treats an unterminated `COPY ... FROM stdin` at EOF as simply
  ending the copy, not a parse error) — the same "reports success, changed nothing" shape #599
  fixed in the product, now pinned as a property of the rehearsal's own fault-injection design
  rather than assumed. Three new guardrails in `lib/guardrails.sh`
  (`gr_assert_target_is_test_database`, `gr_fingerprint_repo_backups`/
  `gr_assert_repo_backups_untouched`, `gr_assert_not_repo_cwd`) protect against the tail's
  `DROP DATABASE` touching anything but this run's own database, and against a staged
  `opentr.sh` invocation (bare `docker compose`, no `-f` chain, `./backups` relative to CWD)
  writing into the repo checkout. `--no-rollback` / `ROLLBACK_REHEARSAL=0` opts out;
  `--only-rollback` resumes at phase 12 against an already-completed run. Deliberately out of
  scope, each for a stated reason: `backup --encrypt` (unattended `gpg` has no
  `--passphrase-file`), the in-app scheduled-backup system's own end-to-end restore proof, and
  MinIO/OpenSearch restore (the DB restore does not touch either — asserted, not just
  unclaimed).
- **Production installs now have a shipped `backup`/`restore` command** (#613). Every real
  self-hosted install (curl-install via `setup-opentranscribe.sh`, or an existing install kept
  current with `opentranscribe.sh update-full`) had **no way to run backup or restore at all**:
  `opentr.sh` is deliberately not in `release-manifest.txt` (its bare `docker compose` calls
  with no `-f` chain only work in a repo clone — MEASURED that the base compose file alone is
  an invalid project outside one), and `opentranscribe.sh`, the script that actually ships, had
  no `backup)`/`restore)` case at all. So the #599/#600/#610 restore-safety hardening landed
  this cycle never reached a real deployment, and `opentranscribe.sh:572`'s own #610 rollback
  preflight told operators to run `./opentr.sh restore <backup>` — a file they do not have.
  Fixed by promoting `backup_database`/`restore_database` out of `opentr.sh` into
  `scripts/common.sh` (already shipped, `release-manifest.txt:52`), parameterized by a leading
  compose-files chain and front-end name, and wiring `backup)`/`restore)` into both front ends
  — one implementation of the `DROP DATABASE` path, not two that could silently diverge.
  `opentranscribe.sh`'s arm wraps the call in `set +e`/`set -e`: the shared code is written for
  `opentr.sh`'s deliberate absence of `set -e` and has several unchecked `docker compose ...`
  statements that would otherwise abort the whole restore mid-flight under `opentranscribe.sh`'s
  own `set -e`. It also explicitly reads `POSTGRES_USER`/`POSTGRES_DB`/`BACKUP_HOST_PATH` from
  `.env` before calling in — `opentranscribe.sh` has no `set -a; source .env` prologue, so
  without this a restore would silently target the default database name on any install that
  customised it. Also fixed: `restore_database` never created `./backups` (a copied-in dump
  restored onto a fresh install failed closed with a message blaming `pg_dump`), and
  `scripts/release-tests/test-upgrade.sh`'s phase 06b/15 now stage `opentranscribe.sh` + base
  **and** prod compose (previously staged `opentr.sh` + base-only, which was itself an invalid
  compose project — the exact defect this release blocks on, unnoticed through a full rehearsal
  cycle because the postgres container it `exec`'d into was already running from an earlier,
  correctly-chained `up`). `docker-compose.backup.yml` (the overlay the in-app scheduled/S3
  backup feature needs mounted) is a separate, not-yet-shipped gap — tracked as its own
  follow-up rather than folded into this fix.
- **PKI testing now generates its own isolated env fragment and never touches `.env`.**
  `scripts/pki/generate-test-env.sh` emits two gitignored artifacts (`pki-test.env`,
  `pki-test.compose.yml`) that a new `add_pki_overlay()` in `opentr.sh` sources after `.env`,
  replacing two ~25-line `--with-pki` blocks that were duplicated verbatim in `start_app()` and
  `reset()`. Verified end to end against a pristine `cp .env.example .env` clone:
  `RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py` passes 14/14 with a continuous
  sha256+mtime poll recording **zero writes to `.env`** across the whole run, and a paired red
  check (blanking the fragment reproduces the predicted 400 "PKI authentication is not enabled")
  confirms the wiring is load-bearing, not just present. Six pre-existing PKI bugs surfaced and
  were fixed along the way: `PKI_ADMIN_DNS` was documented as comma-separated when the parser
  requires semicolons (a DN's own commas made comma-separated silently grant zero admins);
  `setup-test-pki.sh` told operators to configure `admin@example.com`, the exact cert #593
  stopped using because it collides with the seeded dev super_admin; `scripts/pki/start-pki-
  prod.sh` (superseded by `opentr.sh start prod --build --with-pki`) is deleted; `--with-pki` in
  dev mode was outright refused despite `docker-compose.pki-dev.yml` already existing to serve
  it, which in turn uncovered a reference to a nonexistent `backend/Dockerfile.dev` and a
  `0600`-permission nginx key unreadable by the frontend's non-root user; `--with-pki`'s
  `--fresh` port-isolation exemption was factually wrong (it does publish ports) and is now
  properly isolated, with a new test asserting every exemption's stated reason is actually true
  of its overlay, not just present; and `env_file: .env` was **mandatory** at 19 sites across
  three compose files, so a fresh worktree with no `.env` at all — the actual root cause of
  #593's original blocker — couldn't even reach `docker compose config`.
- **Watch sources: per-file management, reachable at last** (#489). Each source card gets a
  **Files** button opening its full import history — what was imported, skipped, or failed, with
  the actual reason rather than a count. Server-side status filter and filename search (so it
  works on a source tracking thousands of files), pagination, and per-row or bulk **Retry** and
  **Delete record**. Retry is the only way to bring back a *skipped* file: a skipped record is
  terminal, so fixing the underlying problem alone would never re-import it. It is honest about
  what it does — the row moves to **Pending** and a scan is requested, which may queue behind a
  running scan or fall beyond `max_imports_per_scan`, so the copy says "queued" and the list
  refreshes itself when a scan lands rather than claiming success. Retry is not offered on files
  the API would refuse (already imported, in flight, or a part folded into a stitched recording).
- **Watch sources: email notifications can be attached to a specific source** (#490). "Notify me
  only when *this* source fails" was modelled in the backend and unreachable from the UI. A
  **Notifications** panel on each source card lets the source **owner** — not just a super admin,
  since holding a mailer's credentials and subscribing your own source to one are different
  rights — attach configurations with per-link notify-on-success / notify-on-error flags and
  extra recipients. It warns when a link is configured but would send nothing: both flags off, a
  disabled configuration, or no recipients on either side. Deleting a configuration now shows how
  many sources it would stop notifying.

- **Multilingual search and chat is a one-click switch, and it is measured** (#453). The
  Settings → Search picker now badges each embedding model *Multilingual* / *English only*,
  shows whether it is downloaded, and offers **Download & deploy** for one that is not — a
  non-default model previously required two hand-built API calls that 404ed for every model
  anyway. Chat derives its language support from the configured model instead of a hardcoded
  English-only constant, the English cross-encoder reranker is skipped on predominantly
  non-English content rather than reordering text it cannot read, answers follow the
  question's language (quotes stay in their original language), the rewritten retrieval
  query is never translated, search highlighting stems in each document's own language, and
  the library's languages are offered as a search filter. Measured on 206 human-judged
  Spanish MIRACL queries: nDCG@10 **0.7618** with the multilingual model vs 0.6570 with the
  English default (+16 % relative), with committed baselines under
  `backend/tests/eval/baselines/miracl-es-*`. The default model **stays English** — the
  multilingual model costs ~6.5× the ingest embedding throughput and its effect on English
  corpora is unmeasured — but it runs on the same 1 GB heap floor as the default, so
  enabling it needs no resource change.

- **FedRAMP AC-2 account-inactivity expiration is now enforced, not just documented** (#567).
  `ACCOUNT_EXPIRATION_ENABLED` / `ACCOUNT_INACTIVE_DAYS` (off by default) previously existed
  only as unread `Settings` fields. A daily Celery sweep now deactivates accounts whose
  `last_login_at` is older than the threshold, audit-logs each deactivation
  (`AUTH_ACCOUNT_EXPIRED`), never touches an account that has never logged in (`NULL` stays
  exempt), and refuses to leave zero active `super_admin` accounts.

- **A native diarization engine is now the default, replacing PyAnnote for the on-box pipeline**
  (#538). A from-scratch `diar-server` sidecar (`docker-compose.diar-native.yml`, wired through
  `./opentr.sh start dev --with-diar-native`) now runs behind `DIARIZER_ENGINE`, selectable
  independently of the ASR engine, and `local_provider.py`/`factory.py` consolidate diarization
  onto one seam regardless of which backend serves it. The sidecar also classifies speaker
  gender while it already holds the decoded audio, so the enrichment tail's separate ~87–90s CPU
  wav2vec2 pass is skipped whenever `DIAR_NATIVE_GENDER` is on — verified end to end producing
  the same labels as the CPU path at higher confidence (male 0.999/female 0.989 vs. 0.999/0.593).

- **Chat gained a live query-execution trace panel** (#514). Every chat turn can stream its
  retrieval pipeline stages — routing, planning, legs, reranking, synthesis — live over SSE as
  they happen, rendered as a paced, collapsible tree rather than only after the answer lands.
  It is diagnostic only — never stored, never changes the answer — and exists specifically so a
  user can tell whether an answer came from the transcript they expected or from unrelated
  material that happened to rank.

- **Corpus-scale RAG chat: digests, map-reduce, and a query planner replace the single-pass
  retrieval-only pipeline for large libraries** (#403). The retrieval-only design silently gave
  wrong or partial answers once a library grew past what a single retrieval pass could cover;
  this adds a genuine map-reduce leg over per-recording digests for "across many transcripts"
  questions, a rules-based query router (measured at 0.104% lookup leakage) that decides which
  leg(s) a question needs, a query planner that runs legs in parallel, recurrence detection so a
  recurring meeting series is treated as one entity across sessions, and per-speaker summary
  digests with rename propagation. Deterministic, LLM-free ingest artifacts (facts, an
  extractive digest, keyphrases) feed all of it. Supporting changes: a digest citation renders
  as a labeled **summary**, never as something someone actually said; an answer built from zero
  excerpts is now flagged rather than presented as confident; recording date/time provenance is
  now tracked and surfaced; a selectable hybrid search fusion strategy (#363) was added as the
  underlying plumbing; and search gained a digest plane and `doc_type` discriminator. Output
  redaction (masking what the model *writes*, not just what it was given) also landed here.

- **The chat LLM's context window is now discovered from the provider instead of trusting a
  hardcoded 8192 default** (#533). A silently-truncating default previously capped every long
  transcript regardless of what the configured model actually supports; the app now probes and
  records the real value.

- **Reasoning ("thinking") support is now a measured per-model capability, not an assumed one**
  (#64). Whether a configured LLM exposes a separate reasoning/thinking phase used to be
  guessed; it is now determined and recorded per model, which is what lets the chat UI correctly
  show or hide the collapsible reasoning display and correctly separate thinking from the answer
  only when a request actually asked for it.

- **Chat and search now show an honest retrieval-quality notice** instead of presenting every
  answer with equal confidence. Surfaced when the underlying retrieval is weak (e.g. sparse
  corpus, low-confidence matches), telling the user the answer may be incomplete rather than
  letting a thin result set look as authoritative as a well-covered one.

- **GDPR compliance hardening: an erasure ledger, legal-hold re-erasure, and restore
  reconciliation** (#442). Erasure previously left no durable record that an Art. 17 request was
  ever made or fulfilled. A new erasure-ledger service now records that erasure was requested
  (deliberately with **no free-text column**, so the ledger itself can never become a copy of
  the PII it documents), a legal hold can be lifted and the file re-erased, and a reconciliation
  task finishes erasures that could not complete in one pass.

- **Audit events now cover resource sharing and group membership changes, and separate the
  acting user from the affected one** (#443). Collection sharing, tag sharing, and group
  membership changes previously emitted zero audit events. Five new event types
  (`RESOURCE_SHARE`/`RESOURCE_UNSHARE`, `GROUP_MEMBER_ADD`/`_REMOVE`/`_ROLE_CHANGE`) are now
  wired at all seven mutation points. Audit rows also now carry the actor (`user_id`) and the
  subject as distinct first-class target fields, rather than only recording who did something
  with the affected user buried in an unqueryable `details` blob.

- **Postgres now enforces a server-side backstop against transactions left open during slow
  work** (#440). 35 known "open a session, do slow non-DB work, commit later" leaks were already
  fixed in application code, with `scripts/audit-session-lifetime.py` guarding against
  regressions; this adds the missing layer underneath — `idle_in_transaction_session_timeout`,
  tunable via `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` (default 5 minutes, `0` disables it), which
  can only terminate a connection sitting idle inside an open transaction and never interrupts a
  legitimately slow running query.

- **The transcript view now renders as soon as the transcript is durable, not at pipeline
  completion.** Segments are committed and readable at ~78% progress, but the client previously
  waited for the full completion event plus an extra second before fetching. Progress keeps
  running after the transcript appears, and speaker labels attach in place afterward via the
  existing `speaker_updated` events.

- **A community-contributed Q&A panel extractor is now a selectable system summarization
  prompt** (#136). Produces a clickable index of question → answer → the timestamp range where
  the answer was given, useful for recurring panels that field audience-submitted questions.

- **Four new locales — Italian, Arabic, Korean, and Dutch — bring the UI to 12 supported
  languages.**

- **`./opentr.sh` gained `--gpu-device N` and `--no-bindmount`.** `--gpu-device N` retargets the
  running stack's GPU without hand-editing `.env`. `--no-bindmount` forces a
  measurement/benchmark stack to run fully baked container code instead of the dev bind-mount,
  so a benchmark run can't silently pick up an uncommitted local change.

#### Tag management (PR #381, by [@forrestsatterfield](https://github.com/forrestsatterfield))

Tags could be created but never corrected — no rename, no merge, no way to delete a single one, and the only cleanup was an admin-only purge of every unused tag in the deployment. Meanwhile the app generated duplicates itself: the auto-labeler resolved a name against its normalized form before creating anything, while the paths a person types into matched on the exact stored string, so typing `Interview` beside an existing `interview` made a second tag the AI would then match.

- **One resolver for every creation path.** Manual tagging, upload prepare, URL ingest, watch-source polls and auto-labeling all resolve through `services/tag_service.py`: normalized-exact (case, hyphens, underscores and repeated whitespace collapse), a 50-character clamp, and a SAVEPOINT-guarded insert. Bulk paths use a batched sibling that costs a constant number of queries regardless of list length.
- **Rename, merge and delete**, each showing what it would touch **before** it acts — including a count of files beyond the caller's own library, since a shared tag reaches further than you can see. Merge collapses the duplicate-association case rather than aborting on it, and locks rows in id order so two merges in opposite directions cannot each delete the other's survivor.
- **Accept / reject for auto-labeled tags.** Rejecting removes only the associations the AI created; a tag people have also applied by hand survives with that work intact.
- **Collision clusters** group tags that normalize to the same name, with a preselected survivor and separately-ranked near matches that are never cluster members.
- **Bulk apply across a gallery selection**, from the Tags button or Organize → Add / Remove tag.
- **Tag management is a modal**, reached from a **Tags** button beside Collections; with a selection it applies to those files, with none it manages the library. Tags are metadata over the library, not a destination.
- **Ownership is explicit.** Every tag reports `mine`, `system` (the shared vocabulary every account sees) or `shared_with_me` (someone else's, visible because they shared the media it sits on). The UI offers Rename/Delete only where the backend will accept them, and `GET /tags?scope=` takes the same three values so a scoped request returns rows reporting that ownership. Admins can promote a tag into the shared vocabulary, which folds identically-named tags into it so a deployment converges on one `Interview`.
- **Tags travel with shared media.** Sharing a collection makes its files' tags visible to the recipients — in the picker, the gallery filter and search — computed from the file rather than copied, so unsharing removes them again with no cleanup. A second person tagging a shared file reuses the existing tag rather than adding the same word twice.

#### Tag sharing and the ownership model (`v386_add_tag_share`)

A tag was either yours alone or published to the whole deployment, so giving one word to a colleague meant publishing it to everybody — or letting each person coin their own copy, which is the duplication this feature exists to stop.

- **Share a tag with specific users and groups.** `tag_share` mirrors `collection_share` (one user or one group, CHECK-constrained, partial unique indexes). Deliberately **no permission column**: a share grants *vocabulary* — see it, filter by it, apply it — while rename/merge/delete stay with the owner.
- **Every tag reports its `ownership`**: `mine`, `system` (the shared vocabulary), or `shared_with_me`. `GET /tags?scope=` accepts those same three values, so a scoped request returns rows reporting that ownership. The UI offers destructive actions only where the backend will accept them.
- **Tags travel with shared media**, computed from the file rather than copied — so unsharing removes them again with no cleanup step, and a second person tagging a shared file reuses the existing tag rather than adding the same word twice.
- **Tag management is a modal** beside Collections, with search, sort, a create field, the files each tag touches, and bulk chips shared with the collections modal. AI tag review was removed: it asked users to judge a tag with no media on screen, which is the file detail page's job.

#### Release engineering (`scripts/release.sh`)

- **The release process is now a staged, resumable, agent-drivable command sequence instead of
  a prose checklist.** `scripts/release.sh` is a thin dispatcher over `scripts/release/NN-<stage>.sh`
  stage scripts (`preflight → bump → verify → test → build → scan → rehearse → tag → publish →
  smoke → promote → finish`), each independently runnable via `status | explain <stage> |
  <stage> | run <version> [--skip|--only|--from] [--dry-run] [--json] [--yes]`. A release ledger
  under `.release/<version>/steps/` records status, operator, SHA and any override per stage, so
  a release that dies partway through resumes rather than restarting from zero. `tag`, `publish`,
  `promote` and `finish` are the only stages that reach outside the repo — they refuse without
  `--yes` and each carries an `ask` rule in `.claude/settings.json`.
- **Derived version facts replace hand-maintained tables that rot.** The Alembic head is now
  derived from the `down_revision` graph (previously `grep '^revision' | tail -1`, which sorted
  by filename and only worked by luck once the id chain became non-contiguous); FROM/TO versions
  for the upgrade-rehearsal scenario are self-derived from the `VERSION` file and the newest git
  tag that also has published Docker Hub images.
- **Runtime version verification**: a new public, DB-free `GET /api/version`
  (`{version, git_sha, build_time, api_version}`) and `/health/ready` now always report
  `schema`/`schema_revision`/`schema_head`, so the harness can assert "a container started"
  really means "the new code, at the new schema, is running" rather than trusting a tag.
- **Schema-drift gate**, scoped to categories that actually raise at runtime rather than a
  hand-maintained allowlist.
- **Reproducible installs**: `setup-opentranscribe.sh --version vX.Y.Z` / `--branch <ref>` pins
  every download call to that ref; the default resolves to the latest **published GitHub
  Release** (not the newest tag, since images are promoted after the tag lands) and never
  silently falls back to `master` on a resolution failure.
- **Real-speech release-test fixtures**: both release scenarios derive two 45-second speech
  clips from an existing repo test asset and gate on them in `preflight`, closing a gap where a
  rehearsal would have failed at the upload step (synthetic tone audio transcribes to empty
  segments).

### Fixed

- **Switching the UI language rendered the PREVIOUS language.** Pick a language and it
  applied; pick a second and the UI only partly changed; pick a third and it showed the
  second. The rendered language trailed the selection by exactly one change, which made
  the 12-locale support effectively unusable past the first switch.

  `locale.set()` updates the store **synchronously** while `i18next.changeLanguage()`
  runs **asynchronously** (the locale strings are code-split, so the chunk is fetched
  first). `t` is `derived(locale, …)`, so every `$t(…)` recomputed the instant the store
  changed — while i18next was still serving the old strings. When the switch finally
  completed, the `languageChanged` handler wrote a value the store **already held**, and
  svelte's `writable` uses `safe_not_equal`, which does not notify for an unchanged
  primitive. No subscriber ever ran again, so the UI kept whatever i18next had at the
  previous recompute. A monotonic `i18nGeneration` counter, bumped on `languageChanged`
  and derived from by `t`, makes the re-render independent of the locale *value* having
  changed — the exact property that failed. `LanguageSettings.svelte` separately mirrored
  the store into a `bind:value` variable that a reactive statement wrote back to, so which
  of the two won depended on update ordering; the `<select>` renders `$locale` directly now.

  ⚠️ Neither regression test asserts on `document.documentElement.lang` or the `<select>`
  value: both are written synchronously and were **correct throughout the bug**, so a test
  checking them passes against the broken build while the UI is visibly stale. The unit
  test asserts on subscriber *notifications*; the e2e test asserts the rendered label
  equals that locale's real translation, read from the shipped locale JSON.

- **Fresh installs could not start: MinIO deleted its Docker Hub images.** `minio/minio`
  and `minio/mc` no longer exist on Docker Hub — the registry API returns `object not
  found` for the repository and for the exact tag we pin, while anonymous pull tokens are
  still issued normally, so this is a removal rather than a rate limit. Any host without a
  warm image cache — i.e. **every new install** — failed with `pull access denied`.
  Existing deployments kept working only until someone pruned their images, which is why
  nothing surfaced it until the release rehearsal's fresh-install scenario ran on a clean
  host. The object store now pulls from **`quay.io/minio/minio`**, at the same pinned tag
  and the same digest
  (`sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e`) — the
  identical artifact, not a substitute, verified by pulling both and comparing. The
  offline-install bundle and its uninstaller were repointed too; a bundle that pre-pulls a
  deleted image produces a tarball silently missing the object store.
  ⚠️ **No action needed on upgrade** — compose pulls the new reference on the next
  `./opentr.sh start`, and existing data is untouched. Note for planning: the tag we pin,
  `RELEASE.2025-09-07T16-13-09Z`, appears to be the **final community release** — every
  newer tag upstream is a `.hotfix.*` build — so this pin will not receive further upstream
  updates, and an S3-compatible replacement is being evaluated for a future release.

- **Summary search ignored every filter, had no ranking, and broke `result_type=all`
  pagination** (#831). The Summaries tab applied **none** of the ten filter dimensions the
  Transcripts tab honours, so one request's two legs disagreed about which files the caller had
  asked for. Results came back in `id` order — newest-first, with no relevance signal — and are
  now ranked by `ts_rank` with an `id` tie-break. (`ts_rank`, not `ts_rank_cd`: cover density
  scores how closely query terms sit together, which is meaningful in prose and meaningless
  across a JSONB blob where adjacency is an artifact of key order.) `total_pages` reached only
  the transcript leg, so a summaries-only search reported 0 pages however many hits it found.

- **Summary search masked whole documents to return a few lines** (#822). Every matching file's
  entire summary tree was redacted and then almost all of it discarded, so a detector outage
  anywhere in a file withheld results the user was never going to see. Masking is now applied
  per returned leaf.

- **Chat citation snippets were capped far below the indexed chunk, and the card clipped them
  anyway** (#913, #832). `SNIPPET_CHARS` was a flat 240 and the card clamped to two lines
  regardless, so a wider cap would have had no reader-visible effect. The cap is now derived
  from the indexing target (the same method already shipped for digest and overview snippets),
  and each card gained a keyboard-accessible **Show more / Show less** toggle, rendered only
  when the snippet exceeds what the card previously showed in full.

- **The file-detail page showed nothing when processing failed** (#841). `FileHeader.svelte`
  gated its error display on `file.error_message`, a field no schema emits.

- **A cached retrieval pool could be reranked by the wrong model** (#834). `ChunkHit.language`
  was not round-tripped through the retrieval cache, so a restored pool read as "language
  unknown" — which the reranker's voting rule treats as a non-vote. A pool of entirely
  non-English chunks could therefore fail the non-English check and be reordered by the English
  cross-encoder, destroying a correct retrieval order.

- **Celery queue depth undercounted, and two implementations disagreed** (#892). The metric read
  a bare `LLEN`, which sees only the default priority sub-list, and ignored reserved
  (prefetched, unacknowledged) work entirely — so a saturated fleet trended toward zero, the
  inverse of the truth. Both `/metrics` and `/api/system/stats` now derive from one measurement
  that sums all 10 priority sub-lists plus reserved work in a single pipelined round trip
  instead of 120 sequential ones. A second defect went with it: the old reader used the *result
  backend* client rather than the broker, so a deployment pointing `CELERY_RESULT_BACKEND`
  elsewhere reported 0 forever.

- **A fresh install could fail permanently on a race with its own database.** `run_migrations()`
  could not distinguish "Postgres is not up yet" from "the migration failed", and `main.py`'s
  lifespan turns either into `SystemExit(1)`. On a **new volume** the official postgres
  entrypoint runs a temporary server with TCP listening disabled while `initdb` and the
  bootstrap SQL run, so `pg_isready` answers over the unix socket — satisfying
  `depends_on: service_healthy` — while TCP is still refused. Measured on a fresh stack:
  postgres up at 10:11:43, backend at 10:13:17, backend still dead with `Connection refused`.
  The failure is **permanent, not transient**, because the dev backend runs `uvicorn --reload`
  whose parent holds the listening socket: the container stays `Up (unhealthy)` with its port
  open and answering nothing, so Compose's `restart` never fires. A bounded wait
  (`DB_STARTUP_WAIT_S`, default 120s, `0` disables for an orchestrated deploy with its own
  readiness gate) now precedes the migration, and re-raises the original `OperationalError` so
  a genuinely unreachable database still fails loudly and names the real cause. Aborting on a
  real migration failure is unchanged — that behaviour is deliberate.
- **The diarization engine recorded on a transcript could be fabricated.** `finalize.py`
  resolved `diarization_model` with a hardcoded
  `result.get("diarization_model", "pyannote/speaker-diarization-community-1")`. The true
  values were not missing — `merge_cloud_diarization` reads `provider_name`/`model_name` off
  the `DiarizeResult` the provider returned, and `_run_cloud_asr_pipeline` was dropping the
  metadata when building its result dict. The constant was correct only by luck (the local
  provider happens to serve those weights), so any other diarization provider on that path was
  recorded under **PyAnnote's** name, beside a `diarization_provider` of `NULL`. Now
  propagated; an unknown engine leaves the column NULL rather than asserting one nobody
  verified.
- **Neural search could never self-heal** (#36). `neural_search_bootstrap` is routed to the
  `utility` queue, consumed only by `celery-cpu-worker` — which did not mount `/ml-models`. The
  retry loop that `main.py` promises will recover a missed startup one-shot failed with
  `[Errno 13] Permission denied: '/ml-models'` forever, silently leaving the deployment on
  BM25. The mount is now on every worker that consumes that queue, derived from the task's own
  routing so moving the queue moves the requirement with it.

### Fixed — testing and release tooling

- **The rehearsal preflight reported "no containers in the way" about the very stack that was
  in the way** (#899). `lib/guardrails.sh` filtered by **compose project label**, but docker
  refuses to create a container whose **name** is taken, whatever project owns it — and a
  previous scenario's stack runs under `ot-reltest-lite`/`ot-reltest-fresh` while using stock
  `opentranscribe-*` container names. One run printed `✓ no live opentranscribe-*/transcribe-app-*
  containers running` immediately above `✗ FATAL: required ports already in use`, both describing
  the same 18 containers. The port guard caught it, so nothing shipped broken, but the ✓ had
  already sent the operator looking elsewhere. The name set is now **derived from
  `docker-compose.yml`'s own `container_name:` declarations** — precise enough not to
  false-positive on an unrelated `opentranscribe-homepage` (the reason a `name=^opentranscribe-`
  filter was rejected), and complete across projects. `${VAR:-default}` entries are resolved
  rather than skipped: all three gpu-scale/gpu-split workers default to the stock project, so
  dropping them left 3 of 19 names unguarded.
- **`--cleanup` printed `✓ cleanup complete` and exited 0 with 14 containers still running**
  (#900). Its labelled sweep targets `${TEST_PROJECT_NAME}` while the installer's containers run
  under the stock `opentranscribe` project — deliberately, since the scenario exercises what a
  real `curl | bash` install produces — so the sweep matched nothing, the volume removals
  correctly refused *because* those containers still held the volumes, and success was reported
  anyway. The next rehearsal then failed its preconditions for a reason unrelated to the release.
  Cleanup now verifies before claiming success and fails naming both the leftovers and the
  command that clears them. It deliberately does **not** auto-`docker compose -p opentranscribe
  down`: that project name is also a real production install's, and `--cleanup` runs no preflight
  proving otherwise. `test-matrix.sh`'s inter-leg cleanup no longer discards that diagnostic to
  `/dev/null`, where the only surviving symptom was a port check whose remedy
  (`./opentr.sh stop`) is the wrong advice for this cause.
- **The visual-baseline capture pointed half of every run at the wrong deployment.**
  `update-visual-baselines.sh` passed `--base-url`/`--backend-url`, which redirect only what the
  **browser** talks to; fixtures reaching a backing service directly read `conftest.py`'s env
  vars, defaulting to the **shared dev stack** (`OPENSEARCH_PORT` 5180, `POSTGRES_PORT` 5176).
  So the one tool whose entire purpose is running against an isolated stack silently queried the
  shared one. It surfaced as `file_detail` failing with *"never got transcript chunks indexed
  within 420.0s"* while the capture stack's own worker log showed the chunks being indexed. The
  service ports are now exported; the same assertion passes in ~27s.
- **Nothing in the e2e readiness chain ever waited for the frontend.** A `200` on `/` proves
  nothing against Vite, which serves the shell immediately and transforms the module graph on
  demand — the dominant cold cost, esbuild dependency pre-bundling, blocks every module request
  until it finishes. So the first navigation after a container recreate paid for the whole SPA,
  landing on whichever test ran first as a fixture timeout. A warm-up now runs in the e2e
  session preflight (covering `run-e2e.sh` standalone too) and as a fourth quiesce leg.
- **The release rehearsal left its last scenario's stack running**, and `lib/guardrails.sh`
  refuses to start while any `opentranscribe-*` container exists — so the *next* rehearsal failed
  its preconditions with exit 3, reading as an unmet precondition of the release rather than
  residue from the previous run.
- **The published security reports could not be regenerated.** 21 tracked files used pre-#667
  un-suffixed names (`backend-trivy.json`) that nothing has written since the multi-arch split,
  dated weeks earlier and describing images two releases old while presenting as the current
  posture. Orphans removed, the real per-architecture legs published, and a guard now derives
  valid names from the scanner's own component map. The multi-MB machine JSON is no longer
  committed — regenerable, and Trivy embeds the scanned image's `ENV` block.
- **GPU workers were SIGKILLed 10 seconds into a stop, with no shutdown handler** (#782).
  `opentr.sh stop` gave a CUDA-holding worker Docker's default 10-second grace period and no
  chance to release the device, so a stop during transcription could leave the GPU wedged. A
  `worker_shutting_down` handler now releases GPU resources before the drain, and every
  CUDA-holding service carries `stop_grace_period: ${OT_STOP_GRACE_GPU:-30}s`. The 30 seconds
  is measured, not guessed — worst clean stop across three runs on an idle A6000 was 4.44 s.
  It is deliberately not larger: a SIGTERM arriving during **boot** is never handled, so the
  container burns the whole window and is SIGKILLed anyway (31.09 s at T+2s versus 4.55 s once
  ready), and a longer value only lengthens that hang.
  ⚠️ **This covers an idle or between-stages worker, not one mid-decode** (#809). With
  `--pool=threads`, `executor.shutdown(wait=True)` blocks the shutdown signal until the running
  task returns, so no handler can preempt an in-flight transcription; it still runs to the
  ceiling and is SIGKILLed. Releasing earlier instead would free VRAM under a live CUDA kernel,
  which is worse. Stopping a worker mid-transcription therefore remains unsafe.
- **The docs image shipped on end-of-life Node 20** (#780). Dependabot's Docker ecosystem
  rewrites `FROM` lines and nothing else, so a bump moved the frontend to `node:26-alpine` and
  left `.nvmrc`, three workflow literals, and `docs-site/` behind — and `/docs-site` was never
  a bump candidate at all. Every Node build stage is now pinned from one source and gated
  against future drift, including an EOL-date check so three files agreeing on an obsolete
  major cannot pass. Running the frontend suite on the version the image actually ships also
  surfaced a real incompatibility: Node ≥26 predefines a `localStorage` global that shadows
  jsdom's, which vitest then declines to install, so every test touching storage saw
  `undefined`.
- **Release assets had no checksums, and the SBOM was attached by glob** (#781). `finish`
  attached artifacts with a bare existence glob, which was vacuous in both directions: three
  stale `*-sbom.json` files are git-tracked, so presence proved only that `git checkout` had
  run, while the offline package was globbed from `dist/*.tar.gz` when the builder writes
  `offline-package-build/linux/*.tar.xz` — wrong directory and wrong extension, so it had
  never been attached to any release. The asset set is now derived per published leg and
  checksummed.
- **`FROM_VERSIONS` was documented but never implemented** (#783), so the upgrade rehearsal
  silently ignored it and always tested the derived single hop. It now overrides the
  derivation, and the skip-version upgrade policy is stated rather than implied.
- **No patch/hotfix path existed** (#784), despite four of the last five minor releases needing
  one within 24 hours. Hotfixes now branch from `release/<major>.<minor>`, and release
  validation runs on those branches so a hotfix PR gets the same metadata CI as one onto
  `master`.
- **Chat retention tests depended on the contents of the developer's database.** The sweep
  selects by age across the whole table, so asserting on the returned delete count also counted
  whatever real conversations happened to be older than the window — failing locally, on a
  machine whose dev data had simply aged, for a reason unrelated to the code. CI never saw it,
  because each job gets a fresh Postgres. The test population is now normalised inside the test
  transaction rather than the assertions being loosened.
- **Pre-release UI defect wave** (#739–#746, #649). Eight defects found by a UX/UI review of
  the release candidate, plus an audit of every path sharing their root cause. The upload
  wizard had a dead Skip button and resized between steps; its fixed-height body now fills so
  the footer anchors to the dialog bottom. "Add speaker" silently created an auto-named
  speaker before the name was entered (the name is now taken first), and unconfirmed LLM
  suggestions rendered as if they were the confirmed speaker name. Clearing the search box
  left stale results on screen. The gallery duration filter never applied, and the speaker
  filter was empty unless speakers had been manually labelled, so unlabeled speakers are now
  surfaced. The transcript modal header scrolled away and took the match counter with it.
  Icon buttons went invisible in one theme, which a light/dark parity audit fixed along with
  the placeholder and modal shapes that did not match what replaced them. #649's
  premature-interaction timing races were audited across the remaining interactive paths and
  removed, and a `VideoPlayer` `seekToTime` regression was caught by live verification rather
  than by the suite.
- **Speaker and search index consistency** (#657, #666, #674, #675, #698, #702). Editing
  transcript text never reindexed OpenSearch, so search served the pre-edit text
  indefinitely; mutation now triggers a reindex and the corpus-version cache key is derived
  rather than assumed. Assigning a speaker to a profile now re-scores the library.
  `semantic_confidence` was comparing three different score spaces against one threshold. The
  v3→v4 embedding migration lost profile voiceprints and cross-file links: failures were
  counted as successes, the migration lock did not correspond to a real transcription pause
  point, profile voiceprints are now backfilled into v4 before finalize behind a fail-closed
  guard, kNN reads carry a dimension guard, the embedding-mode cache moved into Redis, and
  three scale limits and the UI ETA formula were corrected. Speaker and profile embeddings
  are now purged after commit rather than inside the transaction, and backup/restore covers
  the OpenSearch speaker embeddings that previously lived nowhere else (#658).
- **Celery prefork pool death spiral** (#631). Forked children failed to boot for 10h46m
  without the pool ever reporting unhealthy. The unbounded Hugging Face Hub call was removed
  from the fork initializer, the CPU-Whisper preload is now bounded so a stalled Hub cannot
  freeze the loop, and the healthcheck detects a respawn storm instead of counting a
  perpetually-restarting worker as alive.
- **Diarization sidecar correctness** (#661, #669, #721). `diar-server` ran against OpenBLAS
  0.3.29, outside the range upstream validates, and now bundles the validated build; the DER
  risk was measured on amd64 and the arm64 gap recorded rather than assumed away. A stale
  `ENGINE_SHARED_VOLUME_PATH` silently killed the Stage 1 to Stage 2 handoff. Diarize inputs
  are converted to `ndarray` before indexing. Runtime CUDA device selection is now
  deterministic and honours the environment. The claim that embeddings are bit-identical
  across devices was tested and found false, and the code no longer relies on it.
- **Install and image publishing** (#680, #723, #770, #772, #768, #759). The one-line install
  was broken for every published release because the manifest was read from a different ref
  than the files it lists. Published images are now tagged by capability rather than
  architecture alone, the publish gate is fed per-platform manifests instead of the index,
  and the capability tag scheme is reachable from the install path. The lite rehearsal
  hard-failed on a correct lite image. `fresh-destroy` leaked profile-gated services, their
  volumes, project-scoped image tags, and the compose network, the last of which accumulated
  11 networks and exhausted Docker's address pool host-wide. `restart-*` ignored `--fresh`
  and restarted the live stack while reporting success, `--fresh` dev image tags now stay
  isolated from the shared `:latest`, and three live checks were inverted by `| grep -q`
  under `pipefail`.
- **Concurrent-session cap could never shrink an existing backlog back down** (#632). The
  `terminate_oldest` policy revoked exactly one session per login while minting exactly one —
  a conservation law once the active count already sat at or above the configured cap, proven
  via 6 days of live DB data (creates == revokes exactly, count pinned at 1342 regardless of
  the configured limit). Two further defects found and fixed in the same pass: a race with no
  gap lock (concurrent logins could each mint with zero eviction, netting the count *up*), and
  five other token-minting paths (OIDC, SAML, PKI, proxy, MFA enrollment, session reissue)
  enforcing no cap at all — only the interactive login endpoint did. `enforce_session_ceiling()`
  expresses the fix as a postcondition ("keep the newest N active sessions") rather than an
  action ("revoke one"), closing the race in a single parameterized
  `UPDATE ... RETURNING`. A new `session.cap_sweep` nightly beat task backstops every user as
  defence in depth (an admin lowering the cap doesn't retroactively shrink sessions minted
  under a higher one).
- **Reranker/embedding model loaders had no offline guard** (#631, partial — the underlying
  10h46m Celery prefork-pool wedge that motivated this investigation self-healed before live
  diagnosis was possible and remains open as a root-cause investigation). `get_reranker()` and
  three sibling HuggingFace loaders (`_get_sentence_transformer`, `SpeakerDiarizer.load_model`,
  `speaker_attribute_service.load_models`) had no `local_files_only` guard, causing ~23-30s
  DNS-retry storms against huggingface.co on every cold start when the model cache is warm but
  the network isn't reachable. Also replaced `celery inspect ping` with a real
  child-process-existence check (`celery_pool_healthcheck.py`) for the 5 prefork-pool worker
  queues — `inspect ping` is answered by the Celery MainProcess regardless of whether the
  forked child pool is alive, so it structurally cannot detect a wedged pool. Closed a real
  FK-violation race in `chat/service.py._persist_reply` when a conversation is deleted
  mid-stream. Verified live: rebuilt the affected containers from the merged code and confirmed
  Docker's healthcheck subsystem actually reports the 5 workers `healthy` under the new check.
- **`--with-pki` enabled unauthenticated admin impersonation from the LAN** (#620). The
  fixture's trusted-proxy default was `127.0.0.1/32,172.16.0.0/12,192.168.0.0/16`, written into
  the stack as **both** `RATE_LIMIT_TRUSTED_PROXIES` and `PKI_TRUSTED_PROXIES` — and those are
  not the same kind of setting. The second one decides whether a bare `X-Client-Cert-DN` header
  is believed *as an identity*: `pki_mode` defaults to `header`, so a DN with no certificate at
  all is accepted from any peer in the allowlist. `192.168.0.0/16` is the range ordinary
  consumer/office routers hand out, `docker-compose.yml` published the backend on the host's
  wildcard address, and the admin DN is not a secret (`setup-test-pki.sh` hardcodes it), so on
  such a LAN any other device could `POST /api/auth/pki/authenticate` with a forged DN header
  and receive admin tokens — no certificate, no password. Reproduced through the real
  `_extract_user_info_from_request` before the fix and refused after it. The rationale comment
  that justified the range was wrong twice over: it claimed the value only enabled
  `X-Forwarded-For` spoofing (it also gates identity) and that "production never loads it"
  (`opentr.sh`'s `add_pki_overlay()` generates and sources it for
  `./opentr.sh start prod --build --with-pki` too). Three independent closures, because none of
  them alone is sufficient: the allowlist is now **derived** from the compose project's own
  docker network (`docker network inspect ... .IPAM.Config`) instead of guessed, which keeps
  #615 fixed — that host's real subnet is `192.168.96.0/20` — while trusting one `/20` rather
  than the 4096 in the enclosing `/16`, and is safe by construction because docker's IPAM
  refuses a pool overlapping an existing host route; the backend's published port binds to
  **loopback** for a `--with-pki` stack via a new `BACKEND_BIND_HOST` (default `0.0.0.0`
  everywhere else, so no other deployment changes), so mTLS-terminating nginx is the only front
  door; and the PKI nginx configs now **clear** `X-Client-Cert`/`-Verify`/`-DN` on every
  backend-facing location except the one that actually terminated mTLS. That last one was the
  same bypass a layer up and survived any narrowing of the CIDR: the plain-HTTP `:8080` server
  had no `/api/auth/pki` block, so the request fell through to the generic `location /api/`,
  which forwarded a client-supplied DN header from a peer the allowlist trusts *by design*.
- **The AWS Bedrock LLM provider was implemented but unreachable — no schema/UI wiring
  existed to select it** (#596). The runtime call path (`llm_bedrock.py`'s Converse/
  ConverseStream integration, and the non-streaming `chat_completion` fix landed alongside
  this issue) worked, but `BEDROCK` was missing from the user-settings wire enum
  (`schemas/llm_settings.LLMProvider`), `LLMService._get_provider_config` had no branch for
  it (so `LLM_PROVIDER=bedrock` in `.env` silently no-opped — `BEDROCK_MODEL_NAME` was
  declared and documented but read by nothing), and `validate_connection` fell into the
  OpenAI-compatible "derive a `/models` URL" branch, which has nothing to derive from for an
  SDK call — a Bedrock "Test Connection" always failed with "No endpoint configured for
  bedrock" regardless of whether Bedrock was reachable. Fixed: the schema enum, a dedicated
  `_get_provider_config` branch gated on `BEDROCK_MODEL_NAME`/`BEDROCK_REGION` presence
  (never an API key — Bedrock has none, credentials resolve via boto3's standard AWS
  credential chain), a `validate_connection` branch that drives a real Converse call the same
  way Claude/Anthropic's does, and a frontend provider option with a model-ID field only (no
  base URL, no API key — both are genuinely inapplicable, not merely hidden). The AWS region
  and credentials remain a **deployment-level** setting (`BEDROCK_REGION`/the AWS credential
  chain), matching how the existing runtime call sites already read them, rather than a new
  per-configuration field — see `backend/app/services/CLAUDE.md`'s "LLM features" section.
  Reasoning-probe support (`llm_reasoning.PROBEABLE_PROVIDERS`) remains deliberately excluded
  pending a real measurement against a live endpoint. Verified structurally against a mocked
  boto3 client (config validation, system/user-settings resolution, and the real Converse
  request shape) — **not yet verified against a live AWS Bedrock account**; that is the one
  remaining step before this can be considered fully closed.
- **Remaining #620 adversarial-review findings (items 2-8) and issue #619** (release-rehearsal
  harness): two rehearsal assertions bypassed `as_record` and could never fail the gate, now
  routed through it; `test-fresh-install.sh`'s last phase had the same silent `set -e`
  truncation bug #617/#618 fixed in `test-upgrade.sh`; the speaker-suggestion `suggestion_source`
  clobber guard is now applied at the accidental-clobber writer site; #617's post-fix wait didn't
  close the LLM-suggestion-write race, and #618's B-4 rescoping could vacuously pass with zero
  running containers — both fixed; the MinIO KMS master key is now `chmod 600` in `.env`; the
  speaker-profile activation endpoint's post-`flush()`/`commit()` region is now explicit;
  `restore_database`'s `flock` gained an availability guard; and a #619 media_file/
  backup-content-diff async-write race in the rehearsal harness was closed. Plus a LOW-priority
  bundle: `GladiaProvider` now detects an unfollowed 3xx redirect at upload/job-submission/poll
  instead of letting `raise_for_status()` pass it through as success (was spinning the ASR poll
  loop for the full 7200s timeout on a redirect); `gpu-scale-smoke.sh`'s Flower worker-stats
  parser switched from a whitespace-split `read` to an explicit `|`-separated one, with a third
  failure branch distinguishing "registered but no stats" from a stale entry; two doc-drift fixes
  (`speaker_labels.py`, `test_file_mutation_permissions.py`) and one documentation-only
  clarification of `llm_settings.py`'s deliberate per-owner `is_active` scoping.
- **`test_active_neural_model_is_deployed` (search-quality suite) asserted OpenSearch neural-model
  activation exactly once** (#612), racing `app.main.initialize_neural_search`'s 15s-delayed
  background bootstrap on a brand-new `--fresh` deployment. Now polls for up to 90s before
  failing. The issue's second reported failure (a semantic query returning no results) is a
  corpus-content question independent of this race and remains open.
- **`opentranscribe.sh` had no way to select the scheduled-backup overlay
  (`docker-compose.backup.yml`) on a production install** (#616) — `--with-backup` is an
  `opentr.sh`-only dev flag, and the production manager script's `get_compose_files()` never
  considered the overlay at all. Fixed with a new `BACKUP_OVERLAY_ENABLED=true` in `.env`,
  deliberately a DEDICATED toggle rather than keying selection off `BACKUP_HOST_PATH` being
  non-empty — `.env.example` ships that var SET (`./backups`), so a non-empty check would have
  auto-enabled the overlay for every existing install on its next update, and the overlay also
  sets `path.repo` on the OpenSearch service, so that would force-recreate OpenSearch on every
  such install. `.env.example` ships `BACKUP_OVERLAY_ENABLED` commented out, and
  `docker-compose.backup.yml` is now listed in `release-manifest.txt` (`optional`) so a
  self-hosted install actually downloads it.
- **The release rehearsal's rollback phase could crash outright, and — once it stopped
  crashing — still fail for two further reasons** (#618). The same unguarded-command-under-
  `set -e` class of bug as #617, this time a bare `curl` against the frontend inside an
  assignment, which returns non-zero on a connection failure alone and killed the script with no
  trace; a new `ac_wait_for_frontend()` (mirroring `ac_wait_for_health`'s poll/timeout shape,
  non-fatal on timeout) now guards it. Once the crash was fixed, the check it guarded still
  failed: `docs-site/` was never staged into the rollback rehearsal tree, the same gap already
  fixed for the post-upgrade tree — with `pull_policy` forced to `never` and no local
  `docs-site/` to build from, `docker compose up` for the remaining services aborted the whole
  batch, not just docs, since the rollback scenario starts everything from a stopped app rather
  than swapping one running service. A third instance of the same `set -e` class was found
  during the real end-to-end verification run this fix enabled for the first time: phase 18's
  summary step piped `as_summary` (which deliberately returns 1 when any assertion failed)
  through `tee`, and under `pipefail` that non-zero return killed the script before it could
  print its own "Finished" line or exit cleanly. Verified end-to-end with a real
  `test-upgrade.sh --yes` run: `.phase/` reached `18.done` for the first time ever. Two
  remaining, unrelated async-write-timing races (the same class #617 partially fixed, affecting
  different tables) were found and deliberately deferred as issue #619, non-blocking — every
  actual product-level integrity check in that same run (login, file access, transcript content,
  search, new work after upgrade) passed.
- **A release rehearsal failure late in the run could silently truncate the last several phases
  with no error trace** (#617). `dbs_diff_fingerprints()` is documented as informational — a
  non-zero return means a table digest differs, already recorded — but both production call
  sites (the restore assertion and a later digest check) invoked it as a bare statement under
  `set -euo pipefail`. Any real digest mismatch tripped `set -e` and killed the whole script on
  the spot, silently truncating the rollback-serves-data and re-upgrade verification phases that
  should have run after it. Both call sites are now guarded with `if`/`then`/`fi`, the same
  pattern the rehearsal's own fault-injection selftest already used. The mismatch that originally
  surfaced this was itself a benign timing race: speaker gender-attribute detection fires as
  fire-and-forget the instant a file's status flips to completed, and the rollback-oracle backup
  was taken immediately after seeding returned, with no wait for that async task to settle — so
  the speaker table could gain attribute values between the "before" snapshot and a later
  comparison. A new `dbs_wait_for_speaker_attributes()` polls until every seeded file's speaker
  rows have settled before either backup artifact is taken.
- **Speaker display-name changes could silently drift out of sync with the search index at 8
  (then 9) different repair/propagation sites** (#605). The index writer resolves a speaker's
  label through `canonical_speaker_label()` (`display_name` → confident `suggested_name` @
  ≥0.75 → `name` → "Unknown Speaker"), but 8 repair/propagation sites still used an older,
  less-correct `display_name or name` rule, and 5 writers of `suggested_name`/`confidence`
  dispatched no chunk-plane propagation at all — so a suggestion crossing the 0.75 confidence
  threshold, or later changing, could leave the OpenSearch index holding a stale label with no
  recurrence guard. A new `canonical_speaker_label_for_row()` is now the single resolver every
  repair site imports, and the 5 previously-silent writers (speaker identification, the
  reject-suggestion path, the reprocess pipeline's speaker_llm stage, and both confidence tiers
  of the retroactive-matching loop — previously only the ≥0.75 tier dispatched) are wired
  through `SpeakerRenameTracker`. Rejecting a suggestion now also clears
  `suggested_name`/`suggestion_source`, not just `confidence` — a second bug where
  `was_auto_labeled` kept reading a rejected suggestion as still live. One already-drifted
  production speaker was found and repaired via a targeted, single-file reindex (not a global
  one) after the fix landed. A follow-up sweep found a 9th site the original pass missed
  (`_handle_update_profile_action`'s profile-wide rename still computed the old ad hoc chain)
  plus two more untracked writers with no tracker wiring at all —
  `SpeakerMatchingService.assign_speaker_to_profile` (confidence alone can cross the suggestion
  threshold with no `display_name` write) and the standalone `scripts/batch_speaker_matching.py`
  maintenance script — both now record before/after via the tracker.
- **A truly fresh `cp .env.example .env` install couldn't boot MinIO, and `--with-pki` could
  silently refuse a valid client certificate** (#614, #615). `MINIO_KMS_AUTO_ENCRYPTION=on` (the
  shipped default) requires `MINIO_KMS_SECRET_KEY` in `<key-name>:<base64-32-bytes>` form;
  `.env.example` shipped the placeholder `CHANGE_ME_auto_generated_on_install`, which isn't that
  format, so MinIO crash-looped (`FATAL Failed to connect to KMS: kms: invalid secret key
  format`) until an operator generated a real key by hand. A new `ensure_minio_kms_secret()`
  generates one on first run, called from both `start_app()` and `reset_and_init()`. Separately,
  `--with-pki`'s trusted-proxy CIDR default (`127.0.0.1/32,172.16.0.0/12`) didn't cover Docker's
  whole auto-assigned bridge range — once the default pools are exhausted by other concurrent
  Docker networks on a host, the daemon spills into `192.168.0.0/16` chunks, and the fail-closed
  trusted-proxy check silently refused a peer outside the allowlist (a valid client cert just
  landed back on `/login` with no error). Measured against the real dev stack's own network
  (`192.168.96.0/20`, already outside the old default on a host with ~34 unrelated Docker
  networks) rather than assumed. The first fix widened the default to a blanket
  `192.168.0.0/16`; that was itself a vulnerability and is superseded by the `#620` entry
  below, which derives the actual subnet instead. A same-night follow-up audit
  of this work found four more real gaps: `restore_database` returned exit 1 on a **successful**
  `--no-safety-dump` restore because its own last statement's exit status silently became its
  return code; the pre-`DROP DATABASE` service stop ran unchecked, unlike every other destructive
  step in the function; two concurrent restores had no lock against racing each other's replay
  (now a non-blocking `flock`, released via an INT/TERM/ERR/EXIT trap since most failure branches
  call `exit N` directly); and the newly-generated MinIO KMS key — which every object written
  under KMS auto-encryption depends on for decryption — printed no warning that losing it makes
  that data permanently unreadable, and had no guard against an ambiguous `.env` with two
  `MINIO_KMS_SECRET_KEY=` lines.
- **The release rehearsal's chat SSE assertions were silently skipped on every run, having
  misread the chat answer's own text as an error frame** (#611). Not a backend bug — the
  backend's SSE stream and error-frame emission were exonerated four independent ways. The bug
  was in the harness: `ac_chat_completion` printed three newline-separated records (answer /
  citation-count / error) and consumed them by line position (`sed -n '1p/2p/3p'`); the mock
  LLM's answer is multi-line markdown, so line 3 of the answer text was misread as an error code.
  Because the harness's error branch then fired on this false positive, it had been skipping two
  real assertions — chat summary non-empty, chat turn has at least one citation — on every
  single run; they had never actually executed. A new `parse-chat-sse.py` parses the stream into
  one line of JSON instead of positional `sed`, so answer content can never forge a record
  boundary. Verified live against an isolated `--fresh` deployment: single-line JSON, a 686-char
  real answer, 7 citations, and both previously-skipped assertions now execute and pass. The AST
  guard added to `test_chat_sse_contract.py` to prevent this class of defect recurring was itself
  found bypassable: it claimed to check "every `event: error` frame" but actually scanned a
  hardcoded two-file list, invisible to a third file, and only matched bare-name `sse(...)`
  calls, silently skipping `chat_service.sse(...)`-style attribute calls a refactor would
  naturally produce. It now walks every `app/**/*.py` file and matches both call forms — which
  immediately surfaced two real, previously-unscanned `sse("error", ...)` emitters with no
  `code` field at all (`api/endpoints/files/subtitles.py`, `api/endpoints/files/__init__.py`),
  now fixed with a literal code each.
- **Resolving every suggested speaker on a file could cause speaker identification to silently
  re-run on it** (#603 follow-up). `task_detection_service`'s "has LLM speaker ID already run on
  this file" check reads `Speaker.suggestion_source == "llm_analysis"` as its sole existence
  proxy. Both the reject-suggestion path and the #605 fix for `was_auto_labeled` reading a
  rejected suggestion as still live nulled `suggestion_source` alongside
  `suggested_name`/`confidence` — so a file where a user rejected (or manually confirmed) every
  suggested speaker read as never-identified, and speaker identification got re-offered and
  re-dispatched, regenerating the exact suggestions the user had just resolved (held off only by
  the ~30-minute cooldown, not actually prevented). Every reader of `suggestion_source` already
  requires `suggested_name`/`confidence` to also be truthy before treating a suggestion as
  active, so leaving `suggestion_source` set after accept/reject can't resurrect a live
  suggestion — it only preserves the historical record `task_detection_service` needs.
  `suggested_name` and `confidence` are still cleared, which is the part #605 actually needed.
- **Semantic search could miss the obvious file for a compound-concept query** (#606).
  `_build_text_query`'s fuzzy `multi_match` (fuzziness `AUTO`) applied unconditionally to
  multi-word queries — OpenSearch's fuzzy multi-term matching is an OR, not an AND, so the
  stemmed term "explor" (from "exploration") fuzzy-matched the unrelated stemmed term "export"
  (Levenshtein distance 2), and "space exploration" scored a false keyword hit on every "Export
  Controls Sync" chunk with zero support for "space" anywhere in that file. A second, independent
  defect surfaced once the first was fixed: OpenSearch 3.4's collapse + hybrid RRF
  (`score-ranker-processor`) returns a wrong, query-independent ranking whenever the keyword leg
  matches zero documents — confirmed live via two unrelated zero-keyword-hit queries producing
  byte-identical collapsed scores. The fuzzy clause is now single-word-only, and a cheap count
  pre-check routes a fully keyword-starved query to a neural-only collapse body instead. A
  follow-up audit found the multi-word decision itself was computed off a length-filtered word
  list (`len(w) >= 2`), so a query with one short token (e.g. "x exploration") was scored as
  single-word once the short token was dropped, silently reopening the exact false-positive class
  this fix closed — measured live: 7 hits before the fix (2 false positives) vs 5 after. Fixing
  that also deleted **all** typo tolerance for multi-word queries outright, despite the docs
  still advertising it; a second, additive fuzzy clause (`operator: and` + `fuzziness: AUTO`,
  requiring every term to fuzzily match something) restores it without reproducing the original
  single-lucky-neighbour bug — measured live: "exploratino sapce" (two typos) went from 0 hits to
  3.
- **`opentr.sh restore` could let a newer, already-running app silently re-migrate a
  just-restored older backup forward** (#610). `restore_database()` unconditionally restarted
  the app services it had stopped, on every code path — success, failed replay, and failed
  verify alike. In a rollback scenario the image that came back up was the newer one, and since
  the backend runs `alembic upgrade head` on every startup, it immediately re-migrated the
  just-restored older backup, destroying the entire point of the restore. The documented
  rollback recipe in `docs-site/docs/operations/upgrading.md` reproduced this verbatim — a
  shipped operational defect, not just a rehearsal artifact. A new pure decision function
  (`pg_restore_restart_decision`, fail-closed on any unknown or corrupt schema head) now governs
  whether to restart, and `opentranscribe.sh update --rollback` gained a companion preflight that
  reads the live Alembic head, asks the target image's own migration tree whether it recognizes
  that revision, and refuses (exit 1, overridable with `--force-downgrade`) on a miss.
  `--migrate-forward`/`--no-restart` flags make the choice explicit rather than automatic.
- **Flower's worker list could permanently omit a healthy worker that simply wasn't ready within
  Flower's first second of life** (#609). `/api/workers` is populated by a single `celery
  inspect` broadcast issued once, at Flower's own process startup, with a 1-second reply timeout,
  and Flower never re-inspects on its own — any worker not ready to answer in that window is gone
  from `/api/workers` forever, regardless of pool type (the `--pool=threads` hypothesis in the
  original issue was ruled out by direct probing). `gpu-scale-smoke.sh` and
  `bulk-processing-cheatsheet.sh`'s `bulk-workers()` now force `?refresh=1` with a bounded retry
  instead of trusting the cached snapshot, and `docker-compose.yml`'s flower command raises
  `--inspect_timeout` to 10000ms and drops two flags (`--queues=`, `--broker=`) that Flower's own
  argv filter silently discarded and that were actively misleading about what was configured.
- **A quick-win batch closed six small, independently-filed defects** (#604, #589, #593, #594,
  #607, #608). `gnupg` was missing from the backend's production Dockerfile, so
  `backup_service`'s `gpg --symmetric` step had no binary to call (#604).
  `_get_or_create_collection_with_dedup` inferred whether it had created a new collection from a
  cache-invalidation side effect that fired identically on both the real-create and the
  lost-race/collision path, so callers could not tell the two apart — it now returns
  `(collection, created: bool)` explicitly (#589). The PKI E2E test admin certificate's email
  matched the seeded dev super_admin, and `assert_email_link_permitted` unconditionally refuses
  any email-matched link onto an existing super_admin — a new `pkiadmin@example.com` test cert
  breaks the collision (#593). `UserASRSettings.base_url` was modeled but never wired into
  `GladiaProvider`; it now is, guarded by a new fail-closed `ASR_ALLOW_PRIVATE_ENDPOINTS`
  mirroring the LLM SSRF-guard pattern (#594). `UserLLMSettings.is_active` silently defaulted to
  `True` on every row instead of funneling through the single `_set_active_configuration` path on
  create/set-active/PUT/delete-promote (#607). And `full-test-matrix.md`'s vLLM GPU-utilization
  guidance for a 12 GB card was corrected from a claimed-passing `<=0.45` (which doesn't fit at
  any tested setting, per the issue's own measurements) to an honest NOT MEASURED, with a new
  `LLM_TEST_VLLM_EXTRA_ARGS` passthrough added as an unverified workaround path (#608).
- **The in-app scheduled/S3 backup feature's `pg_dump -Fc` output had no restore path at
  all** (#600, P0). `pg_restore` — the only tool that reads custom-format output — appeared
  nowhere in the repo; `./opentr.sh restore` sniffed the file's `PGDMP` magic bytes and
  printed a hint command (`docker compose exec -T postgres pg_restore -U $db_user -d
  $db_name - < $backup_file`) that was itself broken (wrong redirect placement) and, fixed
  naively, reproduces #599's exact silent-corruption bug: drifted data survives, and
  `alembic_version` ends with two conflicting rows — `pg_restore` exits 1 there (unlike
  `psql`'s 0), but only after already committing the partial damage, so the nonzero exit is
  not the safety net it looks like. Two of the operations guide's own documented restore
  recipes had the same defect. `./opentr.sh restore` now dispatches on the magic bytes into
  a real `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges` replay
  branch, reusing #599's confirm / mandatory safety-dump / drop-recreate / verify sequence
  unchanged — one user-facing command, two internal replay backends. The safe path
  deliberately does **not** pass `-j`/`--jobs`: measured, it is mutually exclusive with
  `--single-transaction`, so parallel restore is a documented, accepted cost of the
  atomicity guarantee (an operator who needs it can still run `pg_restore -j` by hand). The
  verifier's expected-table-count now reads the archive's own `pg_restore --list` TOC,
  filtered on the type field (`$4 == "TABLE" && $5 != "DATA"`) rather than the naive
  `grep -c ' TABLE '`, which overcounts by matching `TABLE DATA` entries too (measured: 4 vs
  the correct 2 on a two-table archive) — a verifier built on that filter would fail every
  correct restore. For an S3-destination backup, whose local artifact is deleted right after
  upload, `./opentr.sh restore --from-s3 <name>` fetches it first via a new
  `python -m app.scripts.fetch_backup` (run inside the backend container, the only place the
  AES-256-GCM-encrypted S3 credentials can be decrypted) — fetching after the database is
  dropped would leave an operator holding an unreachable bucket and no way to authenticate
  to it, so the fetch is ordered strictly before anything destructive and the fetched
  artifact's size and magic bytes are verified before it is trusted. Proven end to end by a
  new integration suite that runs the real `run_pg_dump` inside a container built from
  `opentranscribe-backend:latest` against a throwaway, network-isolated Postgres — not a
  hand-fabricated `-Fc` file — plus a fast static suite pinning `pg_dump --format=custom` so
  a future format change fails loudly in the unit suite instead of only in an integration
  test somebody skipped.
- **`./opentr.sh restore` silently failed to restore data into a populated database and
  reported success anyway — and left `alembic_version` with two conflicting rows** (#599,
  P0). A plain `pg_dump` file carries no `DROP`/`--clean` statements, so replaying it into
  an already-populated database made every statement fail; without `ON_ERROR_STOP`, `psql`
  exited 0 regardless. Worse, the backup's `alembic_version` row did not collide on
  primary key with a drifted row already present, so it inserted successfully while every
  data-table `COPY` failed — leaving two rows in a table Alembic requires exactly one from,
  un-migratable without manual repair. `restore` now guarantees an exact restore by
  dropping and recreating the database (`DROP DATABASE ... WITH (FORCE)`, PG13+) and
  replaying the dump inside a single transaction, so a failure rolls back to nothing rather
  than a hybrid schema. It also: takes a mandatory pre-restore safety dump (fails closed if
  that dump itself fails), requires typing the database name to confirm (not `y`/`n` — a
  reflexive `y` was judged far more likely for a command whose name sounds recuperative),
  verifies the restored row/table counts and `alembic_version` before ever printing success,
  and now reads `POSTGRES_USER`/`POSTGRES_DB` from `.env` instead of hardcoding
  `postgres`/`opentranscribe` (a non-default name previously meant `backup`/`restore` could
  silently target the wrong database). `--yes` and `--no-safety-dump` support scripted use.
- **A watch source importing the same recording twice under two names** (#489). Content dedup
  filtered out the source being scanned, so a folder holding `meeting.mp4` and a renamed copy
  imported both and reported each as fresh. The `duplicate_same_source` skip reason existed in
  the schema and was produced by no code path at all.
- **An incomplete multi-part recording could be stitched early and transcribed as if whole**
  (#489). `retry_count` doubles as the multipart wait-scan counter, but failed standalone
  imports increment the same column — so a part that had failed twice entered the group already
  "aged" and, at the default wait of three scans, tripped the stitch on its very first grouping
  scan. The result was a silently truncated recording. The counter now resets on entry into the
  wait, so an established wait still ages and the missing-parts timeout still fires.
- **A deduplicated upload was reported as a failed upload** (#489). `POST /files` answers a
  content match with a structured 409 naming the file you already have, precisely so the UI can
  say so; nothing in the frontend consumed it, so a correct refusal surfaced as an upload error.
- **Watch-source email notifications could be dropped with no trace** (#490). A disabled
  configuration, or a link resolving to no recipients, was skipped silently — an admin who never
  received mail had nothing to diagnose. Both now log a warning naming the configuration.
  `additional_recipients` was also unvalidated free text, so a typo'd address was accepted and
  quietly discarded at send time; it is now rejected on save.

- **A model switch's re-embed could be silently skipped, leaving search ranking two
  incomparable vector spaces against each other** (#453, the #437 failure class). The reindex
  coordinator leaked its per-user lock on two early-return paths, so a reindex dispatched
  within the following hour answered "already running" while the switch reported success —
  measured live: the mismatched state costs 42 % of nDCG@10 versus the clean configuration.
  Also fixed on the same path: the model register/deploy/undeploy endpoints 404ed for every
  model in the registry (the path parameter never matched the `/` every model name contains),
  and the name→id lookup could return an ML Commons model *chunk* id, which made deploy fail
  with HTTP 500 and the switch refuse with 409 forever. The RAG evaluation harness's settle
  check also hung indefinitely on corpora past ~2,000 files (approximate distinct-count
  undercounting by one, forever); it now counts exactly.

- **Chat answers no longer leak prompt-internal block vocabulary** (#536). The base system
  rules that explain the `<counted>`, `<overview>`, `<recurrence>`, and `<synthesis>` evidence
  blocks were present on every turn, even when no such block was — so a model could narrate
  "there is no `<recurrence>` block" to a user who was never supposed to see those names.
  Block-specific rules are now included exactly when their block survives into the turn's
  prompt, including the case where the token budget trims a block away mid-assembly.

- **`.env.example` no longer pins new installs away from the native diarization engine.** The
  template still said `ENGINE_DIARIZER_BACKEND=pyannote  # only option in v1` after `native`
  became the coded default, so any `.env` copied from it silently overrode the default engine.

- **`directory_sync` (the periodic LDAP reconciliation/deprovisioning sweep) now has an admin
  settings API and UI panel.** Every sibling scheduled-config subsystem (backup, media mirror, ASR, LLM,
  engine, redaction) already had one; this sweep did not, so `directory_sync.enabled` stayed at
  its coded `False` default in every real deployment unless an operator wrote directly to the
  `system_settings` table. `GET/PUT /api/admin/directory-sync`, `GET .../status`, and
  `POST .../run` (super_admin only) mirror `backup_settings.py`'s pattern, with a new
  "Directory sync" tab under Settings → Authentication (alongside "Group mappings", for the
  same reason: this sweep also reconciles group membership and privilege, not just account
  status).

- **Search documentation named environment variables and embedding models that do not exist.**
  `configuration/environment-variables.md` told operators to set `NEURAL_SEARCH_ENABLED`,
  `OPENSEARCH_ML_COMMONS_ENABLED`, `OPENSEARCH_URL`, `OPENSEARCH_USERNAME`,
  `NEURAL_SEARCH_MODEL_ID` and `NEURAL_SEARCH_BATCH_SIZE` — none of which the backend reads;
  the real names are `OPENSEARCH_NEURAL_SEARCH_ENABLED`, `OPENSEARCH_HOST`/`OPENSEARCH_PORT`,
  `OPENSEARCH_USER` and `OPENSEARCH_NEURAL_MODEL`. `configuration/neural-search-setup.md`
  offered `bge-large-en-v1.5` as one of three selectable models; it is not in any registry and
  the real list is the seven verified models. Both files also sized the embedding model in
  **VRAM** — it runs on CPU inside the OpenSearch JVM and never touches the GPU, so the budget
  is heap. The JVM heap default was documented as 1 GB in three places (`operations/performance-tuning.md`
  contradicted itself in two sections) when `docker-compose.yml` has set 4 GB with
  `bootstrap.memory_lock` since the measured heap work. `user-guide/admin-panel.md` gained the
  `all-MiniLM-L12-v2` row that shipped in the registry without a docs update, and
  `docs-site/README.md` no longer points at the pre-transfer `davidamacey.github.io` URL.
- **`backend/README.md`'s production environment block named five variables the backend does
  not read**: `SECRET_KEY` (it is `JWT_SECRET_KEY`), `MINIO_ENDPOINT`/`MINIO_ACCESS_KEY`/
  `MINIO_SECRET_KEY` (they are `MINIO_HOST`/`MINIO_PORT`/`MINIO_ROOT_USER`/
  `MINIO_ROOT_PASSWORD`) and `OPENSEARCH_URL` (it is `OPENSEARCH_HOST`/`OPENSEARCH_PORT`).
  Following it produced a deployment that silently kept every default, including the default
  JWT secret and `minioadmin`/`minioadmin`. The block now defers to `.env.example`.
- **The v0.3.3 blog post was dated a year early** (`2025-01-13`), placing it below the
  v0.1.0 announcement on the blog index as though 0.3.3 had shipped first; the `v0.3.3` tag
  is dated 2026-01-14. The post's explicit `slug:` means its URL is unchanged.
- **An unreachable Redis made every cached request pay retry sleeps.** The cache service never
  remembered a failed connection — it re-dialled on every call, and each attempt paid redis-py's
  default exponential backoff. So with Redis down, a degraded cache presented as a dead API:
  tag lists, file listings and status summaries each slept through several retries. Now a failed
  attempt opens a 30-second circuit and the client is built with retries disabled, since the
  cooldown is the retry policy. Measured on one request path: 75.2s → 0.16s.
- **The task progress bar was frozen at 50%.** `GET /api/tasks` and `GET /api/tasks/{task_id}`
  synthesized their response from the media file's status instead of reading the `task` table,
  so `progress` was hardcoded to `0.5` for every in-progress file and the Task Status bar never
  moved — making a running transcription indistinguishable from a wedged one. The pipeline had
  been recording real per-stage progress all along. Also fixed in the same response: the task id
  is now the real Celery id (so it can be passed to `POST /api/tasks/system/recover-task/{id}`,
  which previously could only 404), `task_type` reports the actual type instead of always
  `"transcription"`, and a failed file surfaces its real error instead of the literal
  `"Transcription failed"`.
- **Account-lifecycle controls were not enforced on ~100 endpoints.** `get_current_context` —
  the credential entry point for chat, tags, collections, comments, search, file upload and
  org-admin — depended on the credential layer rather than the account-lifecycle gate, so a
  deactivated, expired, unapproved or force-password-change account could still act. That
  included `POST /api/org-admin/gdpr/erase-organization`, an irreversible whole-tenant erasure.
  `endpoints/files/management.py` had the same gap on all 8 of its handlers, including
  `DELETE /api/files/{uuid}/force`.
- `GET /api/admin/stats` reported a hardcoded version `1.0.0` instead of the real build version,
  and its `gpu` field changed type from a list to a dict whenever stats collection failed.
- `POST /api/files/management/cleanup-orphaned` returned a `marked_orphaned` counter that was
  never incremented, so it reported `0` in every deployment. The field is gone and the endpoint
  now describes what it actually does (bulk stuck-file recovery). Real orphan cleanup is
  `POST /api/admin/data-integrity`.
- **`POST /api/files/{uuid}/retry-summary` was broken end-to-end — every valid retry request
  returned 500.** Two stacked bugs: the endpoint passed the file's internal integer primary key
  instead of its UUID into the retry helper, which looks the file up by UUID and always failed
  the lookup; and separately, the retry helper called `asyncio.run()` internally while already
  running inside this endpoint's own async event loop, which always raises
  `RuntimeError: asyncio.run() cannot be called from a running event loop`. No test exercised
  past the "LLM not available" branch, which is why both went unnoticed. Also fixed in the same
  code path: a failed dispatch (e.g. a broker outage) used to destroy the file's previous summary
  before finding out whether a new one could actually be queued — a retry that failed left users
  with no summary at all instead of the one they started with. It now restores the prior summary
  if dispatch fails.
- A SCIM `PATCH` with a bare `{"op": "remove", "path": "members"}` (no value) — the shape Okta
  and Entra send to empty a group — silently did nothing instead of clearing membership.
- Every SCIM-driven audit event (account creation, updates, and deactivation via Entra/Okta
  provisioning) recorded the affected user only by username, never by their stable numeric ID —
  unlike every other administrative audit emitter in the app. This broke "everything done to
  this account" audit-log queries keyed by user ID for any SCIM-managed account.
- The Tasks page could crash rendering a task whose timestamps arrived as ISO strings rather
  than native datetimes.
- A background drift-repair job that keeps speaker profile assignments in sync with OpenSearch
  could report full success ("N updated, 0 errors") while every write silently failed against a
  missing document — a dead exception handler could never observe the real outcome.
- The YouTube download quota could report `-1` remaining (the app's own sentinel for
  "unlimited") for a user who was actually over their hourly or daily limit, once the count
  reached or exceeded it.
- An admin-facing migration progress tracker could silently corrupt its list of failed files
  into an empty object on any progress update recorded before the first failure, breaking the
  admin UI's error list for that migration run until a failure was recorded.
- OpenSearch speaker-embedding writes silently dropped on any real connection blip: the
  transient-error retry checked the write exception against Python's builtin `ConnectionError`,
  which the OpenSearch client's own `ConnectionError` does not subclass, so the retry never
  actually fired.
- Merging two speakers unconditionally reset the surviving speaker's OpenSearch
  `collection_ids` to empty, silently removing it from every collection-scoped voiceprint
  search it belonged to on every merge (Postgres collection membership was unaffected — the
  break was OpenSearch-only and invisible outside collection search).
- Three scheduled Celery beat tasks (database backup, media mirror, and LDAP directory sync)
  committed their "this window is claimed" timestamp *before* dispatching the actual job. A
  broker hiccup at that exact moment silently skipped the whole scheduled run — up to 24 hours
  for a daily backup, or a full day's LDAP deprovisioning sweep — with nothing surfaced to the
  admin UI.
- A batch speaker-migration orchestrator only persisted its list of dispatched Celery batch IDs
  once, after every batch had been queued. A failure partway through the dispatch loop left the
  already-queued batches unrecorded, so the migration could never be marked stopped and its
  "Stop" control could no longer revoke the batches still running in the background.
- The CPU-only (lightweight) transcription path could mark a file as permanently failed and
  notify the user of an error *before* Celery's own automatic retry had a chance to run, on a
  transient MinIO or network error that the task was specifically configured to retry.
- Two concurrently-processing files whose diarization produced the same speaker label for the
  same file (a documented risk under Celery's at-least-once delivery) could crash the whole
  transcription/rediarization task instead of gracefully reusing the already-created speaker
  row, because the fallback path re-attempted an insert without first rolling back the failed
  transaction.
- The legacy (pre-3-stage) transcription task ignored a user's configured diarization source
  (e.g. "off" or "pyannote") when routed through a cloud ASR provider, always defaulting to the
  provider's own diarization regardless of what was configured.
- Three `db_helpers` query functions (`safe_get_by_id`, `get_file_tags`, `get_user_file_stats`)
  caught a database error and returned a fallback value without rolling back the failed
  transaction, leaving every later query on that same session failing with "current transaction
  is aborted" until something further up the call stack happened to roll back.
- A pipeline-timing duration calculation treated an epoch-millisecond value of exactly `0` as
  "marker absent" instead of "a real timestamp of zero," silently dropping the computed
  duration (not reachable with today's always-nonzero timestamps, but a latent correctness gap).
- A benchmark comparison task crashed on a truncated or corrupted snapshot file instead of
  reporting the same graceful error every other failure path in that module uses.
- Two dead OpenSearch helper functions (`bulk_add_speaker_embeddings`, `cleanup_orphaned_
  embeddings`) and one dead Celery-task helper (`get_failed_summary_count`) — all fully tested
  but with zero production callers, one an explicitly-documented unimplemented stub — were
  removed.
- A segment spanning two detected overlap regions was assigned to whichever region happened to
  be processed last, discarding whichever assignment had higher confidence — an
  order-dependent, non-deterministic result for the same input. Overlap-group assignment now
  deterministically keeps the highest-confidence match per segment.
- `speaker_processor.py` carried its own `normalize_speaker_label`, a duplicate of the canonical
  implementation every ASR/diarization provider already normalizes through and strictly less
  correct: no zero-padding for single-digit labels (`"1"` stayed `"SPEAKER_1"`), no recognition
  of provider-specific formats (`"S1"`, `"spk_0"`, `"Guest-1"`, …), and unrecognized text was
  blindly string-prefixed (`"host"` → `"SPEAKER_host"`) instead of hashed into a valid
  `SPEAKER_XX` form. It now delegates to the canonical implementation.
- **Confirming "Unlock Account" in User Management showed a button labeled "Delete."**
  `unlockAccount()`'s confirmation call omitted the confirm-button label, so it fell through to
  `UserManagementTable`'s own default (`common.delete`) — the label every other row action
  (lock, force logout, MFA reset) supplies explicitly. Unlocking clears only a failed-login
  counter and deletes nothing.
- **Logging out mid-request could leak the previous user's protected-media credentials into
  the next session.** `configService`'s protected-media-auth fetch had no way to discard a
  response that resolved after `resetProtectedMediaAuthConfig()` ran on logout — a stale
  response landed in the fresh cache regardless. A generation counter now discards any fetch
  started before the most recent reset.
- **Extracting audio from a large video silently skipped the resumable-upload path.**
  `uploadExtractedAudio()` had no multipart branch, unlike `uploadFile()` — large extracted
  audio always went through the legacy single-request path multipart uploads exist to avoid.
- **GPS coordinates from real camera/phone metadata were garbled.** The ISO 6709 location
  parser split on a regex that didn't treat `-` as a valid non-delimiter character, so a
  real-world string like `+40.6894-074.0447+002.000/` mis-parsed into the wrong latitude and
  longitude.
- **Search result pages 7 and 8 (of 20+) rendered a nonsensical `5 … 6` in the pager.** The
  ellipsis-insertion check compared the raw current page against a threshold instead of the
  actual clamped window start, so it inserted a "gap" marker between two adjacent page numbers.
- **Deselecting the last file in the gallery left the UI stuck in selection mode**, and a
  file removed from the list stayed counted in the selection forever. `toggleFileSelection`
  now derives `isSelecting` from the selection size, and `setFiles()` prunes selections against
  the incoming file list.
- **Cancelling an upload didn't stop its pending auto-retry timer**, which could later
  resurrect an upload the user had explicitly cancelled. `retryUpload()` now checks the
  upload's status before proceeding.
- Two identical-looking calls to reload AI suggestions after a cache-invalidation event
  handled a rejected promise differently — one caught, one not. Both now handle it the same way.
- A zero-denominator video frame rate (`0/0`) produced `Infinity`, which downstream code
  treated as a valid, truthy value. It's now treated as unset.
- Failing to create a new speaker while editing a segment only logged to the console, with no
  on-screen feedback — inconsistent with every other error path in the app.
- `removeUpload()`'s "is this upload still active" check omitted the `preparing` status,
  unlike every other such check in the same file.
- A failed audio extraction leaked its FFmpeg in-memory filesystem handles instead of cleaning
  them up, and a failed metadata read wasn't checked for a non-zero exit code before its output
  was used.
- Extremely large or sub-byte file sizes could render as `"1.2 undefined"` instead of a valid
  unit.
- An AI-suggested tag or collection with a genuine `0` confidence score was silently
  overwritten with the "unknown confidence" default of `0.5`, misrepresenting a real
  low-confidence signal as moderate.
- A failed dynamic import of the toast-notification module in the recording store was an
  unhandled promise rejection, not the "logged to console only" behavior the code's own comment
  claimed.
- `search.ts`'s `setQuery` was the only filter-mutating action that didn't reset the result
  page back to 1, unlike every sibling setter.
- The locale store's `initialize()` had no guard against being called twice, unlike its
  sibling `network.ts` store — a second call leaked a duplicate `languageChanged` listener.
- Concurrent callers of `llmService.getStatus()` with no cached value each fired their own
  request; whichever response arrived last could overwrite a newer cached value with stale
  data. Concurrent calls now share one in-flight request.
- `notifications.ts`'s `getNotifications()` threw a `TypeError` on every call due to a
  temporal-dead-zone bug in how it read the store's current value.
- The AI-summary panel rendered a blank area with no explanation in two reachable states:
  pending with no LLM configured, and failed with no retry available. Both now show an
  explanatory message instead of nothing.
- **The admin-tunable retry ceiling was bypassable through three routes.** It was enforced on
  the two `POST .../retry` endpoints but not on bulk retry, bulk reprocess, or the tasks
  router's direct retry route, so a file past the configured limit could still be resubmitted
  through those. All five entry points now share one ceiling check
  (`system_settings_service.retry_ceiling_message`). Separately, `max_retries=0` — documented
  everywhere as "unlimited retries" — was inverted: `retry_count < 0` is never true, so setting
  it actually blocked every retry immediately.
- **SSRF: two outbound fetches driven by untrusted input skipped the existing SSRF guard.**
  The LLM context-window probe dialed an admin-entered endpoint directly with `requests`/
  `aiohttp`, and the yt-dlp media importer fetched a thumbnail URL that comes from the
  extractor's metadata for the submitted page, not the page URL itself — both bypassed the
  `resolve_pinned_target`/pinned-session pattern already used for the primary URL. Both now go
  through it, refusing private/link-local targets before any request is made.
- A transient storage hiccup during upload completion could delete a just-uploaded file's
  database row and tell the user their upload failed, while the bytes sat safely in the bucket.
  The storage-existence check folded every failure (MinIO restart, network blip) into the same
  result a genuinely absent object returns. Only a confirmed absent object now returns that
  result; any other storage error returns a 503 and leaves the row `PENDING` for the existing
  idempotent retry. The content-hash dedup fingerprinting path had the identical bug. Separately,
  the background orphan-upload sweeper could delete an upload that was still genuinely in flight
  if a storage outage outlasted one 15-minute sweep window — it now confirms the object is truly
  absent before deleting anything.
- A scheduled OpenSearch cleanup sweep (running four times daily) could wipe an entire index if
  its Postgres reference query ever returned empty, treating "no valid IDs found" as "every
  document is an orphan," with no floor or ratio guard — the same failure shape behind this
  project's June 2026 data-loss incident. This sweep and four sibling scheduled sweeps now
  verify before deleting instead of deleting first.
- **Recordings over one hour displayed the wrong duration** (e.g. "125:00" instead of "2:05:00"
  for a 7500-second file) on gallery cards and other duration-derived views. The formatting
  helper never carried minutes into hours; a second, millisecond-precision copy of the same
  logic had the identical bug.
- **The browser's microphone indicator stayed lit after clicking "Stop Recording."** Hardware
  cleanup (mic tracks, `AudioContext`, the level-meter loop) was only reachable from the
  explicit "clear" action or a start-time error path, not from a normal stop.
- **Loading more results inside the in-transcript search modal could either spin forever or
  silently give up after one hiccup.** It now retries with the same jittered backoff the upload
  path already uses, and shows an error only once retries are exhausted.
- A FastAPI validation error's structured detail rendered as a generic, unhelpful message
  everywhere in the app — the shared error-message helper (206 call sites) silently dropped the
  422 array-detail shape FastAPI returns for validation failures.
- The client-side upload size limit could silently disagree with what the admin actually
  configured on the server; it now reads the value the backend exposes on
  `GET /api/system/capabilities` and no longer falls open to "unbounded" while that value hasn't
  loaded yet.
- Search-term highlighting inside the transcript, summary, and topics panels was illegible in
  dark mode — three components each defined their own conflicting highlight style with no
  dark-mode variant at all.
- A modal opened from within another modal, or on a narrow/mobile viewport, could render behind
  it instead of on top. No shared z-index scale existed; one is now the single source of truth.
- **Deleting a user account failed with a 500 for any account that had ever had a file
  transcribed** — effectively every real account. Speakers were bulk-deleted before the
  transcript segments referencing them, and that foreign key has no cascade, so the delete
  always failed with a constraint violation the generic exception handler reported as an
  unhelpful, unnamed error.
- A media download could hang for up to 15 minutes waiting on a server-sent-events stream that
  would never publish. The per-file "prepare in progress" guard was set before dispatching the
  prepare task, but nothing released it on completion.
- The admin audit log for auth-configuration changes could throw when the change's author was a
  since-deleted user — the ORM model still declared the author column non-nullable after a
  migration made it nullable in the database.
- Three `db_helpers`-adjacent chat query functions held a Postgres session open while waiting on
  OpenSearch or an LLM response (session-open wall time 1473–1672ms → 255–520ms; idle-in-
  transaction time 355–400ms → 0–5ms) — the same session-hold pattern that had already wedged
  the dev database twice in one day by queuing a migration behind an idle-in-transaction
  session.
- **Two unquoted `.env.example` values broke bash on a fresh install.**
  `OIDC_SCOPES=openid email profile` (unquoted spaces made every `opentr.sh` invocation try to
  run `email` as a shell command, printing `.env: line NNN: email: command not found`) and
  `LDAP_USER_SEARCH_FILTER=(sAMAccountName={username})` (unquoted parentheses are bash array
  syntax, silently turning the value into a one-element array instead of a string). Both are now
  quoted.

#### Search by tag never worked (PR #381)

Transcript indexing read `media_file.tags` and `media_file.collections`, but the model declares `file_tags` and `collection_memberships` — so both `hasattr` guards were permanently false and **every transcript was indexed with an empty tag array and no collection ids**. A manual reindex read the same data correctly, which is why the gap stayed invisible. Indexing now reads the association rows, and every tag mutation enqueues a targeted refresh so filtering by a tag and searching for it agree.

Five further defects this work surfaced, all predating it: `list_tags` dropped a tag entirely when its only file was inaccessible (rather than showing it with usage 0); both tag read endpoints swallowed query errors and returned an empty list with a 200, rendering a broken query as an empty library; seeded default tags were created without a normalized name, leaving the four most common tags in every install invisible to normalized-exact resolution; the bulk rail admitted any non-null permission, so viewer access to a shared collection was enough to mutate its files; and the bulk rail's per-file handler continued without rolling back, so one file's database error aborted the transaction and every later file failed.

Redis pattern deletes now use `SCAN` rather than `KEYS`, which is O(keyspace) *and* blocks the instance that also carries the Celery broker.

#### AI Chat with RAG over your transcripts (issue #52)

- **Chat is a first-class page** alongside Search and Speakers. Ask questions across your recordings and get answers grounded in what was actually said, streamed token by token, with numbered citations that deep-link to the exact timestamp in the player (`/files/{uuid}?t=`).
- **Retrieval pipeline**: conversational query rewriting (expands "what about her?" into a standalone query) → hybrid BM25 + vector search over speaker-turn transcript chunks with RRF fusion → CPU cross-encoder reranking → round-robin diversity sampling so one long recording cannot crowd out the rest of a multi-file selection → short-lived retrieval cache. Every stage is an admin-tunable, DB-backed setting applied on the next message — **no new `.env` vars**.
- **Ask about one person**: a **Speakers** scope filter that is exact rather than approximate — because transcripts are indexed as speaker turns, selecting a speaker retrieves only their own words, so "what did Dana commit to?" can never be answered from someone else's sentence *about* Dana. Speakers are an axis orthogonal to recordings/collections/tags (use together, or alone for "everything Dana said, anywhere"), and the model is told about the filter so it reports a person as out of scope rather than claiming they were never discussed.
- **ChatGPT/Open WebUI interaction parity**: edit a question and re-answer from that point (later turns superseded, not deleted), regenerate, stop mid-stream, per-message and per-code-block copy, message timestamps, conversation export (Markdown or JSON with sources as deep links), archive/restore, date-grouped searchable history, per-conversation model switching with a smaller-context warning, token-usage panel, and keyboard shortcuts (`Cmd/Ctrl+Shift+O`, `Cmd/Ctrl+/`, `Escape` to stop).
- **Scope by recordings, collections, or tags** — or leave it as "All transcripts". Collections and tags resolve to files at query time, so a recording added to a collection later is automatically in scope for existing conversations. The picker estimates context-window usage before you commit. The gallery gains a **"Chat with N"** bulk action that hands the selection straight to a scoped conversation.
- **Optional transcript context**: any conversation can turn retrieval off and act as a plain assistant, with an unmistakable *Context off* chip so an ungrounded answer never looks like a grounded one. Four-layer system prompt (immutable base rules → per-user default from Settings → Chat → project → per-conversation) where every layer appends and none can replace the base rules.
- **Redaction is honoured before the LLM**: the OpenSearch chunk index stores transcript text unredacted (correct for searching your own words), so retrieved excerpts are re-masked with full categories whenever the owner's or an admin-forced `redact_before_llm` policy applies — and masking **fails closed**, withholding a passage it cannot mask rather than sending it raw. Stored answers and citation snippets keep that masking.
- **Prompt-injection hardening**: excerpts are delimited, the base rules state that excerpt content is data and never instructions, closing-tag sequences in transcript text are defused, and the prompt is assembled by concatenation only — never a format string over untrusted text.
- **Abuse controls & audit**: 20/min per-IP, a configurable per-user hourly ceiling, and a concurrent-stream cap, all failing open on a Redis outage. Chat events (`chat.conversation.create/delete`, `chat.message.send`) join the audit trail with metadata only — **never message content**.
- **Projects** (issue #360, migration `v376`): group conversations by client, recurring meeting or case. A project pins a **default transcript scope** every chat inside it inherits — so a project pinned to a client's collection searches that client's recordings without re-picking context — and a **project-level instruction layer** carrying standing background. Deleting a project **keeps its conversations** (`ON DELETE SET NULL`); they become ungrouped. `chat_conversation.project_id` is nullable, so every existing conversation is unaffected.
- **Per-conversation answer length and focus** (issue #359): `max_tokens` and `top_p` alongside the existing creativity and model controls, behind an *Advanced* disclosure. The reply budget is resolved **before** the prompt is built, since prompt assembly reserves context for the answer; it is clamped to the model's window and any plan cap rather than failing the request. `top_p` is omitted entirely when unset, because some models reject sampling parameters outright.
- **Per-user RAG preferences**: users can lower *Excerpts per answer* and turn *Rerank excerpts* off for their own chats. Both are **ceilings, never overrides** — applied after the tenant limit so a preference can only tighten what the administrator allows. Reranking is one-way: it can be switched off, never on when the admin has it off.
- **Mock LLM provider for development and testing**: `./opentr.sh start dev --with-mock-llm` runs an OpenAI-compatible server on the app network so chat and AI features work without a GPU, an API key, or an internet connection. Scenario models (`mock-echo` returns the prompt it was given, `mock-error`, `mock-empty`, `mock-slow`) drive the app's real error paths, and the pytest fixtures fall back to a subprocess so CI needs no setup. `./opentr.sh start dev --with-llm-test` is its GPU-backed sibling — a real, lightweight model (vLLM by default, an Ollama profile as an alternative) on an isolated GPU, for testing chat against genuine model output.
- **LLM streaming** is new across the board: `LLMService.chat_completion_stream()` with parsers for OpenAI-style SSE, Anthropic events, and Ollama NDJSON, plus stop-generation, a first-token watchdog, and token accounting (estimated where a provider does not report usage).
- **Collapsible reasoning/thinking display**, collapsed by default (Open WebUI-style), for
  providers that stream their reasoning separately from the final answer — vLLM/OpenRouter
  `reasoning_content`/`reasoning`, Anthropic extended-thinking `thinking_delta` blocks, and
  Ollama's `message.thinking`. Providers with no dedicated reasoning field are handled by an
  incremental `<think>...</think>` extractor that correctly reassembles a tag split across
  stream chunks, so the answer never leaks unparsed thinking text.
- **Optional retention**: `chat.retention_days` (default 0 = keep forever) with a daily beat sweep. Conversations join GDPR erasure in both the account and org-member paths.

#### Amazon Bedrock provider

- **New LLM provider: Amazon Bedrock**, via the unified **Converse / ConverseStream** API — one integration that reaches Claude, Nova, Llama and Mistral, rather than a per-vendor adapter. Set `BEDROCK_REGION` and `BEDROCK_MODEL_NAME`; there is deliberately **no API-key setting**, because boto3 resolves credentials through the standard AWS chain (instance role, task role, profile, environment), so an EC2/ECS/EKS deployment provisions no secret at all.
- **Cross-region inference profiles** are handled for you: a bare foundation-model ID is prefixed with the geography derived from your region (`us.`, `eu.`, `apac.`), which lets AWS route around a saturated home region. An explicitly prefixed ID or a full inference-profile ARN is used verbatim, so you can pin an exact profile (for example one carrying cost-allocation tags).
- **Tenant attribution**: each request carries `requestMetadata`, so Bedrock's own invocation logs can be reconciled against the usage records below rather than merely trusted.
- Streaming, cancellation and error handling match every other provider. Bedrock reports throttling and server faults as *members of the event stream* rather than as raised exceptions — unhandled, those look like a silently truncated answer — so each is surfaced as a normal error.

#### Usage tracking (all editions)

- **New: see what you are using.** `GET /usage/me` returns totals and a per-model breakdown over a trailing window; `GET /usage/me/daily` returns the daily series behind a chart. This is a **core, open-source** feature — anyone paying an LLM bill has the same question a hosted tenant does.
- One `usage_event` per assistant message, keyed on the message UUID so a retry cannot double-count. Usage is stored in **tokens, not currency** (provider-neutral, so a vendor price change does not invalidate stored history), and cost is derived at read time.
- **Costs are labelled estimates, and unpriced is not free.** A model with no known rate reports tokens only and sets `cost_incomplete`, because a confident `$0.00` is a worse answer than an honest blank. Local runtimes (Ollama, vLLM) are reported as explicitly free — a distinct state. Amazon Bedrock is deliberately unpriced: it is AWS-operated with its own rate card, and pricing it from Anthropic's published rates would be confidently wrong.
- **Prompt-cache tokens are tracked and priced separately** from ordinary input tokens throughout. Cache reads bill far below the uncached input rate and cache writes above it, so folding either into the input count would misprice every cache-enabled deployment.

#### Per-tenant chat limits (cloud-edition seam)

- Two new resolvers on `core.tenant_limits` — chat ceilings (messages/hour, concurrent streams, output tokens, retrieved chunks) and a model allowlist. Both default to community no-ops, so **the self-hosted edition is unchanged**: no limits, no model restriction.
- A tenant limit can only ever **tighten** an operator's setting, never widen it. The model allowlist is enforced server-side, because the per-conversation model comes from a user-supplied setting.
- New `chat.ungrounded` capability gates the *"use my transcripts: off"* toggle. Enabled everywhere by default — it has legitimate uses — and when disabled it **degrades to a grounded answer rather than rejecting the request**.
- Migration `v375`; new capability key `chat.rag` (community default: on); 141 new i18n keys across all 12 locales.

#### Unified in-app search foundation (PR #282)

- **One search primitive, one behaviour, everywhere.** A new shared search bar component
  (counter, prev/next, two-phase loading spinner, i18n labels) and shared fuzzy-match utilities
  (fuse.js-backed, diacritic/case folding) replace ad hoc find-in-page logic duplicated across
  the transcript viewer and summary panel.
- **The transcript find bar now sees matches beyond the loaded page.** It instantly highlights
  the currently-loaded window, then resolves a debounced, file-scoped `GET /search/count` (a
  lightweight `size=0` OpenSearch query, ~20ms vs ~85ms for a full search) to show an `N of M+`
  indicator and drive progressive load-more when matches exist outside what's rendered. The
  summary panel's find bar is a thin wrapper (the whole summary is already in memory, so its
  find stays complete).
- **macOS-style search over Settings**: a search box above the sidebar tabs replaces the grouped
  nav with ranked, highlighted results as you type; selecting one jumps to the section and
  flashes the matched control. Built from the i18n key tree, so it works in all supported
  locales, respects capability/edition gating, and required no edits to any settings panel.

#### Open-core cloud seams & strict edition separation (PR #250)

- **Vendor-clean extension seams**: the commercial managed edition now layers onto generic, open extension points — a pluggable external token-verifier registry with JIT provisioning onto generic `external_id`/`external_org_id` columns, transcription pipeline hooks (quota reservation before dispatch, usage metering on completion — no-ops in community), a capabilities/entitlements resolver, per-tenant retention/upload-limit resolvers, and a frontend `$lib/cloud` seam whose community version is an inert stub. **No vendor noun appears anywhere in the open-source backend or frontend source** — enforced by a `seam-guard` CI gate (grep over `backend/app` + `frontend/src`) and an import-linter contract. The paid UI (hosted-auth wrapper, billing/usage/team panels, quota stores, cloud i18n packs) lives in the commercial repo and is overlaid at cloud-image build time only.
- **Multi-tenant isolation (inert in community)**: nullable `organization_id` scoping across media, collections, speakers, and search planes with membership-mirror authorization (`resolve_org_context`/`require_org_admin`), default-deny tenant gating threaded through every read surface — gallery, detail, search, subtitles/segments/waveform, stream/download URLs, analytics, comments, tags, topics, summaries — plus org-filtered speaker/voiceprint kNN and cross-org share blocking. Personal scope (`organization_id IS NULL`) behaves exactly as before; the community edition is unaffected.
- **GDPR erasure & abuse takedown (edition-neutral)**: real Art. 17 erasure cascading object storage, relational rows, and OpenSearch voiceprint (biometric) docs — org-scoped for org admins, account-wide only for the data subject or platform super-admins, with legal-hold files preserved (Art. 17(3)(e)) and the acting admin audited; admin quarantine/legal-hold with exclusion from every read surface (list, detail, search, autocomplete, collections) and release restoring the file's recorded prior status.
- **Takedown owner notice — DMCA §512(g) (issue #262)**: quarantining a file now sends its OWNER a persistent in-app notification (new WebSocket types `file_takedown` / `file_takedown_released`, 12-locale i18n) carrying the file title/filename, the admin-recorded reason, and counter-notice instructions pointing at the deployment's `ABUSE_CONTACT_EMAIL` (file UUID included for the counter-notice reference); releasing sends an access-restored notice with a working file link. The acting admin's identity is never disclosed, the file itself stays hidden (404) while quarantined, and a notification failure never blocks the takedown or release. Documented in `docs/abuse-and-takedown.md`.
- **Usage events spine**: an idempotent `usage_event` table + `record_event` service for metering/product analytics (empty in community).
- **JIT provisioning hardening**: linking an external identity to an existing account by email match requires the IdP to assert the address verified (fail-closed `email_verified` on `ExternalIdentity`); `super_admin` accounts are never JIT-linked by email; external IdPs grant at most `admin` and never demote.
- **Tenant/privacy hardening follow-ups (issue #262, migration v372)**: audit events now carry a nullable `organization_id` stamped at write time where the writer has tenant context (takedown/release, GDPR erasures, unredacted-view, prompt share/clone), and the org-admin audit read scopes on it — org-stamped events (including `user_id`-NULL failed logins) plus legacy un-stamped events attributed via member ids; other orgs' stamped events are never visible. Background imports capture the org at CREATION time instead of guessing from memberships: `watch_source.organization_id` (backfilled by v372) stamps every watch import, and playlist/URL placeholders receive the originating request's org through task kwargs (`resolve_owner_org_id` demoted to a documented last-resort for storage recovery). Remaining collection sub-surfaces (get/update/delete, share list/create/update/revoke, collection-media add/remove/list) are tenant-gated via `ctx.org_id`; group-targeted shares of an org collection now require every group member to belong to that org; org-context media adds reject cross-scope files. `SpeakerProfile` rows created via the API inherit the request's (or the speaker's) org. Collection member counts and the paginated collection-media list exclude quarantined files for non-admins. User-triggered re-diarization fires the before-dispatch access seam with a zero-hours reservation so a suspended/canceled cloud org can no longer burn GPU (402; community no-op, `CLOUD_SEAM_VERSION` unchanged).
- **Speaker-cluster tenant scope (issue #262, migration v373)**: cross-video speaker clusters are now tenant-scoped like the rest of the speaker plane. `speaker_cluster.organization_id` (NULL = personal) is stamped at creation from the member speakers' file org and mirrored onto the OpenSearch centroid doc, so org files join org clusters and personal files join personal clusters — previously org-file speakers could never join ANY cluster (isolation-safe but degraded to per-speaker singletons). `batch_recluster` now partitions the Phase-2 similarity graph per tenant scope, so a member's org and personal recordings of the same voice are never merged into one cluster. The one-off tenant backfill stamps existing cluster rows + docs from their member speakers' file orgs (all-same-org rule; legacy mixed-scope clusters stay NULL, are counted in the summary, and dissolve into per-scope clusters on the next re-cluster), replacing the earlier strip-all-org cluster repair. Community edition: org is NULL everywhere, one partition, no org field on any doc — behavior unchanged.

#### Authentication & identity (issues #353, #354, #355; migrations `v377`–`v383`)

- **Generic OpenID Connect — any conforming provider, not one vendor (issue #353)**: endpoints are
  resolved from the provider's `.well-known/openid-configuration` when a **Discovery URL** is set,
  and only fall back to the realm URL template (`<server>/realms/<realm>/protocol/openid-connect/…`)
  when it is not. That template is one product's URL shape, and it was the *only* code path, so
  Authentik, Authelia, Okta, Entra ID, Auth0 and Zitadel were all handed a 404 on the login
  redirect. Discovery documents and JWKS are TTL-cached for 15 minutes (the JWKS was previously
  refetched on **every** token validation), a document missing required endpoints is not cached so
  a broken configuration is not pinned for the whole TTL, and a discovery failure degrades to the
  realm URLs rather than taking a working deployment down. The **Roles Claim** is a configurable
  dotted path (`realm_access.roles` by default, `groups` for Authentik/Okta, `roles` for Entra ID)
  and falls back to the userinfo endpoint when the claim is absent from the token. The internal-URL
  swap applies to discovered endpoints too.
- **The OIDC surface is renamed `oidc_*`, and `KEYCLOAK_*` keeps working forever
  (`v379`, `v380`)**: configuration keys, Pydantic schema, service, admin-panel tab, i18n across
  all 12 locales, and the routes (`/api/auth/oidc/login`, `/api/auth/oidc/callback`) are all
  provider-neutral. **No identity provider needs reconfiguring** — the registered redirect URI
  points at the SPA's `/login` page, never at the backend routes. Stored database configuration is
  renamed by `v379` carrying the ciphertext across unchanged (no decrypt/re-encrypt), and `v380`
  renames `user.keycloak_id` → `user.oidc_subject` (named for what it is: a `sub` is unique per
  *issuer*, not globally), `keycloak_refresh_token` → `oidc_refresh_token`, and the `auth_type`
  value `keycloak` → `oidc`. `KEYCLOAK_*` environment variables are translated onto the canonical
  `OIDC_*` names before settings are built — an input adapter, not a second implementation — with
  the legacy spelling winning when both are set and a single deprecation line at startup. A unit
  test fails the build if the retired noun appears under `backend/app/` outside a three-entry
  allow-list, each carrying a written reason. `docs/KEYCLOAK_SETUP.md` → `docs/OIDC_SETUP.md`
  (the old path is a redirect stub), and `docs-site/docs/authentication/keycloak.md` →
  `oidc.md` likewise.
- **OIDC provider presets**: a "Provider preset" dropdown (Keycloak, Authentik, Entra ID, Okta,
  Google Workspace, Generic) at the top of the OIDC settings panel fills the roles claim,
  scopes, and (where applicable) discovery URL to the known shape for that provider — addressing
  the most common silent-failure class (wrong claim path → login succeeds → groups/roles come
  back empty → nobody notices until permissions are wrong). Authentik, Entra and Okta presets
  surface their known caveats (Authentik's hardcoded `email_verified: false`, Entra's
  GUID-shaped groups claim, Okta's opt-in groups claim) at configuration time. OIDC Test
  Connection now also reads the provider's discovery document `claims_supported` and reports
  whether the configured roles-claim path is advertised (yes/no/unknown), rendered as a claims
  panel in the settings UI.
- **Guided first-run setup wizard (#28)**: shown once to the bootstrap `super_admin`, surfacing
  the three settings a first-time operator actually needs (password change, SSO/LDAP setup, and
  the MFA-required/login-banner/approval-on-signup security defaults) instead of leaving them to
  discover dozens of auth-related env vars and several admin tabs unassisted. It presents
  existing settings screens rather than duplicating them.
- **The identity-source model (issue #354)** — `local_enabled`, `allow_registration`, per-user
  `auth_type` + `allow_local_fallback`, and `pki_allow_password_fallback` as a deployment ceiling
  over the per-user flag. Previously `/token` always accepted a local password, so an
  LDAP- or OIDC-owned deployment could not actually turn local authentication off; the intended
  auth method was advisory. The API also refuses the incoherent combination
  (`allow_registration` on while `local_enabled` is off — self-registration mints local-password
  accounts that could never sign in), and re-checks the *resulting* state so it cannot be
  assembled one save at a time. **An active `super_admin` with a password path is exempt**: auth
  configuration is super_admin-gated, so without the exemption a deployment that disabled local
  login while its IdP was misconfigured would have no way back in.
- **Admission control — "does this deployment want you", separately from "are you who you say"**:
  `oidc_allowed_groups` / `oidc_blocked_groups` evaluated against the roles claim (semicolon-
  delimited, because a directory group value is a DN and contains commas; blocked is evaluated
  first and means *denied* — both are config keys, no migration), and `require_account_approval`
  (`v381`), which lands a newly provisioned account — self-registered **or** JIT-provisioned by
  any external IdP — in a `pending` state with an admin queue at `GET`/`POST
  /api/admin/user-approvals`. An empty allow-list admits everyone, so upgrading changes nothing
  until an operator sets one. Refusals return the same generic 401 an unusable token gets, and
  are audited.
- **IdP group mapping (`v378`)**: a `group_mapping` row binds one directory claim value —
  an LDAP group DN or an OIDC role/group name — to an in-app `UserGroup`, to a role grant, or to
  both. Both directory paths already carried the caller's full group list and discarded everything
  but a single "is this an admin" bit. Applied at login for LDAP **and** OIDC, and on the periodic
  LDAP sweep, through **one** implementation. `grants_role` is capped at `admin` in the wire
  contract, in the service, and by a database CHECK constraint — **`super_admin` is unreachable
  from any identity provider**, and a `super_admin` is never demoted by reconciliation either.
  `user_group_member.source` marks directory-derived membership, so reconciliation removes only
  what it added and a hand-added membership is never touched; the column defaults to `manual`, so
  the default *is* the backfill. Super_admin API at `/api/admin/group-mappings`, with an admin
  panel (Settings → Authentication → **Group mappings**, LDAP/OIDC sources — `proxy`-sourced
  mappings are still API-only) and a dry-run `POST /test` that resolves a claim list (or a real
  LDAP account) and reports matched vs unmatched claims without writing anything.
- **Trusted-header (reverse-proxy) authentication (`auth_type='proxy'`)**: a front-line
  authenticating proxy (oauth2-proxy, Authelia, Cloudflare Access) can assert an already-verified
  identity in a header instead of the user presenting credentials to OpenTranscribe directly. One
  shared trust module (`header_trust.py`, also used by PKI's header mode) decides whether to
  believe the assertion: the **immediate socket peer**, never `X-Forwarded-For`, must be in a
  configured CIDR allowlist, and an empty allowlist refuses every assertion rather than trusting
  the network. An optional shared secret is compared in constant time, the role header is capped
  at `admin` (never `super_admin`), and every refusal — including from an untrusted peer — is
  audited. Settings → Authentication → **Trusted Header** configures it (previously API/`.env`
  only).
- **PKI trusted-proxy allowlist and header names are now genuinely DB-backed**: the Settings UI's
  PKI panel has had "Trusted Proxies" and header-name fields since PKI shipped, but
  `pki_authenticate()` only ever consulted a module-level list parsed from `.env` at process
  start — a Settings UI save silently did nothing. `DynamicAuthSettings` gained the missing
  `pki_trusted_proxies` / `pki_cert_header` / `pki_cert_dn_header` properties (the same DB > env
  > default layering every other PKI field already had), so narrowing or widening the allowlist
  through the UI now takes effect immediately, matching trusted-header auth's equivalent
  `ProxyConfig.from_db` resolution.
- **SAML 2.0 service-provider support (`auth_type='saml'`, `v383`)**: a fourth external identity
  source (issue #35) via python3-saml — SP metadata at `GET /saml/metadata`, SP-initiated login
  at `GET /saml/login`, and the IdP's own POST/redirect callback targets (`/saml/acs`, `/saml/sls`).
  Signature verification is python3-saml's, never hand-rolled. Reuses the same admission control,
  approval-state, account-linking and session machinery already built for OIDC — SAML's
  `email_verified` is always treated as unasserted (no standard SAML claim for it), so an
  email-match account link is refused unconditionally rather than being a togglable setting. IdP
  group mapping and SP-initiated logout notifying the IdP are deliberately out of scope for this
  release. Configurable end-to-end at Settings → Authentication → **SAML 2.0** (SP identity, SP
  certificate/key, IdP identity, signing posture, attribute mapping, group admission) — previously
  API/`.env` only.
- **SCIM 2.0 provisioning (`/scim/v2`, RFC 7643/7644, `v382`)**: mounted at root rather than under
  `/api` because RFC 7644 §3.1 fixes the base path and every connector appends `/Users`/`/Groups`
  to it. Bearer-token authenticated against a hashed, revocable token a super_admin issues at
  Settings → Users → SCIM Tokens (`/api/admin/scim-tokens`). Every write goes through the same
  services the admin UI and directory sync already use — no SCIM call ever writes a role, and
  `super_admin` is untouchable through it; `DELETE` and `active: false` both disable the account
  and revoke its sessions rather than deleting the row, matching an IdP dropping someone from
  scope rather than actually removing them. Filtering supports exactly
  `<attribute> eq "<value>"` on the documented attributes; anything else is a clean
  `400 invalidFilter`. Not rate-limited (a 256-bit token bursts hundreds of requests from a small
  IdP egress pool by design).
- **Directory sync and deprovisioning (LDAP)**: there was previously **no deprovisioning at all**.
  Sync ran only at login and only upward, so an account deleted or disabled in Active Directory
  kept a live row forever — and because refresh tokens rotate on every use, an actively-used
  session survived the user's termination indefinitely. A beat-driven pass now probes every active
  LDAP account, reconciles groups and role for the ones still present, and disables **and revokes
  the sessions of** the ones that are provably gone. Fail closed on *ambiguity*, not on error:
  "the directory says gone" acts, "I could not ask the directory" aborts the pass. `super_admin`
  and `local` accounts are never touched, it disables rather than deletes, and
  `directory_sync.max_disables_per_run` bounds the blast radius — a directory answering "gone" for
  everyone (wrong search base, wrong group DN) is indistinguishable from mass offboarding.
  Defaults are deliberately timid (`enabled=false`, `dry_run=true`), so an operator opts in twice.
  Six DB-backed `SystemSettings` rows, no new environment variables; **no endpoint and no admin
  panel yet**.
- **Admin invitations**: an admin names an address plus the target `role` and `auth_type`; the
  invitee proves control of the address and chooses their own credential, or is handed to the IdP
  for an external `auth_type`. This closes a real gap — disabling self-registration was only half
  a feature, because `POST /api/admin/users` could not set `auth_type`, so every admin-created
  account was `local` and could not authenticate at all on a deployment where local passwords are
  off. Tokens are SHA-256 hashed at rest, single-use and expiring, and every rejection (unknown,
  expired, revoked, already used, address already registered) returns one identical message.
  Admin-created accounts can now set `auth_type` too, omitting the password field entirely for an
  external type.
- **Email verification**: `require_email_verification` was a declared auth-config key, rendered as
  a switch, stored on save, and **read by nothing**. It now gates local password login (only —
  an LDAP/OIDC/PKI address is asserted by the provider, and blocking those logins would
  second-guess the IdP), with 24-hour tokens rate-limited to 3 issues per hour and
  `/auth/verify-email` + `/auth/verify-email/resend` endpoints.
- **Account lifecycle enforcement**: `must_change_password` and `account_expires_at` were both
  written and never read — the admin "force change on next login" flag let the user sign in with
  the admin-chosen password and never prompted, and a time-boxed contractor account stayed usable
  forever. Both are enforced at the one dependency every user-facing route passes through, with
  machine-readable `detail.code` values (`password_change_required`, `account_expired`,
  `banner_acknowledgment_required`, `account_pending_approval`, `account_rejected`) so clients
  branch on a contract rather than on English prose. Password expiry (`password_max_age_days`,
  FedRAMP IA-5(1)) now feeds the same flag rather than inventing a second mechanism; an account
  with no recorded `password_changed_at` is warned about rather than force-changed, because
  nothing stamped that column on older accounts and forcing all of them would be a self-inflicted
  outage.
- **The login banner is enforced, not merely displayed (FedRAMP AC-8)**: `banner_acknowledged_at`
  was written by the acknowledgment endpoint and read by nothing; the SPA approximated the control
  with a `sessionStorage` flag that clears per tab, is trivially removed, and never reaches the
  server. The consent AC-8 requires was therefore never a precondition for anything. It is now a
  server-side gate — and **an acknowledgment expires when the banner text changes**, compared
  against that config row's `updated_at`, because someone who accepted one classification notice
  has not accepted a later, stricter one.
- **Session controls that actually apply (`v377`)**: idle timeout, absolute timeout and the
  concurrent-session limit + policy were read from `.env` while the admin UI wrote the database,
  so the Session tab was inert. All three are DB-backed now and take effect without a restart. The
  panel also offered `oldest`/`newest`/`all` for the concurrency policy, none of which the backend
  compares against, so the AC-10 limit silently enforced nothing whichever option was chosen; the
  vocabulary is now `terminate_oldest`/`reject` on both sides, and hitting the cap is audited
  either way. `absolute_expires_at` is carried forward through rotation and never recomputed — it
  is the only thing that caps a client that refreshes forever. Both timeout columns are nullable
  and un-backfilled, so upgrading does not sign everyone out a second time. Users see and revoke
  their own sessions in Settings → Profile; admins can list and revoke another account's.
- **One session store, not two.** `auth/session.py` carried a Redis `SessionManager` implementing
  the timeout half with **zero call sites**. It was deleted rather than wired up: two owners would
  enforce against different session sets the moment Redis and Postgres diverged, and issue #324
  already established that Redis is a cache here, not the system of record. A session is a
  `refresh_token` row.
- **Transactional auth email through the deployment's real mail configuration**: password resets,
  invitations and verification links are delivered by a designated `EmailNotificationConfig` row
  (super_admin; `PUT /api/admin/auth-config/email/designation`), falling back to the `SMTP_*`
  environment transport when no row is designated. A designation naming a missing or disabled
  configuration is rejected at **write** time, and deleting or disabling the designated row is
  refused — the read path degrades quietly enough that a bad designation would surface only as
  undelivered password resets.
- **Auth-config audit is visible in the product**: `auth_config_audit.changed_by` is a NOT NULL
  foreign key that was never serialised, so the answer to "who turned MFA off / changed the LDAP
  bind password" sat in Postgres and was invisible. Settings → Authentication → **Audit** now
  shows configuration changes with the account that made each one.
- **Three privilege tiers, with a stated rule.** *Anything that changes how the deployment runs,
  or stores infrastructure credentials, is `super_admin`; anything that manages users and their
  content is `admin`.* Creating another `super_admin` is now a UI action (Settings → Users →
  Role) rather than something reachable only through direct API access, it is audited, and the
  last remaining `super_admin` cannot be demoted or deleted. A unit test walks the live dependency
  tree and fails if a new route lands at the wrong tier or is accidentally public.
- **Admin user management** gained lock/unlock (unlock is now the true inverse of lock: it clears
  **both** the deactivation and any failed-login lockout), force-logout, MFA reset, per-account
  session listing, and an `auth_type` column.

#### Backend observability & monitoring

- **Prometheus metrics**: new root-mounted `/metrics` endpoint (internal-network only; denied by nginx) exposing request-duration histograms by route template/method/status, request counters, in-flight gauge, **per-request DB-query-count histograms** (`db_queries_per_request` — surfaces N+1/duplicate queries per endpoint), DB query latency, cache hit/miss counters, priority-aware Celery queue-depth gauges, and product counters (`user_signups_total` by auth method, `files_uploaded_total` by source). No user IDs or raw paths in labels (cardinality-safe).
- **Structured access logs**: every request emits one access-log line carrying `user_id`, `org_id`, `request_id`, route template, status, `duration_ms`, and `db_query_count` — human-readable in `LOG_FORMAT=text` (default), single-line JSON (Loki/CloudWatch-ready) in `LOG_FORMAT=json`. Slow SQL statements (> `SLOW_QUERY_MS`, default 500 ms) log a parameter-free WARNING with the request ID.
- **Request-ID propagation into Celery**: tasks dispatched during a request now carry its `X-Request-ID`, so API requests and their background work correlate in logs; worker logging is configured via Celery's `setup_logging` signal (JSON-capable like the API).
- **Readiness probe** `GET /health/ready`: probes PostgreSQL/Redis (critical → 503) and OpenSearch/MinIO (reported, non-critical) for load balancers and orchestrators; `/health` is unchanged.
- **Optional Prometheus + Grafana overlay**: `./opentr.sh start dev --with-monitoring` starts Prometheus (:5186) and Grafana (:5185) with a provisioned datasource pair (Prometheus + read-only PostgreSQL) and two prebuilt dashboards — an ops dashboard (latency p50/p95/p99 by route, RPS, 5xx rate, DB queries/request, cache hit ratio, queue depth) and a product/usage dashboard (signups, uploads, DAU/WAU, transcription minutes). Fully optional; nothing changes when the flag is absent. Docs: `docs-site/docs/operations/monitoring.md`.

#### Fresh / isolated deployments & data-safety guardrails

- **`./opentr.sh start dev --fresh [name]`**: throwaway deployments in an isolated compose project with their own containers AND named volumes; the NAS/bind storage overlay is **never** loaded in fresh mode, so experiments physically cannot touch real data. Standard dev ports by default (with a guard if the main stack holds them) or `--port-offset N` for side-by-side; `--seed-benchmark` uploads sample media once healthy; `stop/status --fresh`, `fresh-list`, and a confirm-gated `fresh-destroy` manage lifecycle; `--dry-run` prints the compose plan without starting anything.
- **Explicit NAS-overlay directives**: the silent `.env` auto-load now announces itself with the resolved data paths; `--no-nas` suppresses it, `--nas` opts in explicitly.
- **Live-data guardrails**: every NAS-overlay start writes a `.opentranscribe-live-data` marker README into each bind-mounted data directory AND its parent (a tripwire for cleanup scripts and humans), and `./opentr.sh data-paths` prints exactly which host paths hold live data so they can be checked before any cleanup.

#### In-app scheduled database backups (no host cron)

- **Admin UI–configured backups** (Settings → System Management → Backups): enable/disable, cron schedule, destination, GFS retention (7 daily / 4 weekly / 12 monthly), optional gpg encryption (passphrase file), Run Now with last-result display. All settings are DB-backed (`backup.*` SystemSettings) — **no host cron, no new env vars, no new Python deps** (native minimal cron parser; no croniter).
- **Execution**: the existing celery-beat fires a lightweight `backup.check_schedule` every 5 minutes; when the DB-stored cron is due it dispatches `backup.run` → `pg_dump --format=custom` directly from the worker (the backend image now ships `postgresql-client`) to the mounted destination, then prunes by GFS. Schedule changes apply with no restarts.
- **Destination — mounted folder OR S3-compatible bucket**: the optional `docker-compose.backup.yml` overlay (`./opentr.sh start dev --with-backup`) maps `BACKUP_HOST_PATH` → `/backups` for a local destination; alternatively the destination can be an **S3-compatible bucket** (AWS S3, MinIO, Backblaze, etc.) so dumps land **off the host machine** — endpoint/region/bucket/prefix + access key, with the secret key encrypted at rest (AES-256-GCM, write-only, never returned) and a Test Connection button. GFS retention prunes over either backend. When the destination is unmounted/unreachable the feature degrades gracefully (UI warning, task records a status and never crashes).
- **Optional OpenSearch snapshots in the same run**: when enabled (Settings → Backups → "Include OpenSearch snapshot"), each scheduled backup also snapshots the search indices to the **same destination** beside the `.dump` files, pruned by the **same GFS retention**. The snapshot runs only after a successful database dump and its outcome never fails the dump (search indices are rebuildable from Postgres, so this is a convenience). Uses a filesystem snapshot repository allow-listed by the `--with-backup` overlay; degrades gracefully without it.
- **Recovery-key companion (#243)**: a database dump alone is **unrecoverable** without the `.env` master keys that wrote its AES-256-GCM ciphertext, so every successful run now makes the destination self-describing. With backup encryption ON, `opentranscribe-recovery.env.gpg` lands beside the dumps carrying `ENCRYPTION_KEY` / `JWT_SECRET_KEY` (and `MINIO_KMS_SECRET_KEY` when set) under the **same gpg passphrase** — the passphrase in your password manager then unlocks a complete restore. With encryption OFF, a no-secrets `RECOVERY-README.txt` (key names + SHA-256 fingerprints only) documents what to preserve separately, and admins get a **one-time warning notification** that the dumps alone are not restorable. One always-current companion per destination; a companion failure never fails the backup; key values never appear in logs or the recorded result.
- **Failure surfacing (#244)**: scheduled-backup outcomes are now surfaced proactively instead of only on the admin page. New Prometheus metrics — `backup_last_success_timestamp_seconds` (alert on staleness), `backup_last_status` (1/0), and `backup_runs_total{result}` — persisted by the worker and projected onto `/metrics` at scrape time (restart-proof, same sample-at-scrape pattern as queue depths). Failed runs (pg_dump error, missing mount, unreachable bucket) send a `backup_status` WebSocket notification to every admin with the error message; successes with non-fatal warnings notify too. **Retention-prune errors no longer fail a completed dump** — they're recorded as `prune_error` warnings (matching the OpenSearch-snapshot warn-only design), and the Backups panel now shows prune + recovery-companion status per run.
- **Media Mirror (#242)**: the backup system now covers the irreplaceable media originals, not just the database. A new **default-OFF** admin subsection (Settings → Backups → Media Mirror) schedules an **incremental copy of the MinIO media bucket** to a **separate destination** — a mounted folder (`BACKUP_MIRROR_HOST_PATH` → `/media-mirror`, via the same `docker-compose.backup.yml` overlay) or an **S3-compatible bucket** (AES-256-GCM encrypted write-only secret, Test Connection) for a true off-host copy. Objects are compared by size + ETag so only new/changed media transfers (write-once media makes nightly deltas tiny); regenerable data (temp preprocessed audio, derived/bulk caches) is excluded; per-object failures never abort a run; a configurable throttle caps I/O pressure; a Redis lock prevents overlapping runs; the run executes on the download worker (never the GPU queue). **The mirror never deletes at the destination** — a fat-fingered or malicious source-side delete cannot propagate (explicit tested invariant). Observability follows the #244 pattern: `media_mirror_last_success_timestamp_seconds`, `media_mirror_last_status`, `media_mirror_runs_total{result}`, per-outcome object counts, admin WebSocket notification on failure (success silent), last-run status + Run Now in the panel. Settings are DB-backed `backup.mirror_*` SystemSettings (cron schedule, no restarts). Closes the backup audit's High-severity media gap; restore-from-mirror documented in `docs-site/docs/operations/backup-restore.md`.

#### Configurable external storage & search backends (issue #284 Phase 1B — A1.11/A1.12/A1.13)

- **Native AWS S3 storage backend (`STORAGE_BACKEND=s3`)**: object storage is no longer hardwired to the bundled MinIO container. The `s3` backend targets the real regional endpoint (or any S3-compatible provider via `S3_ENDPOINT_URL`), signs SigV4 with `S3_REGION`, and uses virtual-host addressing. Credentials come from the **AWS provider chain by default** (`S3_USE_IAM_ROLE=true` — environment, EKS/IRSA web identity, ECS task role, EC2 instance metadata), so a deployment needs no static keys and gets automatic rotation; `S3_USE_IAM_ROLE=false` signs with `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` instead. Optional `S3_CONFIGURE_BUCKET_CORS` applies a browser-upload CORS policy (`ETag` exposed) so direct-to-bucket PUTs pass preflight. **`STORAGE_BACKEND=minio` is the default and self-hosted behaviour is unchanged** — same endpoint, credentials, addressing, and presigned-URL rewriting as before.
- **Uploads above 5 GiB on S3**: AWS rejects a single PUT over 5 GiB (`EntityTooLarge`) only after the browser has streamed the whole body, so `POST /files/prepare` now withholds the presigned URL for oversized objects and the client falls back to the API-mediated upload, which spools to disk and writes multipart in 64 MiB parts. MinIO's 5 TiB single-PUT ceiling means the browser-direct path is untouched on the default backend.
- **Configurable presigned-URL public host + STS-safe TTL**: `STORAGE_PUBLIC_URL` is a backend-agnostic alias for `MINIO_PUBLIC_URL` and decides the browser-facing origin (empty keeps today's `/s3` proxy path on MinIO and leaves native-S3 URLs untouched). All presigned lifetimes are now clamped to `PRESIGNED_URL_MAX_SECONDS` (default 6 h): a presigned URL cannot outlive the credentials that signed it, and IAM-role STS sessions expire well inside the previous 24 h default, so long URLs silently began returning 403. The host rewrite also matches `https://` endpoints (previously `MINIO_SECURE=true` defeated it) and the last hardcoded `http://minio:9000` → `localhost:5178` rewrite (plus the undocumented `EXTERNAL_MINIO_URL`) is gone.
- **Configurable OpenSearch auth (`OPENSEARCH_AUTH=basic|sigv4`)**: every OpenSearch client is now built from one place. `sigv4` signs with the AWS credential chain (`OPENSEARCH_AWS_REGION`, `OPENSEARCH_AWS_SERVICE=es|aoss`) and forces TLS, which is what an Amazon OpenSearch Service domain with an IAM access policy requires; `basic` is the default and unchanged.
- **Embedding-mode switch (`OPENSEARCH_EMBEDDING_MODE=local|managed`)**: `managed` adopts a model the domain already hosts (`OPENSEARCH_NEURAL_MODEL_ID`) instead of mutating ML Commons cluster settings and registering a model by URL — operations a managed AWS domain does not permit, which previously made neural search fail to initialise there. `local` is the default and unchanged.

#### Storage recovery: in-place re-ingestion of orphaned MinIO objects

- **`python -m app.scripts.reingest_minio`** (run in the backend container; `--dry-run`, `--limit N`, `--user-email`, `--no-dispatch`, `--throttle N`): registers media objects that exist in MinIO but have no database row — each new `MediaFile` points at the **existing** object key in place (zero bytes copied or duplicated), gets a real imohash fingerprint, and is dispatched through the standard processing pipeline. Idempotent: re-runs skip already-referenced objects. Born from a data-loss incident where the database was destroyed but all original media survived in MinIO.
- **YouTube metadata recovery, rate-limited**: `recovery.youtube_metadata_fetch` harvests title/duration per surviving `youtube_<id>` thumbnail prefix via yt-dlp metadata-only requests (~1 every 5 s, resumable via a MinIO sidecar — never re-downloads videos), and `recovery.youtube_metadata_backfill` re-attaches titles by duration matching (±2 s, unique-match-only in both directions — ambiguous matches stay safely untitled).

#### Diarization boundary correction (issue #193)

- **Word-boundary smoothing (default ON, pure-CPU)**: a post-processing pass (`boundary_resolver.smooth_word_speakers`) that collapses 1–3 word "wrong-speaker islands" at turn seams, guarded by silent-gap and flanking-speaker checks. It relabels existing words only — never fabricating speech — and runs at the path-agnostic `finalize_segments()` chokepoint so every transcription path gets it identically. Measured −32% relative WSER and islands 82→15 on the reporter's hand-labeled clip; AMI-regression-safe.
- **Acoustic backchannel re-check (default OFF, experimental, GPU)**: re-embeds short disputed/overlap words with the diarizer's WeSpeaker model while audio is still in memory and reassigns them to the best-matching speaker centroid by voiceprint cosine — recovering absorbed backchannels ("yeah", "mm-hmm") the smoother can't. A further ~−15% WSER atop the smoother, ~1.9 s added per 10-minute file. Carried on `EngineConfig` so the engine stays DB-free.
- **Live admin tuning, no restart**: Settings → Engine Configuration gains a smoothing toggle, an acoustic re-check toggle, and two number inputs (cosine margin, max word duration), DB-backed with env fallback. The Engine Settings API gained float-value support.
- **CrisperWhisper model support**: selectable English-only Whisper model with precise word-level timestamps (`nyrahealth/CrisperWhisper`, ~10 GB VRAM). Short names and the PyTorch repo id resolve to the loadable CT2 build at load time (including per-file reprocess), with a verbatim-tokenizer normalization pass that restores spacing, repairs timestamps, and preserves word count.

#### Content redaction (PII / profanity / toxicity)

- **Read-time masking across all surfaces**: detects sensitive/offensive content and masks it with `[CATEGORY]` placeholders at every display and export surface. The full original transcript is always retained in the DB — masking is a read-time transform from cached spans (`services/redaction/spans.py:apply_redactions`). Detect-once / cache-forever (`transcript_segment.redactions` + `.toxicity`); enabling, categories, style, custom words and allowlist are all read-time (no recompute). Detectors: profanity/custom wordlist, Presidio regex + spaCy NER (optional GLiNER) PII, toxicity classifiers (English + multilingual XLM-R), and an optional LLM detector reusing `LLM_PROVIDER`.
- **Dedicated `celery-redaction` worker service**: a new independently-scalable CPU service (queue `redaction`) is the only worker that loads the PII/toxicity models. Runs at lower OS priority (`nice`) with capped intra-op threads; GPU-visible so it can opt into GPU when free VRAM allows, falling back to CPU. Added to the Flower queue list with a health check.
- **Per-user settings + admin policy floor**: per-user settings (opt-out by default) at `/user-settings/redaction` with a live example preview, style options, language support and lock indicators, plus an admin governance floor at `/admin/redaction-policy` that can force categories and mandate censored exports. New Svelte panels (`ContentRedactionSettings`, `RedactionPolicySettings`), a "Redacting…" status chip with WebSocket auto-update, and an owner/admin "show original" reveal via `?redact=false` (audited; forced categories never reveal).
- **Search-snippet redaction** and **redact-before-LLM**, so summaries and LLM features never see unredacted text.
- **Offline redaction model pre-download**: `scripts/download-models.py` gains `download_redaction_models()` (GLiNER PII + toxicity classifiers), gated by `DOWNLOAD_REDACTION_MODELS`; `Dockerfile.prod` installs the `en_core_web_sm` spaCy pipeline for Presidio.

#### Cloud ASR

- **AWS Transcribe — full production support**: dual-credential support (encrypted `access_key_id` column + secret `api_key`, both AES-256-GCM; falls back to the boto3 default chain when blank), BCP-47 language mapping, up to 30 speakers (previously capped at 10), and a "Multilingual (code-switching)" catalog entry. New ASR config UI fields ("AWS Access Key ID" / "AWS Secret Access Key", write-only).
- **Speechmatics, AssemblyAI, Gladia, pyannote.ai verified end-to-end** and flipped from experimental to tested (see Fixed for the underlying corrections).

#### Watch sources auto-import (issue #26)

- **Automatic ingestion from watched sources**: configure a **local mounted folder**, an **S3-compatible bucket** (AWS / MinIO / Backblaze / Wasabi), or an **SMB/CIFS network share**, and OpenTranscribe polls each source on its own interval (Celery Beat orchestrator + per-source scan), copies new media into app storage, and runs the full transcription/diarization/embedding pipeline automatically. Originals on remote sources are never moved or deleted; local sources can optionally delete-after-import. Settings → Watch Sources (per-user, with an admin "all sources" view).
- **Three-layer deduplication on the imohash fingerprint**: within a source (path), across sources (content), and cross-pipeline against existing `media_file` rows (manual upload / URL import / prior watch import) — duplicates are recorded with a skip reason and linked to the existing file instead of re-importing.
- **Multi-part recording stitching**: split recordings (`name_P001.ext`, `name_P002.ext`, …) from dropped VTC/podcast connections are auto-detected by configurable regex, grouped within a time window, and stitched with ffmpeg (stream-copy when codecs match, re-encode fallback otherwise). Incomplete groups wait a bounded number of scans for missing parts before stitching what arrived.
- **Multi-provider email notifications**: optional SMTP / Microsoft 365 (Graph OAuth2) / Exchange notifications on scan completion, with BLUF summary and per-file status. Encrypted credentials (AES-256-GCM), never returned in API responses.
- **Folder browser, connection testing, and per-source file history** in the UI; new `docker-compose.watch.yml` overlay and `./opentr.sh start dev --with-watch` (plus `--with-smb-test` for a local Samba test share).
- **Event-driven watching for local folders (issue #294)**: `watch.fs_events_enabled` and the per-source **Watch for file-system events** checkbox previously did nothing — no `watchdog` observer existed anywhere, so an admin could enable them and still wait a full scan interval (15 min by default) with no explanation. They are now real: a supervisor in **celery-beat** watches each opted-in local source and dispatches the existing per-source scan seconds after a file lands. **The scheduled scan is untouched and remains the safety net** — this layer only makes it fire sooner, and every failure path degrades to polling rather than raising.
  - **Cross-platform by construction.** A plain `Observer()` would appear to work on a Linux host and silently do nothing for everyone else, because inotify does not see host-side writes through a macOS Docker bind mount (VirtioFS/gRPC-FUSE) or a Windows drive under WSL2, and never sees a remote writer on NFS/SMB/a NAS. `auto` mode therefore rejects those mount families by filesystem type and then **verifies delivery with a live probe** before trusting native events, falling back to watchdog's `PollingObserver` (works everywhere) otherwise.
  - **The UI says which mode a source actually got** — an "FS events" / "FS polling" / "Watch failed" / "Every N min" badge with the backend's own explanation on hover, published through Redis with a short TTL so a stopped beat container degrades the badge honestly instead of lying.
  - Bursts are coalesced into one scan per source (debounce = the file-stability window + 5 s, so the scan never races the "still being written" check), dispatches are Redis-locked, and the watched set is reconciled from the database every 30 s. Two new DB-backed admin settings: `watch.fs_events_mode` (`auto` | `native` | `polling` | `off`) and `watch.fs_events_poll_seconds`. `docker-compose.watch.yml` now mounts the watch folder into `celery-beat` as well.

#### Downloads & storage

- **Bounded derived-asset cache with retention + cleanup**: all regenerable derived assets (subtitle-embedded videos, extracted audio) moved under a `processed-videos/derived/` prefix governed by a single server-side MinIO lifecycle rule. Configurable retention (`DERIVED_CACHE_RETENTION_DAYS`, default 7) with DB-over-env so admin UI changes apply with no redeploy; new `cache_management_service`, admin API, and a "Media Cache" UI subsection (usage / retention / clear-now). A one-time startup pass reclaims legacy pre-prefix derived objects from upgraders.
- **Audio-only and original-media downloads**: the file-detail download button became a dropdown — video with subtitles, original video, and audio as MP3 / WAV / Original (lossless stream-copy via ffprobe-probed codec). `extract_audio()` with MinIO caching; `NoAudioTrackError` → HTTP 422.
- **Async bulk-export ZIP auto-expiry + browser E2E tests**: bulk-export ZIPs get a 24h MinIO lifecycle rule; new Playwright browser-driven E2E tests cover the download dropdown and gallery bulk export.

#### Platform

- **CPU-only install flag (`--cpu`)**: `setup-opentranscribe.sh` and `opentr.sh` accept `--cpu` to run without the GPU, `opentranscribe.sh` honours the same choice, and `OPENTRANSCRIBE_FORCE_CPU` does the same for unattended installs. It avoids the start-up failure on hosts such as WSL2 without a WSL-capable Windows driver, where Docker lists the NVIDIA runtime but GPU containers cannot reach the device. The installer records the choice in `.env` as `FORCE_CPU_MODE=true`, so later starts skip the GPU overlay without the flag. GPU installs behave exactly as before.
- **CPU-mode safe defaults and visibility**: builds on the `--cpu` flag with end-to-end CPU-mode awareness. The installer now writes `ENABLE_DIARIZATION=false` to `.env` whenever `DETECTED_DEVICE=cpu` (PyAnnote requires CUDA), prints a "CPU-Only Mode — Performance Notes" advisory in the install summary, and leaves the existing `select_whisper_model()` recommendation of `base` for CPU intact. The backend logs a single startup warning when a worker boots in CPU mode with a heavyweight Whisper model or diarization enabled. `GET /system/stats` now returns `device_mode`, `force_cpu_mode`, `whisper_model`, and `diarization_enabled` so the Settings → System Statistics panel renders a CPU-only advisory banner with the right "forced via flag" vs "no GPU detected — automatic fallback" subtitle. All 12 UI locales (ar, de, en, es, fr, it, ja, ko, nl, pt, ru, zh) include the new strings. End-to-end testing plan documented at `docs/CPU_MODE_TESTING.md`.
- **Documentation**: new feature pages (boundary correction, content redaction), a developer guide for boundary correction, cloud-provider comparison + dataset-sweep results, and a consolidated `docs/market-research/` dossier.

#### Transcription engine & multi-GPU

- **Combined transcription engine**: a new `backend/app/transcription/engine/` orchestrator (`Engine` + `EngineConfig`, typed `JobSpec`/`JobResult`/`PreprocessResult`/`RawInferenceResult` dataclasses, a `MetricsCollector`, and `TranscriberBackend`/`DiarizerBackend` Protocol interfaces with a registry of faster-whisper / whisperx / cloud / pyannote backends). `pipeline.py` is now a thin shim delegating to `Engine.process()`, guarded by a byte-equal parity gate (`scripts/benchmark_engine_compare.py`) that asserts identical segments/language/overlap and embeddings within 1e-6 vs the legacy path.
- **Split-stage Celery pipeline + shared-volume WAV handoff**: engine `run_preprocess()` / `run_gpu_stage()` / `run_cpu_finalize()` stages; preprocess stages the 16 kHz WAV onto a shared `transcription-temp` volume so the GPU task mmap-loads it instead of re-downloading from MinIO, and waveform generation resamples that WAV (scipy `resample_poly`) instead of re-running FFmpeg.
- **Phase 4 multi-GPU split (`--with-gpu-split`)**: `ENGINE_GPU_SPLIT=true` routes ASR and diarization to separate `gpu-transcribe` / `gpu-diarize` Celery queues (new `celery-worker-gpu-transcribe` / `celery-worker-gpu-diarize` services under a `gpu-split` compose profile, activated via the new `./opentr.sh ... --with-gpu-split` flag).
- **DB-backed engine settings + admin Engine Configuration panel**: `EngineConfig.from_db_with_env_fallback()` reads `SystemSettings` `engine.*` keys (DB → env → default); new admin API `GET / POST(/update) / DELETE({key}) /api/admin/engine-settings` with db/env/default source badges and per-key reset, surfaced in a new Svelte Engine Configuration settings panel.
- **Engine metrics endpoint**: `GET /api/admin/engine-settings/metrics` returns per-worker Redis snapshots (GPU ready-queue depth, in-flight count, idle seconds, last-stage durations; 120 s TTL).

#### Hybrid mode & adaptive hardware

- **Hybrid mode — CPU transcription + GPU/MPS diarization**: auto-activates on macOS/MPS and on CUDA GPUs whose VRAM is too small for the configured model (batch=2 peak > 80% of total VRAM), unlocking 4–6 GB NVIDIA GPUs and Apple Silicon. Adds `should_use_hybrid_mode()` and a separate `diarization_device` on `TranscriptionConfig`. New env: `WHISPER_HYBRID_MODE` (auto|true|false), `WHISPER_HYBRID_CPU_MODEL` (default `small`).

#### Uploads & ingestion

- **Presigned direct-to-MinIO uploads + content-hash dedup**: opt-in `use_presigned=true` on `POST /api/files/prepare` returns a presigned PUT URL + task_id; the browser PUTs bytes directly (HTTP returns in ~100 ms, no multi-GB buffer in API heap) then calls the new `POST /api/files/complete`. Adds an `imohash_service` (constant-time fingerprint via three ranged MinIO reads) and a `MediaFile.imohash` column for dedup / artifact-cache keys / reprocess short-circuit; frontend SHA-256 moved to a web worker. The legacy multipart POST remains as a transparent fallback.
- **`celery-cloud-asr-worker` service**: the CPU worker is split into `celery-cpu-worker` (compute queues, concurrency 8) and a network-bound `celery-cloud-asr-worker` (queue `cloud-asr`, concurrency 16) so cloud-ASR jobs don't head-of-line-block local postprocess; added to every compose overlay.

#### Observability & resilience

- **End-to-end pipeline timing instrumentation**: `app.utils.benchmark_timing` captures 30+ wall-clock markers from HTTP ingress through async indexing into a durable `file_pipeline_timing` table, with admin endpoints `GET /api/admin/timing/{task_id}`, `GET /api/admin/timing`, and `GET /api/admin/timing-summary/recent`. Entirely gated on `ENABLE_BENCHMARK_TIMING` (zero overhead when off).
- **Orphan upload sweeper + retry-aware timing + error-path flush**: a new `cleanup.orphan_upload_sweeper` (beat every 15 min) reclaims PENDING `MediaFile` rows and MinIO objects orphaned by client disconnects (>30 min); failed pipelines now write a terminal `pipeline_error_end` marker and flush timing so they leave a durable row.
- **Scratch janitor**: an hourly `cleanup.scratch_janitor` purges per-file scratch dirs older than 1 h to keep crashed pipelines from filling the shared volume.

#### Summary prompt sharing (issue #78)

- **Admin prompt sharing completed — clone, attribution, audit, popularity**: any accessible summary prompt (system / shared / your own) can be cloned into your editable library via `POST /api/prompts/{uuid}/clone` and a Clone button in the "Shared by Others" section (clones count toward the 50-prompt cap). Shared prompts carry attribution — a new nullable `summary_prompt.shared_by` column (migration `v365`) records who flipped sharing on, distinct from the creator, surfaced as `shared_by_name` in the UI. `usage_count` now actually increments once per successful summarization on the resolved prompt, so the shared library's "popular" ordering and "most used" metric are meaningful. `PROMPT_SHARE` / `PROMPT_UNSHARE` / `PROMPT_CLONE` events flow through the audit log; clone strings are translated across all 12 locales.

#### Operations

- **Encrypted database backups**: `./opentr.sh backup --encrypt` pipes `pg_dump` directly into GPG symmetric AES-256 (the plaintext dump never touches disk); `./opentr.sh restore` transparently detects and decrypts `.gpg`/`.asc` backups. Plain backups now print a reminder that dumps contain all user transcripts in plaintext.
- **Multi-GPU pipeline split overlay (`docker-compose.gpu-split.yml`)**: a new opt-in overlay that runs transcription and diarization on **separate GPUs** for higher throughput on a 2+ GPU host. `./opentr.sh start dev --with-gpu-split` (alias `--gpu-split`) activates the `gpu-transcribe` / `gpu-diarize` worker services (already defined in the base compose under the `gpu-split` profile) and appends the overlay, which grants each worker a dedicated GPU reservation (`GPU_TRANSCRIBE_DEVICE_ID` / `GPU_DIARIZE_DEVICE_ID`). Docker remaps each reserved card to container index 0, so both workers run on `CUDA_VISIBLE_DEVICES=0` (same pattern as `--gpu-scale`). Pairs with `ENGINE_GPU_SPLIT=true`.
- **Deployment-configuration operations guide**: new `docs-site/docs/operations/deployment-configuration.md` documents every deployment type and its exact `./opentr.sh` command, the healthcheck/`start_period`/`depends_on` first-init model, the `pipeline_scratch` cross-worker handoff contract, the three GPU modes (single / dual / split), the security posture (loopback infra ports, `no-new-privileges`, secret generation), and the NAS/NVMe storage overlay.
- **Backend tests in CI + a canonical local test gate (issues #21/#123)**: GitHub Actions now runs the backend unit/API suite on every PR (fresh PostgreSQL service, CPU-only requirements) alongside the frontend vitest job; `./scripts/run-integration-tests.sh` is the canonical local pre-merge gate (the ungated suite plus every gated security suite in both FIPS modes plus integration-marked tests); MinIO/OpenSearch-backed tests auto-enable when the live dev stack is reachable and skip cleanly otherwise; and the Playwright E2E suite gained upload, search, settings, and transcript-editing coverage with a shared one-login-per-session auth state.
- **Engine benchmark suite (`./opentr.sh bench`)**: a durable end-to-end benchmark orchestrator that exercises the real stack in an isolated `otbench` compose project (frozen image code, fresh volumes — physically separate from live data), with single-file and queue-throughput phases plus a collate step, a fixed mixed benchmark corpus (`--corpus-file`, `--profile`, `--shuffle`), a resumable checkpointed GPU soak orchestrator with a watchdog for unattended auto-resume, dual-GPU phases, and a latency/contention collator view. An opt-in `FFMPEG_THREADS` cap protects low-core deployments from ffmpeg oversubscription. Collated results live in `docs/BENCHMARK_RESULTS.md`.

#### Pre-ship functional fixes

- **The Certificate Info panel in Settings never showed anything, for every PKI-authenticated
  user** (#397, #398). It read a user-store field nothing ever populated — the metadata lives
  behind a dedicated endpoint no call site used. The component now fetches its own data, gated
  to PKI logins so non-PKI sessions pay nothing.
- **A watch source's "skip files older than N days" setting couldn't be turned off.** The
  age-skip column had a database default that silently overrode an explicit "no limit" value
  from the UI, so a deployment intending to import everything kept silently skipping old files.
- **Four defects in the install/upgrade/model-download path.** The model downloader hardcoded
  the `:latest` backend image, silently defeating version pinning; its "models already exist?"
  prompt had no unattended guard, hanging an automated install indefinitely; its exists-check
  threshold contradicted the script's own definition of a partial download, so an interrupted
  download was reported complete and the user hit missing weights at first transcription
  instead of at install time; and the advertised model list had drifted, silently omitting the
  chat reranker and redaction models from the printed summary.
- **A quarantined (DMCA/abuse-takedown) file displayed the literal text
  "FileStatus.QUARANTINED"** in the gallery and file-detail UI instead of a real status (#301).
- **A WebSocket connection held a pooled Postgres connection, in an idle uncommitted
  transaction, for the connection's entire lifetime** — hours, for a normal browser tab. DB
  access was only needed for the few-millisecond auth check at the top of the handler; the idle
  transaction held whatever locks its snapshot acquired, which is what stalled a pending schema
  migration for roughly 15 minutes during development.
- **Uploading a file over 2 GB was accepted alone but rejected as "too large" when dropped
  alongside a second file** (#298). Two different maximums existed for the two code paths; both
  now read one 15 GB ceiling from a single source of truth.
- **A truncated SMB watch-source download was silently accepted as a complete file, transcribed,
  and stored with no trace above debug level** (#293). The byte-count mismatch was raised inside
  a `try` whose broad `except` (there to tolerate servers where `stat()` is unavailable)
  swallowed it. Because content-hash fingerprinting hashes the truncated bytes, a later
  re-import of the complete file wasn't recognized as a dedup case either.
- **Duplicate detection silently stopped working for uploads above ~4 GB**, with no error shown
  anywhere, on a UI advertising a 15 GB limit. The browser-side fingerprint worker hashed via
  `file.arrayBuffer()`, which Chrome throws `NotReadableError` on above roughly 4 GB; because
  hashing is optional and the failure was swallowed, the upload still succeeded and just skipped
  dedup — for exactly the largest files, where re-transcribing a duplicate is most expensive.
- **Cloud (pyannote.ai) and local diarization speaker-label normalization crashed with an
  unguarded `TypeError`, and AWS Transcribe access keys were not forwarded** (#299, #300).
- **Every PostgreSQL-backed panel on the Product & Usage Grafana dashboard rendered "No data"**,
  while the Prometheus ops dashboard worked. Grafana 12 renamed the built-in PostgreSQL
  datasource plugin id; the provisioning file and all 14 panel datasource references still used
  the old id, so panel query routing failed even though the datasource itself resolved.
- **The first-run setup wizard could block a user from changing their own password.** Clicking
  "Change my password" inside the wizard navigated to the Profile & Security page but left the
  wizard modal open on top of it, covering the form it had just navigated to.
- **A bulk-export could appear to hang forever with the ZIP already sitting ready in object
  storage.** A check→subscribe race let a worker publish its "completed" pub/sub event before
  any subscriber existed for it — the bulk-export twin of the already-documented download SSE
  lost-wakeup race, fixed the same way (re-check after subscribing).

#### Chat: bugs the E2E suite could not see until it had a model to talk to

Wiring the mock LLM into `backend/tests/e2e/test_chat.py` made its streaming tests run for the first time — they had been self-skipping without a provider while the file still reported green. They immediately found three real defects:

- **Editing a question did nothing.** `ChatThread` forwarded `regenerate` and `retry` up from `ChatMessage` but not `edit`, so the event died mid-chain: the editor closed, the question stayed as it was, and no request ever reached the backend.
- **Stop leaked a concurrency slot.** Releasing the slot from the wrapping generator's `finally` does not survive Starlette tearing that generator down on client disconnect — exactly what Stop and a closed tab do — so two aborted generations consumed both slots and locked the user out of chat. The release now runs inside `stream_reply`'s own shielded `finally`, in its own `finally` so a failing finalisation cannot skip it.
- **Concurrency slots could never recover.** The cap was a single counter whose TTL was refreshed on every acquire, so a slot leaked by a died-mid-stream request never aged out for an active user: usable concurrency degraded 2 → 1 → 0 permanently. Slots are now tracked individually and pruned by age, release is idempotent, and the stale-slot window is 5 minutes rather than 15. An upgraded deployment's legacy counter is retired on first contact — every sorted-set command against it raised `WRONGTYPE`, which the fail-open handler would have swallowed while silently disabling the cap.

Also fixed: the E2E API session never sent a CSRF token, so every mutation returned 403 — which broke arranging test state *and* `cleanup_conversations`, meaning each run had been leaving its conversations behind in dev data.

#### Chat: no LLM configured is no longer reported as a failure

- **Topic extraction and summarization notified per file when no provider was configured.** Having no LLM is a deployment choice, not a task outcome, so a user who simply had not set one up got a warning on every recording for something they could not act on from a notification — burying real failures. Topic extraction was worse: it announced "Preparing AI analysis…" *before* checking for a provider, and that notification is progressive, so it sat unresolved until a second replaced it — two entries per file for work that never started. The availability check now runs before anything is announced. Summarization still records `summary_status = "not_configured"` for the file detail page; only the push notification is gone. A configured provider that errors or returns nothing still notifies.

#### Chat: reranking no longer disables itself permanently

- **One transient failure retired the reranker for the process lifetime.** `get_reranker` set its "attempted" flag *before* the load, so a container starting before its model-cache volume was mounted ran unranked retrieval for its whole life, signalled by a single warning. It now retries on a cooldown, so a cache that appears later is picked up without a restart.

#### Chat settings and navigation

- **Chat occupied two sidebar rows** in Settings ("Chat" and "Chat & RAG"), leaving users to guess which held the knob they wanted. They are now tabs behind one entry, user defaults first and platform tuning second. The admin tab is server-gated, not merely hidden.
- **Global form CSS leaked into three chat surfaces**: checkboxes stretched to fill their row (733px in the settings modal), pushing labels to the far edge, and sidebar action icons collapsed to zero width inside inherited button padding, leaving shadow-only rectangles. Selected conversations also read as two colours in dark mode, where a global `button:hover` painted `rgba(255,255,255,0.1)` across only the title's width of a tinted row.
- **Plural labels rendered as "12 source"** — the keys used i18next v3 `_plural` suffixes on a v25 install, which silently falls back to the singular. Migrated to `_one`/`_other` across all 12 locales.
- **The primary navigation kept a two-page shape.** Gallery appeared only when you were elsewhere, labelled "Back to Gallery", so the item set changed between routes and links shifted under the cursor; Gallery could never show an active state, and Search had no active binding at all. All four destinations are now permanent with `aria-current="page"`.

#### Redact-before-LLM now fails closed on every path that reaches a provider

- **`redact_before_llm` was inert on three of the four paths that send transcript text off-box.** Speaker identification passed no redaction config at all, `build_speaker_segments` sent raw `text[:200]`, and topic extraction sent raw text — so a user with the setting enabled still had unmasked transcript content posted to their provider. Summarization honoured the setting but swallowed config-resolution errors into "no policy".
- **The dominant leak was structural, not a coding slip.** Redaction detection is dispatched from the *same* post-processing step that dispatches summarization, speaker ID and topic extraction, onto a *different* queue, with nothing ordering them. `mask_segment` called with an empty span list masks nothing and returns its input — so those tasks routinely "masked" a transcript whose spans were still NULL and sent it verbatim. The call site looked correct; only the file's `redaction_status` could reveal otherwise.
- All four paths now resolve masking through a single guard (`services/redaction/llm_guard.py`) that gates on detection having completed, defers the task while a scan is in flight (dispatching one itself if the file was never scanned), and refuses to send when detection failed. `transcript_builders` fails closed — a masking error substitutes a placeholder, never the original text — and masks *before* truncating, so a 200-character window cannot slice a mask open.

#### Chat answers were capped below the configured budget

- `LLMConfig.response_tokens` was never assigned, so every request sent `max_tokens=4000` while callers — chat's prompt budget and summarization — reserved the *derived* value of up to 16,384. On a large-context model the prompt was under-filled by up to ~12k tokens of excerpts it had room for, and answers were capped lower than intended. The service now keeps the two in sync.

#### Stale default models

- The Anthropic default fell through to `claude-3-haiku-20240307` (deprecated) because no values file pins a model; it is now `claude-haiku-4-5`. `OPENROUTER_MODEL_NAME` likewise moves from `anthropic/claude-3-haiku` to `anthropic/claude-haiku-4.5` — note OpenRouter's slug uses a **dot** where the first-party ID uses dashes.

#### Chat: additional pre-ship defects

- **An answer with excerpts trimmed to zero by the token budget rendered as an ordinary,
  unqualified answer** (#384), with no indication it was ungrounded.
- **Citations could be shown for excerpts the model was never actually given.** The excerpt
  budget was computed *after* the citation list was already built, so when the budget resolved
  to 0 the prompt fell through to a bare question while numbered citations were already on the
  wire — reachable in ordinary use on small local models with a modest context window.
- **Scoping a chat conversation by tag silently dropped shared recordings that matched it.**
  Tag scoping filtered on the caller's own ownership, unlike collection scoping (which already
  resolved through the accessible-files permission check), so a tag spanning files shared with
  the caller was silently truncated to only their own.
- **Chat could keep citing a file after it was deleted or quarantined**, for up to the
  retrieval cache's 5-minute lifetime. A corpus-version marker mixed into the cache key now
  invalidates on every index write/delete.
- **Sending a chat message threw an unhandled error and did nothing, on any deployment served
  over plain HTTP that isn't `localhost`** — a non-secure browser context, where
  `crypto.randomUUID` doesn't exist. Also fixed: an invisible chat send-icon, and the same
  secure-context gap in three other components' clipboard calls.
- **Chat showed "Connect an AI provider to start chatting" even with a fully working, verified
  LLM configured**, whenever the user logged in without a full page reload (the normal path) —
  the status store only initialized once per browser session, before any login.

#### Transcript and speaker curation now render a single source of segment data (issue #352, PR #356)

- **Renaming a speaker saved to the database and then did nothing on screen** — only a full page reload showed the new name. Editing a segment's text and reassigning a segment's speaker were broken the same way, and both failed silently. The page rendered from `file.grouped_segments`, whose `GroupedTranscriptSegment` schema **embedded a full copy of every segment it grouped**, while every optimistic update patched `file.transcript_segments` — a different set of objects. Groups now carry `segment_uuids` and `TranscriptDisplay` resolves them against the flat list, so there is one segment object per segment and a patch cannot miss it. The payload shrinks rather than doubling, and the client-side grouping fallback is deleted (a second implementation of the grouping rule is what let the two representations diverge unnoticed). Measured on the dev stack with the write stubbed at the network boundary: before, **0 of 28 labels repainted, ever**; after, **28 of 28 in ~31 ms** (37 ms dark) after the PUT resolves. All segment mutations now go through `$lib/fileDetail/segmentSync`.
- **Files over 500 segments never rendered past the first page**: `GET /files/{uuid}/segments` returned no grouping, so infinite scroll advanced its "N of M loaded" counter while rendering nothing and jump-to-timestamp scrolled to a row that was never mounted. Verified on a 732-segment file: **500 rendered before, 732 after**. The endpoint now serves grouping (O(n) over already-materialized objects — no new query, so its two-query profile is unchanged), with `start_segment_index` made global (it restarted at 0 per page, which inverted the reading-progress bar) and `segment_limit` bounded at 2000 (a jump to the end of a 50k-segment transcript requested the whole thing in one call; the SPA now pages in a loop). The endpoint also gains a `TranscriptSegmentsPage` response model — it was an untyped `dict[str, Any]`.
- **An overlap run split across a page boundary could take down the entire transcript list.** Both halves carry the same `overlap_group_id`, and group rows were keyed by it — a duplicate key makes Svelte throw at render time, killing the whole list rather than one row. Reproducible on real data. Rows are now keyed by their first segment's uuid, the halves are stitched on append, and `TranscriptDisplay` claims each segment for exactly one group while resolving references, so the invariant holds for every payload source (initial load, refetch, redaction reload, pagination) rather than the pagination path alone. Note this is **not** a backend defect: every individual response is internally consistent; the collision exists only in the combined client-side list.
- **The `speaker_processing_complete` websocket handler was dead code**: `stores/websocket.ts` dispatched the event and returned before the notification store, and nothing listened for the resulting CustomEvent, so labels auto-applied to other speakers required a manual reload and the "auto-applied to N other speakers" toast had never fired for any user. Now wired up and gated to the current file, with the unreachable handler branches removed.
- **A failed speaker save left the new name on screen looking saved.** It is now reverted (`speakerProfile.errorWithLocal`, "changes are saved locally only", replaced by `saveFailedReverted` across all 12 locales; the dead `speakerProfile.localOnly` removed). Bulk save moves from `Promise.all` to `allSettled` and restores only the speakers that failed — one rejection previously discarded every other speaker's outcome.
- **Two latent bugs fixed by construction** when the per-path write loops were consolidated: a synthesized speaker written with an `id` key instead of `uuid` (fixed in bulk save, never in single rename, leaving the speaker unmatchable), and a colour-drift bug that interpolated a UUID into `SPEAKER_${id}` — the value the speaker-colour hash reads — so a renamed segment changed colour.
- Smaller curation fixes: the transcript search index went stale after a rename (searching the name just typed found nothing); an open speaker dropdown showed stale names; `handleSpeakersMerged` dropped `?redact=false`, silently re-masking a revealed transcript; `FileHeader`'s title write never invalidated the page's `file`; the export flow blocked on a comments fetch routed through a bridge whose target element exists nowhere in the app; cluster and profile renames re-skeletoned the entire grid instead of patching one card; delete/merge refetched the cluster list twice; speaker merge issued its merges serially; and the gallery's bulk "Speaker ID" was N serial POSTs (the bulk-action endpoint had no `identify_speakers` handler — now added).
- **Hybrid search returned one file for queries that densely matched a single transcript**: with hybrid + collapse + RRF, a query hitting every chunk of one file (e.g. a speaker name boosted on a heavily-labeled file) filled the entire rank window and starved every other file group — searching a speaker name returned 1 file from a 2,500-file library. The hybrid pass now backfills missing file groups from a plain BM25 collapse query (immune to window starvation), rescored strictly below the lowest hybrid score so backfilled hits never outrank hybrid-ranked ones. Live-verified: 1 → 201 files with the hybrid-ranked file still first. (Aggs-based diversification remains blocked by an OpenSearch 3.4 hybrid+collapse+RRF crash.)
- **Neural-search degradation guardrails**: investigating silently-BM25-only search found three infrastructure failure modes, all addressed — OpenSearch's percentage-based disk flood-stage watermarks tripped on a mostly-full shared drive and turned every index `read_only_allow_delete` (compose now sets absolute 10/20/30 GB free-space watermarks); a dead (`DEPLOY_FAILED`) embedding model silently degraded every hybrid query to BM25-only; and the ML memory circuit breaker flapped on a 4 GB heap carrying 1.3M kNN chunks (threshold raised to 95, persistent). The search-quality harness now asserts the active embedding model is actually DEPLOYED so this failure class can't go unnoticed again.
- **On-demand file analytics never computed (issue #272)**: `str(FileStatus.X)` renders `"FileStatus.X"`, so status guards comparing against bare value strings never matched — the completed-only gate on `_get_or_compute_analytics` was always-True at both call sites yet the compute path never fired correctly, and the redaction don't-run-mid-reprocess guard was dead (redaction could race a reprocess). All comparisons now use enum members, with regression tests pinning the now-active behavior.
- **`DELETE /api/files/{uuid}` unshadowed for completed files**: the upload-cancel route registered first and shadowed the full-delete handler, so deleting any non-PENDING file via the API returned 404 ("No pending upload found"). One route now handles both — PENDING uploads keep the lightweight cancel cleanup; everything else performs the full ownership-checked delete with storage + index cleanup. (The UI was unaffected: the gallery deletes through the bulk-action endpoint.)
- **Comment fallback routes 500'd**: `POST /api/comments` read a field its request schema didn't carry (every call 500'd — the error had been silenced with a `type: ignore`), and `GET /api/comments` expected `media_file_uuid` while the frontend fallback sends `media_file_id`. Both repaired; the legacy parameter name is still accepted.
- **PKI admin DNs configured via the admin UI were silently ignored**: `_is_pki_admin` read only the `PKI_ADMIN_DNS` env var, skipping the documented DB-over-env auth config precedence — admin DNs now resolve DB → env → default like the rest of the PKI settings.
- **Thumbnail fallback returned 500 for missing objects**: a MinIO `NoSuchKey` on the thumbnail fallback endpoint was flattened into a generic exception; it now maps to a clean 404.
- **Floating preview players unified + seek fixed**: the search and speaker pop-out players now share one `FloatingPreviewPlayer` component (identical chrome, hour-aware timestamps, title + speaker layout — fixing the speaker player's jumbled time display), timestamp jumps wait for `loadedmetadata` so deep seeks no longer restart playback from 0 on slow links, a refreshed presigned URL is hot-swapped preserving position and play state, and the speaker media-preview honors `MEDIA_URL_EXPIRE_SECONDS` (was hardcoded to 1 hour). The search preview also no longer auto-reopens on back-navigation, and its close button is translated in all 12 locales.
- **Concurrent speaker-attribute detection deduplicated**: rediarize/recovery flows could stack multiple identical gender-inference tasks for one file (minutes of CPU-bound wav2vec2 each, holding DB sessions idle-in-transaction); a Redis idempotency guard (2 h TTL, released on completion, fail-open without Redis) now skips duplicates while still chaining LLM speaker identification.
- **Blackwell image build un-broken**: `backend/.dockerignore` excluded `scripts/` wholesale, so `Dockerfile.blackwell` could never COPY its SM_121 patch script; that file is now whitelisted.
- **Installer re-runs are idempotent**: `setup-opentranscribe.sh` now creates `.env` immediately and writes each value as it is entered (an interrupted setup no longer loses progress), skips prompts already answered on re-run, and its HuggingFace gate instructions point at the correct `speaker-diarization-community-1` model agreement (was the outdated 3.1 URL).
- **`./opentr.sh rebuild-backend` preserves NAS/NVMe storage mounts**: it previously recreated the datastore containers without the NAS overlay, re-pointing them at empty default Docker volumes — the bind-mounted data was never at risk, but the stack behaved as if wiped until restarted correctly. The NAS overlay is now applied by every code path that recreates containers.
- **Out-of-range LLM temperature reported the wrong error**: the range check sat inside the float-conversion `try`, so its message was swallowed and re-raised as "must be a valid number".
- **Production images report their real version**: `/health` and the admin About panel showed `"unknown"` for Docker Hub images because the `VERSION` file was never inside the image build contexts. `Dockerfile.prod`/`Dockerfile.lite`/`Dockerfile.blackwell` now accept an `APP_VERSION` build arg (baked as env), and `scripts/docker-build-push.sh` passes the release version to every backend build.
- **Frontend prod-image healthcheck probes `127.0.0.1`**: under `read_only` container deployments nginx can't enable its IPv6 listener, so the healthcheck's `localhost → ::1` resolution was refused and the container reported permanently unhealthy while serving fine on IPv4.

#### Frontend hardening — issue #284 Phase 3 (A3.x)

- **security:** Closed the last unsanitized `{@html}` interpolation and a `window.open`
  opener-leak class (A3.2). An audit of every `{@html}` call site found one that bypassed the
  existing DOMPurify allowlist, safe only by coincidence (the interpolated value happened to be
  a formatted byte count); i18next's `escapeValue: false` means nothing else was escaping it.
  Also closes reverse-tabnabbing exposure from `window.open` calls missing `noopener`.
- **70 CSS custom properties were referenced across the app but never declared anywhere**
  (A3.x). `var(--x)` with no fallback is invalid at computed-value time, so the whole
  declaration silently drops — 15 sites painted no background at all, plus two more properties
  missing at 11/11 and 13/14 of their reference sites, across both light and dark themes. A
  sweep of every reference against actual declarations found and fixed all 70.
- **WebSocket reconnects synchronized into a thundering herd after any backend restart, and
  stale search responses could clobber a newer query's results** (A3.7). Reconnect backoff was
  un-jittered, so every client dropped by a restart retried on the same grid and hit the server
  as a synchronized burst on each tick; a jittered backoff now decorrelates clients. A second,
  related race let an in-flight search response for an earlier query overwrite the results of a
  newer one the user had already typed.
- **Every production page load ate an unnecessary 404** (A3.8). The app registered a service
  worker that never existed in the production build — the plugin that wrote it during the
  bundle step ran before the static-adapter's final output, which discarded it. Removed rather
  than repaired. The same pass also fixed an unhashed `theme.js` and a version-skew issue
  between built assets.
- **Auth-state test isolation now restores by snapshot, not by hardcoded reset** (#810 partial).
  A shared `teardown_method` in the lockout/session test files was skipped whenever its own
  `setup_method` raised, and otherwise overwrote the cached globals it protects
  (`_redis_client`, `_in_memory_store`, `_store_initialized`, `_last_redis_probe`,
  `_cas_script`, `_cas_script_client`) with a hardcoded default rather than the value observed
  on entry — clobbering whatever a legitimate neighbouring test had left. Extracted into a
  shared snapshot/restore fixture and applied to all five affected files; a real leak surfaced
  in the process (three files reset five of the six globals via `monkeypatch` but omitted
  `_last_redis_probe`, leaving a live timer reading behind for the next test). Does **not**
  close #810 — its CI flake is not reproduced by this mechanism and the underlying failure
  stays open, pointed at a concurrency angle instead.
- **A committed OpenAPI snapshot now gates the CI schema diff** (#798 step 1). `backend/openapi.json`
  is generated by `scripts/generate-openapi.py` and diffed in the existing backend-tests CI job, so
  an accidental breaking API change now shows as a reviewable diff on the PR instead of surfacing
  only when a caller hits it in production. Step 1 only — `/api/v1` and a public stability
  statement remain open.

### Changed

- **Consolidated pipeline scratch volumes** (issue #661): the per-file MinIO-replacement copy,
  the Stage 1→Stage 2 engine handoff WAV, and the diar-native sidecar's own-copy fallback
  previously lived on three separate Docker volumes (`pipeline_scratch`, `transcription-temp`,
  and `diar-native-tmp`) with a fourth in-container overlayfs copy. They now share a single
  `pipeline_scratch` volume mounted at `/scratch/opentranscribe`, split into three namespaces
  (`<file_uuid>/audio.wav`, `engine/<task_id>.wav`, `diar/diar_<hex>.wav`); the engine handoff
  copy is an `os.link` of the per-file copy, so it costs an inode, not a copy. The volume now
  reaches all 8 pipeline-touching workers, including three (`celery-cloud-asr-worker`,
  `celery-embedding-worker`, `backend`) that previously had no mount at all.
  ⚠️ **Upgrade note:** this removes the `transcription-temp` and `diar-native-tmp` volumes and
  changes the diar-native sidecar's mount set. A plain restart is **not** sufficient — an
  already-running `diar-native` container keeps its old mounts and will silently degrade to the
  PyAnnote failover on every request (handoff WAV not found → own-copy write into a directory it
  also can't see → PyAnnote fallback), with no error surfaced. Run
  `docker compose up -d --force-recreate diar-native` (or `./opentr.sh start dev` for the full
  dev stack) after pulling this change.
- **Chat retrieval defaults: `final_chunks` 12 → 40, `max_chunks_per_file` 4 → 12** (#531).
  Measured on two corpora (AMI-81 and ELITR-Bench) against a calibrated answer judge
  (Cohen's κ 0.857): ~1.8–2× the answer-content recall of the old defaults, with negative
  controls (absent topics/speakers correctly refused) intact on every arm and median chat
  latency +13% (~49 s → ~56 s locally). On metered LLM providers the larger excerpt budget
  means proportionally more input tokens per turn; both values remain admin-tunable
  (Settings → Chat) and user preferences can still narrow them. `candidate_pool` (48) and
  reranking (on) are unchanged — a rerank on/off A/B on the current build measured a wash,
  and widening the pool measurably hurt.
- **`DELETE /api/tags/cleanup` now defaults to the caller's own tags.** It previously always
  swept every account's unreferenced tags, while its inspection sibling `GET /api/tags/unused`
  is caller-scoped — so an admin who read the list and then ran cleanup irreversibly deleted
  rows they were never shown. The deployment-wide sweep is still available but must now be
  named *and* acknowledged: `?scope=all_users&confirm=true`, the same double opt-in as
  `POST /api/org-admin/gdpr/erase-organization`. `scope=all_users` without `confirm` is a 400.
  The response gained a `scope` field; `deleted_count` and `message` are unchanged.
  **Breaking for any script or runbook that relied on the wide default** — add
  `?scope=all_users&confirm=true` to preserve the old behaviour. There is no frontend caller.

- **Docs site upgraded to Docusaurus 3.10.2 (#423).** All six `@docusaurus/*` packages are now
  pinned to the same exact version — `@docusaurus/theme-mermaid` was the only one declared with
  a caret, and Docusaurus refuses to build when an official package drifts away from
  `@docusaurus/core`. `@docusaurus/faster` is a separate package as of 3.10 and is required by
  `future.v4: true`, so it is now a declared dependency. The content migration that had blocked
  this: twelve blog posts used `<!-- truncate -->` and seven headings used the CommonMark
  `{#explicit-id}` anchor, both of which MDX rejects; they are now `{/* truncate */}` and
  `{/* #explicit-id */}`, which Docusaurus 3.10's heading plugin reads as the same explicit IDs,
  so every inbound anchor link still resolves (`onBrokenAnchors: 'throw'` proves it at build
  time). `docs-site/README.md` documents the three MDX-only spellings so they are not
  reintroduced.

- **Removed the write-only `reactiveFile` store from the file-detail page (issue #338)**: `frontend/src/routes/files/[id]/+page.svelte` declared `const reactiveFile = writable(null)` — a page-local `const`, never exported — and wrote to it 13 times. Nothing subscribed: no `$reactiveFile`, no `.subscribe()`, no importer. A store with no subscribers does nothing on `.set()`, so all 13 calls were inert, and they actively misled review (a reader sees `reactiveFile.set(file)` after a mutation and concludes the UI will refresh). The real update path is the page's own `file` assignment/invalidation propagating to its children — which is what `frontend/src/components/fileDetail/CLAUDE.md` already documented as the pattern. The store, its 13 writes, the `setReactiveFile` member of `FileNotificationContext`, its 3 call sites in `$lib/fileDetail/notificationHandler.ts`, and the doc comment that described it as the websocket integration point are all gone. `setFile` is untouched — it performs the real `file = ...` assignment and is load-bearing.
- **Backend code-quality overhaul (maintainability, no behavior change)**: a sweep of the FastAPI backend with characterization tests as the regression net. **SQLAlchemy 2.0 typed models** — all 26 model files converted from legacy `Column()` to `Mapped[]`/`mapped_column()`, which let mypy see real column types and drop ~165 errors, and made 257 defensive `int(current_user.id)`-style casts provably redundant (removed); a `pg_dump` before/after diff proved zero schema change. **Blocking I/O off the event loop** — 17 `async` handlers that made synchronous MinIO/OpenSearch calls were either converted to `def` (FastAPI threadpools them) or wrapped in `run_in_threadpool`. **Endpoint dedup** — a message-parameterized `require_resource_owner` helper consolidated 17 copy-pasted ownership checks, a shared `paginate()` helper and an `ErrorHandler.internal_error()` replaced repeated boilerplate, all behavior-preserving and snapshot-gated. **Comprehensive endpoint test coverage** — characterization suites for all 39 previously-untested endpoint modules (~720 new tests across auth, files, speakers, settings, collaboration, and system/admin), with a byte-exact ownership-contract spec; coverage floor ratcheted 35 → 37 %. Celery task DB sessions standardized on `session_scope()`. **UUIDv7 generation** — all primary `uuid` columns now mint time-ordered RFC 9562 v7 identifiers (better index locality than random uuid4) via a small dependency-free generator; backward-compatible (existing rows coexist), with a defensive idempotent migration (`v368`) that converts any legacy `varchar(36)` uuid column to native `uuid` so older deployments upgrade without breaking.
- **In-place storage recovery / re-ingestion**: a new `python -m app.scripts.reingest_minio` registers media objects that exist in MinIO but have no database row — pointing each `MediaFile` at the existing object key (zero copy/duplication) and dispatching the standard pipeline — plus rate-limited yt-dlp metadata-only recovery for orphaned YouTube thumbnails. Built for disaster recovery where media survives but the database is lost.
- **Fresh / isolated deployments**: `./opentr.sh start dev --fresh <name>` runs a fully isolated stack (own compose project + volumes, NAS overlay never loaded) for safe experimentation; explicit `--nas`/`--no-nas` directives replace the silent auto-load; `.opentranscribe-live-data` marker files and a `data-paths` subcommand guard live bind-mounts against accidental cleanup.
- **Frontend modularity, quality & accessibility overhaul (issue #174)**: split the eight oversized Svelte components (`TranscriptDisplay`, `SettingsModal`, the file-detail / speakers / gallery routes, `Navbar`, `UserFileStatus`, `CollectionsPanel` — each 1,400–3,500 lines, ~19,000 lines combined) into focused single-responsibility children under new `transcript/`, `settings/`, `speakers/`, `gallery/`, `navbar/`, `fileStatus/`, `collections/`, and `fileDetail/` folders, with each route/parent kept as a thin coordinator and **no behavior, DOM, or visual change** (the eight shells dropped to ~10,400 lines, ~8,500 lines moved into focused children). Consolidated ~25 duplicated time formatters into `$lib/utils/formatting` (test-locked), extracted the client-side transcript export into a golden-tested `$lib/export` module, centralized `@keyframes` into `styles/animations.css` (with `prefers-reduced-motion`), deduplicated the collections create/edit modals, and added reusable, accessibility-correct UI primitives (`Tabs`, `Dropdown`, `Avatar`, `Badge`, `Chip`, `CopyButton`, `ExpandableSection`, `SearchableSelect`, `ConnectionStatusBanner`) plus a typed `clickOutside`/`apiError`/`focusTrap` toolkit. Stood up a **Vitest** unit/component harness (71 tests across 15 files) and wired **ESLint** (flat config) into pre-commit + CI; added a SvelteKit `+error.svelte` boundary, modal focus-trap / `aria-modal` / return-focus, icon `aria-label`s, and 17 per-folder `CLAUDE.md` docs. Verified per-commit by svelte-check (0 errors/0 warnings), `vite build`, the unit suite, and the live Playwright E2E suite.
- **Frontend type-safety, backend-leverage & resilience (issue #174, follow-on)**: enabled TypeScript `strict: true` and cut explicit `any` from 406→190 occurrences (catch blocks swept to `unknown` behind typed `getErrorMessage`/`getErrorStatus`/`getErrorCode` helpers); added an i18n key-parity checker (`npm run check:i18n`, all 12 locales) wired into CI. Pushed display shaping to the backend (thin-frontend): segments now carry an always-populated `resolved_speaker_name` and the API pre-computes `grouped_segments`, with the client retaining a fallback path so old payloads never break. Surfaced WebSocket reconnect state through a non-blocking status banner, and added an env-gated (`VITE_SENTRY_DSN`) error-reporting hook that is a lazy no-op by default (no dependency added to the home-label bundle).
- **Frontend dev-tooling & regression safety net (issue #174, follow-on)**: a bundle-size analyzer (`npm run build:analyze`, `rollup-plugin-visualizer`, gated so the default build is unaffected), dead-code detection (`knip`) and import-cycle detection (`madge`) wired as report-only CI steps, and removal of 3 orphaned modules they surfaced. Added **axe-core** accessibility assertions (baselined so only new serious/critical violations fail) and **Playwright visual-regression** screenshot baselines (light + dark, 4 primary surfaces) to the E2E suite, plus backend serializer unit tests for the new pre-shaped fields.
- **Unified upload finalization across both ingest paths**: the legacy multipart and presigned `/complete` routes now share one post-commit dispatch tail (`dispatch_upload_pipeline`: resolve per-file Whisper model → fire thumbnail → dispatch the transcription pipeline). This eliminated the hand-copied duplication that had let the two paths drift (the missing-thumbnail and missing-validation gaps). Extracted-audio uploads (client-side audio extraction) were also moved onto the presigned path with a legacy fallback, so all browser uploads share one consistent ingress. The dead `X-Extracted-Audio` header (never read by the backend; source metadata flows via the `extracted_from_video` body field) was removed.
- **Bulk subtitle export is now async + presigned**: `POST /api/files/bulk-export` (synchronous ZIP streamed through the API) is replaced by `POST /api/files/bulk-export/prepare` (returns a `job_id`) plus the SSE stream `GET /api/files/bulk-export-stream?job=<id>`. The ZIP is built on the `download` Celery worker, stored in MinIO, and delivered to the browser as a short-lived presigned URL — the API never proxies the archive bytes. This keeps bulk exports robust under concurrent users, backlog, and larger-than-expected batches, and reconnect-safe: a dropped EventSource still receives the result.
- **Media downloads moved off the API request path**: `POST /api/files/{uuid}/prepare-download` returns a ready presigned URL for passthrough/cache hits, else enqueues ffmpeg work; `GET /api/files/{uuid}/download-stream` is an SSE endpoint that pushes progress and the ready URL and re-checks the cache on reconnect. Media bytes now always stream directly from object storage (Range-capable), never through API container memory.
- **Presigned media URL lifetime raised to 6 hours** (`MEDIA_URL_EXPIRE_SECONDS` 300→21600) so a single URL outlives long viewing/labeling sessions of multi-hour files (previously 403'd mid-playback).
- **Engine Configuration admin UI trimmed to runtime-safe settings only**: removed `gpu_split` (deployment topology — hangs tasks without the `--profile gpu-split` workers), `precompute_vad` (unimplemented stub), and `shared_volume_path` (internal infra) from the admin API and panel. They remain env/deployment config. The panel now shows transcriber/diarizer backend plus the boundary controls.
- **Engine Configuration panel fully internationalized**: all infrastructure keys (titles, backend labels, Save/Reset/Saved, DB/Env/Default source badges) translated across all 12 locales at full key parity. The ASR provider dropdown now flags experimental/untested providers inline.
- **Single canonical `purge_media_file` for all delete paths**: every delete path (interactive single/force/bulk, N-day retention, orphan cleanup) now routes through one implementation that removes storage artifacts (original + thumbnail + derived cache), OpenSearch data (speakers v3/v4, transcript, chunks, summaries), the DB row, Redis state, and empty clusters — eliminating drift where retention deletes left the derived cache and orphaned data behind.
- **nginx**: dedicated no-buffering location for the SSE download/bulk-export streams (defined before `/api/`); the `/s3/` MinIO proxy brought to parity with `proxy_buffering off` + `proxy_max_temp_file_size 0` + extended timeouts for large presigned downloads.
- **Download spinner accuracy**: processed downloads now use `fetch()` so the button holds its "Processing…" state for the real ffmpeg duration, and backend errors surface as toasts; loading skeletons aligned with the search and profile layouts.
- **Dependencies**: `speechmatics-python` → `speechmatics-batch`; added `meeteval`, `presidio-analyzer`, `presidio-anonymizer`, `gliner`, `detoxify`; bumped `uvicorn`, `qrcode[pil]`, `onnx`, `yt-dlp`, `sentence-transformers`, `google-cloud-speech`, and `mypy`. Frontend dependency bumps (`@typescript-eslint`, `vite-plugin-pwa`, `devalue`; svelte pinned to avoid a 5.56.x parser regression) and `npm audit fix` to 0 vulnerabilities. CI action bumps (codeql, setup-python, cache, upload-pages-artifact, setup-buildx, anchore/scan). Dependabot reconfigured to weekly grouped updates (one frontend + one backend PR). July 2026 refresh: ~42 backend bumps (fastapi capped `<0.137` — 0.137+ breaks templated-route labeling in the observability middleware, tracked follow-up; presidio pins constrain numpy `<2.5` and cryptography `<47` transitively) and 12 frontend bumps (axios 1.18.1, dompurify 3.4.11, SvelteKit 2.69) with known-breaking majors held by policy (`@eslint/js` 10, `@types/node` 26, torch/torchaudio managed by hand, typescript-eslint trio pending the eslint 10 migration); CI + tooling aligned to the Python 3.13 runtime.
- **Model-aware Whisper batch sizing**: `_get_optimal_batch_size(model_name)` now caps batch at empirically validated thresholds per model and GPU class (from the Phase B VRAM study), replacing over-aggressive defaults (e.g. 32 on an A6000) that burned VRAM for no throughput gain (throughput plateaus at batch≈8).
- **GPU concurrency auto-detection recalibrated**: the `GPU_CONCURRENT_REQUESTS=auto` formula changed from `(vram−6000)//1000` (cap 4) to `(vram−7000)//4000` (cap 12), based on a measured ~7 GB warm baseline + ~4 GB/task — an RTX A6000 now runs up to 10 concurrent transcriptions (was capped at 4).
- **Diarization embedding batch pinned at 16**: the per-run VRAM-budget knobs were replaced by a fixed `EMBEDDING_BATCH_SIZE = 16` that forces the fork's auto-scaler off (`PYANNOTE_FORCE_EMBEDDING_BATCH_SIZE=16`), giving a predictable ~1 GB peak so ~25 diarization pipelines fit on an A6000.
- **Eliminated duplicate upload I/O**: the source file was previously fetched from MinIO up to four times per video. Waveform now reads the preprocessed 16 kHz WAV (~10× smaller), metadata extraction runs `ffprobe` against the presigned URL (reads ~1 MB of container headers via `extract_media_metadata_from_url`) instead of re-downloading, and same-host workers hand off the WAV via a shared scratch volume (atomic rename + hard-link) with a MinIO fallback for multi-host.
- **Deferred thumbnail + full-document indexing off hot paths**: thumbnail generation (3–8 s FFmpeg) now dispatches to a task after the DB commit, and full-document transcript indexing moved onto the embedding worker, so completion fires sooner.
- **URL-ingest (yt-dlp) speed parity**: YouTube/URL ingestion now mints the task_id at entry, threads timing markers, computes imohash for dedup, defers the thumbnail FFmpeg to the queue, and runs preprocess sub-stages in parallel — matching the direct-upload fast path.
- **Upload critical-path compressions**: a single DB commit on intake (flush instead of double commit/refresh), streaming magic-byte validation (validate the first chunk before reading up to 50 GB), and a duplicate short-circuit on the legacy POST path before reading bytes.
- **Pandas removed from the diarization path**: `diarizer` / `speaker_assigner` / `reprocess` refactored onto a numpy-backed `DiarizeResult` dataclass.
- **Tunable infra knobs**: SQLAlchemy pool now configurable (`DB_POOL_SIZE` default 20, `DB_MAX_OVERFLOW` default 40, was hard-pinned 10/20); MinIO large uploads use 64 MiB multipart parts; OpenSearch refresh is suspended during large bulk loads (`SEARCH_LARGE_TRANSCRIPT_CHUNKS` default 500); download worker concurrency default raised 3→5.
- **Reference-counted frontend scroll-lock utility**: a new `src/lib/scrollLock.ts` (`lockScroll` / `unlockScroll` / `resetScrollLock`) replaces ad-hoc `document.body.style.overflow` toggling across modals and panels, fixing races where one modal closing unlocked the body while another was still open.
- **Datastore healthcheck grace periods (`start_period`)**: postgres, minio, and opensearch each gained a 60 s healthcheck `start_period` (retries 5→10/20) so a slow first-init on a large bind-mounted data dir (cluster create + WAL, bucket/IAM reconciliation, JVM boot + shard recovery) doesn't cross the retry budget, get marked unhealthy, and abort every `depends_on` service. The redis healthcheck was tightened (timeout 30s→5s, retries 50→10), and the GPU/CPU/embedding/model worker `start_period`s were raised 40s→120s to cover cold model preload + first-run HuggingFace download.
- **`celery-nlp-worker` now waits on `backend: service_healthy`** like every other worker (was `depends_on: [postgres, redis, minio, opensearch]` by start order only), so it can no longer race the schema before migrations have applied on first start.
- **`./opentr.sh start`/`reset` now block on health (`up -d --wait --wait-timeout 700`)**: a container that is created but never becomes healthy now surfaces as a non-zero exit with `ps` + recent logs, instead of the old optimistic "✅ Services are starting up." The success message changed to "✅ Services are up and healthy." `opentr.sh` also adopted `set -uo pipefail` (with the genuinely-optional `.env` vars pre-defaulted).
- **`./opentr.sh` worker lists completed**: `restore`, `restart-backend`, and the worker stop/start lists now include `celery-redaction` and `celery-cloud-asr-worker` (previously omitted, so those workers weren't stopped before a DB restore or restarted with the backend). The bench flow replaced blind `sleep`s with a deterministic backend-health poll.
- **`reset prod --build` forces no-pull at `up` time** (`--pull never`), matching `start prod --build`, so a locally-built image isn't clobbered by a Docker Hub pull when a `build:` context is also present (`pull_policy: never` isn't reliably honored in that case).

- **Backend overhaul — bugs caught by the new characterization test suite**: the ~720-test endpoint-coverage program (see Changed → "Backend code-quality overhaul") surfaced and fixed several latent defects. Malformed UUIDs on `DELETE /files/{uuid}` and on ten `speaker_clusters` routes flowed straight into a `uuid`-typed `WHERE` clause, producing an unhandled **500 plus a poisoned request transaction** instead of a clean 404 — now guarded. `list_speaker_profiles` wrapped its body in a bare `except` that **masked an intentional 403 as a 500** when filtering by another user's collection. The topics retroactive-auto-label status endpoint **500'd when Redis was unreachable** instead of degrading. Two routes were dead/unreachable and removed: `GET /api/llm/providers` (always 500 — called a nonexistent method) and `GET /api/files/analytics` (shadowed by the UUID-typed file route). A test-only defect was also fixed: API tests that dispatched Celery tasks were publishing into whichever Redis answered on the host's default port — `SKIP_CELERY` now covers the dispatch path.
- **Anonymous page loads triggered a spurious logout cascade**: since the httpOnly-cookie auth migration, the SPA's `initAuth` probed `/auth/me` on every page load; for anonymous visitors that guaranteed a 401 console error, fired a pointless `POST /auth/logout`, and — worst — `abortAllRequests()` cancelled the login page's own `getAuthMethods` fetch, so PKI/Keycloak/LDAP buttons could silently fall back to defaults. New `GET /api/auth/session` probe returns 200 for everyone (`authenticated` / `refreshable` flags), `initAuth` restores expired sessions silently via the refresh cookie instead of bouncing to login, and `fetchUserInfo` no longer has logout side effects.
- **Gallery hover-prefetch 404s for non-playable files**: hovering (or landing with the cursor over) a gallery card for a file in `error`/`processing` status prefetched a video stream URL that can't exist, logging a console 404 on every gallery visit. Prefetch now skips the stream URL unless the file is `completed`.
- **Flower healthcheck always unhealthy**: the flower service inherited the backend image's Docker HEALTHCHECK (API on :8080, which flower doesn't serve). A flower-specific compose healthcheck now probes its own unauthenticated `/flower/healthcheck`.
- **Dev-stack auth security limits vs the e2e suite**: the dev overlay (`docker-compose.override.yml`, never loaded in prod) now relaxes the per-IP auth rate limit and account-lockout threshold (`DEV_*`-tunable) so the 270+-test Playwright suite isn't throttled or lockout-poisoned; production keeps the strict `.env` defaults. E2E negative-login tests also switched to a nonexistent account so they can never lock the real admin account.
- **Thumbnails missing on presigned uploads + live gallery update**: video files uploaded via the presigned path (`/files/prepare` → direct MinIO PUT → `/files/complete`) never got a thumbnail because the dispatch lived only in the legacy multipart handler, so gallery cards stayed blank. `/files/complete` now dispatches thumbnail generation (extracted into a shared `dispatch_thumbnail_for_video` / `dispatch_upload_pipeline` used by **both** ingest paths), and `generate_thumbnail_task` emits a `file_updated` WebSocket event with a presigned `thumbnail_url` so the card swaps in the thumbnail **live during processing** instead of only on a full refresh.
- **Orphaned PENDING rows from failed presigned PUTs**: if the browser's direct-to-MinIO PUT never completed, `/files/complete` returned 400 but left a stuck PENDING row in the gallery. It now deletes the orphaned row (parity with the legacy path's failure cleanup).
- **Latent Redis pub/sub subscriber death (broke ALL realtime notifications)**: the WebSocket notification subscriber died on the first idle read timeout and never recovered, silently breaking transcription progress and all WebSocket updates. It now runs in a supervised reconnect loop with exponential backoff, treats idle `get_message` timeouts as benign, and uses `health_check_interval` + socket keepalive.
- **Video player presigned-URL refresh interval**: the file-detail and search-preview players refreshed the presigned playback URL on a hardcoded 5-minute timer regardless of the URL's real lifetime (`MEDIA_URL_EXPIRE_SECONDS`, 6h by default), needlessly re-fetching and re-setting the video `src` mid-playback. The players now use the URL's actual expiry returned by the backend.
- **Speechmatics diarization**: the deprecated `speechmatics-python` SDK returned transcripts with no speaker labels; migrated to `speechmatics-batch` (async `AsyncClient`, `submit_job`→`wait_for_completion`, parsing `results[].alternatives[0].speaker`). Speaker labels are now returned correctly.
- **AssemblyAI + Gladia end-to-end**: AssemblyAI switched to the required `speech_models` list and trimmed to working models; Gladia upload fixed to send a filename + content-type multipart part.
- **pyannote.ai transcription parsing**: word tokens are keyed `"text"` (the parser read `"word"`, returning empty words) — fixed, with API-body error surfacing added.
- **MinIO `delete_prefix`**: used the wrong `DeleteError` attribute (`.object_name`) that would raise `AttributeError` while logging a failed bulk delete — corrected to `.name`.
- **Derived-cache orphan leak**: `delete_media_file` now clears the file's derived cache and audio variants (not just video).
- **mypy 2.x strictness**: widened `upload_file_to_storage` to accept `bytes | bytearray`; annotated `.first()` results in `auto_label_service`.
- **Scratch volume ownership**: the `pipeline_scratch` named volume was root-owned while workers run as UID 1000, so `is_scratch_available()` returned False and every upload silently fell back to MinIO, defeating the shared-memory handoff. `./opentr.sh` now chowns it to 1000:1000 (and `rebuild-backend` also rebuilds `celery-cloud-asr-worker`).
- **Split-stage path leaks**: plugged a WAV cleanup leak and sanitized the `task_id` filename in the split-stage path; plumbed `asr_model` through `diarize_gpu_task`; tightened the Whisper→diarization handoff cleanup.
- **First-init datastore race left containers stuck "Created"**: on a fresh start against a large bind-mounted data dir, a slow datastore init crossed the healthcheck retry window, compose marked the datastore unhealthy, and every `depends_on` service was aborted before it ever started (symptoms: containers stuck `Created`, "relation does not exist" against a half-built schema). Fixed by the healthcheck `start_period` grace periods (see Changed) and by dropping the legacy `init_db.sql` mount from the NAS overlay — schema is built by Alembic/Python on backend startup, and the redundant init script only slowed the first boot that triggered the race.
- **Several broken deployment types repaired**:
  - **gpu-split**: the `gpu-transcribe` / `gpu-diarize` workers had no image/build in the dev or prod overlays, so `--with-gpu-split` couldn't start them. Added image/build/volumes (mirroring `celery-worker-gpu-scaled`) to `docker-compose.override.yml` and `docker-compose.prod.yml`, plus the new `docker-compose.gpu-split.yml` reservation overlay; `CUDA_VISIBLE_DEVICES` for both split workers fixed to `0` (the reserved card's in-container index).
  - **offline & bench**: both were missing the required `celery-redaction` service (redaction detection runs on every transcript), so those stacks would never process redaction. Added it to `docker-compose.offline.yml` (with HF cache + `HF_HUB_OFFLINE=1`) and `docker-compose.bench.yml`.
  - **lite**: the cloud-ASR worker was defined as a brand-new `celery-cloud-worker` service (duplicating ~30 hardcoded env vars that drifted from the base, plus referencing a bad `external` network) instead of overriding the base `celery-cloud-asr-worker`. Renamed to override the base service and inherit its connection/credential env, and removed the broken external-network block.
  - **pki-dev**: documented and fixed the compose chain (the dev override is required for the non-frontend/backend services and the shared network), resolved a host-port clash with Vite/docs (PKI plain-HTTP now publishes on `PKI_HTTP_PORT`, default 5187; mTLS stays on `PKI_HTTPS_PORT`/8443), and removed the stray private bridge network so it joins the stack's default network.
- **`pipeline_scratch` cross-worker handoff missing on several services**: the scaled GPU worker (override/prod/offline) and the GPU-split workers lacked the `pipeline_scratch:/scratch/opentranscribe` mount that the other transcription workers use to read the CPU-staged preprocessed WAV. Without it the worker can't see the handoff and silently falls back to re-downloading each file from MinIO. Mount added everywhere a transcription worker runs.
- **Aux overlay networks (ldap/keycloak/smb) hardcoded the project name**: the test-IdP overlays joined an `external` network literally named `transcribe-app_default`, so they failed to attach for any clone whose compose project name wasn't `transcribe-app`. Replaced with the project-agnostic `default` network named `${COMPOSE_PROJECT_NAME:-opentranscribe}_default`.
- **Setup-script LLM API keys silently discarded**: `setup-opentranscribe.sh` wrote LLM keys with `sed` patterns that targeted commented placeholder lines (`# OPENAI_API_KEY=...`); when the line wasn't in the expected commented form the substitution was a no-op and the key was lost. Rewritten to use an `_upsert_env` helper that sets the value whether the key is present, commented, or absent.
- **Dead LLM display-name helpers removed** (#897): `getProviderDisplayName`/`getProviderDefaults`
  had no remaining callers after the LLM provider settings consolidation; deleted rather than
  left for a future contributor to wonder whether they were load-bearing.
- **CI: docs build now gated behind a PR check** (#793): `deploy-docs.yml` previously ran the
  Docusaurus build only on push to master, so a break was caught by a failed deploy after merge
  rather than before — the docs site is built into a published image. It now also builds (never
  deploys) on `pull_request`, path-filtered to `docs-site/**`; deliberately advisory rather than
  a required check, since a path-filtered required check that doesn't fire reads to GitHub as
  satisfied, not absent.
- **CI/deps hygiene** (#792): `backend/Dockerfile.prod`'s previously-unpinned `denoland/deno:bin`
  base image is now pinned; `.github/workflows/dependabot.yml` gained a `docker` entry for the
  root directory, so images pinned directly in the root compose files (postgres, minio, redis,
  opensearch) are now watched for updates; the `nvidia/pytorch` Dependabot ignore's stated reason
  was stale and has been corrected to the constraint that is actually still true (a base-image
  bump needs validation on real Blackwell hardware, which CI cannot do).
- **Docs homepage comparison table and hero copy re-verified against the shipped product**
  (#758): every claimed row was re-checked against the current codebase rather than assumed —
  nothing claimed is gated behind a default-off flag, and nothing claims multi-replica/horizontal
  backend scaling (which is unsupported). The hero tagline was rewritten from a feature list to
  an outcome-and-effort framing.
- **Coverage documentation correction finished** (#789): an earlier PR corrected two of four
  sites describing backend test coverage as "report-only" but missed
  `docs/CONTRIBUTING.md`, which still claimed no enforced threshold existed —
  `backend/pyproject.toml`'s `fail_under = 37` is in fact a hard, enforced (ratcheting) gate.
  Corrected; does not change the coverage floor itself.

### Performance

- **On the native diarization engine, transcription and diarization now run concurrently
  instead of back-to-back** (`max(transcribe, diarize)` instead of the sum) — measured
  87.8s → 50.3s (43% faster) on a 66.5-minute test clip, byte-identical output verified.

#### Backend request-path hardening (issue #284 Phase 2 — A2.4–A2.8)

- **Blocking work no longer runs on the event loop**: ~30 API handlers were declared `async def` with no `await` anywhere in their bodies — only synchronous SQLAlchemy, Redis reads and Celery dispatch — so each one held the asyncio loop for the whole request and stalled every other request the process was serving, WebSocket traffic included. They are now plain `def`, which FastAPI dispatches to Starlette's threadpool: **all 13 collection handlers, all 8 topic handlers, the 9 async task-system handlers** (plus their nested `BackgroundTasks` callables), and **`POST /files/process-url`**, whose body runs yt-dlp's synchronous `extract_info` — a full metadata fetch against YouTube/Vimeo/… that can take tens of seconds. Responses, status codes and payloads are unchanged; a new AST-based test fails the build if an awaitless `async def` handler reappears in those modules.
- **Speaker merge and profile rename return immediately**: `POST /speakers/{uuid}/merge/{target}` used to average both voiceprints in OpenSearch, clear the MinIO video cache for both files, delete the source document, recompute *each* profile's consolidated embedding (one kNN read per profile member) and refresh analytics for both files — **9+ OpenSearch round trips minimum, ~17 ms each measured against the dev cluster** — all before answering. That tail now runs in a new `process_speaker_merge_background` Celery task on the CPU queue. `PUT /speakers/{uuid}` with `profile_action="update_profile"` likewise deferred its per-linked-speaker OpenSearch fan-out to the existing speaker-update task, and its duplicate profile-embedding recompute (the background task already performed the identical recompute) was deleted. Postgres stays synchronous in both paths, so responses remain authoritative.
- **Media-file formatting validates once**: `FormattingService.format_media_file` ran two full Pydantic passes plus a dump per row (~200 validations for a 100-item gallery page); it now validates once and applies the pre-formatted display fields with `model_copy(update=...)`. Measured **7.02 ms → 4.92 ms median per 100-row page (−30%)** with byte-identical JSON output. `format_transcript_segment` was measured too and deliberately left alone — the same change there was inside the noise (44.6 → 44.2 ms per 1000 segments).
- **Upload prep batches its lookups**: `add_file_to_collections` and `add_tags_to_file` issued two queries per named collection/tag. Both now resolve with `IN (...)`: **6 collections 12 → 2 SELECTs**, **5 tags 10 → 3**, and 20 tags still costs 3. The same helpers back yt-dlp playlist ingestion and watch-source auto-import, which call them once per imported file.

#### Frontend request-path & bundle hardening (issue #284 Phase 2 — A2.1-A2.3)

- **Locale bundle no longer ships every language to every visitor**: locale data was
  static-imported into one ~2.1 MB (527 KB gzip) chunk sitting in the entry graph, so every
  visitor downloaded every language to read one. Locales now load per-language, fetched on
  demand and merged in before rendering starts (no flash of unstyled content, since rendering is
  already gated behind locale initialization). Measured first-paint JS (entry + layout + home
  route): **4,283,527 B → 2,089,254 B raw (−51%), 1,120,007 B → 591,848 B gzip (−47%)**, plus one
  lazily-fetched ~242 KB locale chunk.
- **Transcript reading-progress no longer re-queries the DOM on every scroll event**: an
  unthrottled scroll handler ran a full-list DOM query plus a forced-layout read on every event.
  Replaced with an `IntersectionObserver` over the same rows (no scroll listener, no DOM query,
  no forced layout); both segment lists are now keyed, fixing a second latent bug where unkeyed
  pagination re-patched every row instead of appending and could attach edit/highlight state to
  the wrong segment.
- **The FFmpeg client-side wrapper no longer loads on every gallery visit**: it was
  static-imported into the home-route bundle for an opt-in, rarely-used video→audio extraction
  path. Now a dynamic import behind first use, in its own 13 KB chunk.
- **Video-file hashing during audio extraction moved off the main thread**: extraction had its
  own hashing call on the whole file buffer — on the largest files the app accepts (up to 15 GB
  video), risking an allocation failure and freezing the tab for the hash duration with no
  progress indication. Now reuses the existing worker-based hashing path uploads already use.
- **Long transcripts skip layout/paint for off-screen rows**: `content-visibility: auto` on
  transcript segments, chosen deliberately over JS windowing so infinite-scroll, search-scroll-to,
  seek-to-playhead and highlight-flash keep working unchanged.

#### Other

- **Backend read-path query reduction (measured)**: the new `db_queries_per_request` instrumentation surfaced duplicate queries on hot paths, which were then eliminated — file detail **18 → 11** queries (−39%) and the segments endpoint **13 → 6** (−54%). The dominant win was the content-redaction admin policy load going from 8 sequential `get_setting` SELECTs to a single batched `get_settings_map` SELECT (it runs on every transcript read), plus `selectinload`/`joinedload` on the speaker-and-profile relationships. `EXPLAIN` confirmed every hot lookup is already indexed, so no new index was warranted.
- **In-process settings cache**: a TTL cache (`SETTINGS_CACHE_TTL`, default 30 s) fronts `SystemSettings` reads with bust-on-write across every writer; **Redis read-side caching** is enabled for the tag list (the one provably-safe, user-keyed surface) with a full invalidation audit that also closed previously-missing tag/speaker cache-busting on several mutation paths. Cache hit/miss is exported as `cache_operations_total`.
- **Settings reads batched app-wide**: `get_settings_map` (one SELECT for N keys) adopted in the redaction, backup, watch, user-settings, and engine config paths.
- **Backend Docker image slimmed ~820 MB** (9.68 GB → 8.86 GB): removed `triton` (~540 MB) and the `gcc`/`g++` toolchain tied to opt-in `torch.compile` (~150 MB) from the runtime stage, dropped `pytest` from runtime requirements, and removed the direct pandas dependency.
- **Removed the TensorRT pip dependency + `LD_LIBRARY_PATH` entry (−4.5 GB)**: the Phase 6.3 TensorRT execution-provider experiment never produced an end-to-end win (per-shape engine-rebuild storms on pyannote), so the image returned to its pre-spike size. The ONNX Runtime CUDA EP is retained.
- **ONNX Phase 6.2 — CPU execution-provider integration**: the one shipping ONNX win, giving 1.87–2.12× on the CPU-only tier (the CUDA / CoreML / TensorRT EPs regressed and were not shipped).
- **Measured end-to-end throughput (engine benchmark)**: with this release's pipeline work, a single RTX A6000 sustains **45.9× aggregate realtime** at concurrency 4 on a bursty mixed corpus (~12× per file), and a dual-A6000 host clears a 58-hour mixed corpus in **~43 minutes (81.3× aggregate realtime)**. The concurrency-4 plateau is tail-limited (a few long files dominate the tail), not a compute ceiling. Full sweeps and methodology: `docs/BENCHMARK_RESULTS.md`.
- **Local diarization accuracy ties the best commercial engine**: on the hand-labeled reference clip, the local pipeline with the default-on boundary smoother reaches **0.27% WSER at ~41× realtime** — tied with the best of six commercial cloud engines (Gladia) and ahead of AssemblyAI, Speechmatics, AWS Transcribe, pyannote.ai, and Deepgram, offline and free (`docs/diarization-boundary-results/cloud-comparison.md`).

### Removed

- **Legacy byte-proxy media endpoints (breaking change)**: the deprecated `GET /api/files/{uuid}/video`, `/simple-video`, `/content`, `/download`, and `/download-with-token` endpoints have been removed. All media now streams directly from object storage via short-lived presigned MinIO URLs — playback uses `GET /api/files/{uuid}/stream-url` and downloads use `POST /api/files/{uuid}/prepare-download` (file-detail dropdown). Presigned URLs support HTTP range requests natively, so video seeking is unaffected. `GET /api/files/{uuid}/thumbnail` is retained as a resilient fallback for when presigned thumbnail minting fails. External API consumers that linked the removed routes should switch to the presigned-URL endpoints.
- **Engine Settings keys `gpu_split`, `precompute_vad`, `shared_volume_path`** removed from the admin API/panel (now env/deployment-only or unimplemented).
- **Per-GPU diarization VRAM-budget env vars** (`DIARIZATION_VRAM_BUDGET_MB`, `DIARIZATION_MIXED_PRECISION`, `DIARIZATION_ONNX_CPU`) removed, superseded by the fixed batch-16 policy.
- **`docs/performance-whitepaper/` untracked** (main.tex + main.pdf): WIP pending human review; remains on disk and in `.gitignore`.

### Security

- **Raw exception text no longer reaches users on a failed upload** (#786, #841, #843).
  `error_categorization_service` interpolated the caught exception into `user_message` in every
  `_handle_*` branch, and two bare-except fallbacks in `audio_processor` re-embedded `str(e)` —
  the source of `/tmp` path disclosure on a failed preprocess. Every `user_message` and
  suggestion is now a fixed sentence; the raw text survives only in the ERROR log and
  `media_file.last_error_message`. Two misclassifications went with it: a video with no audio
  track (ffmpeg fails on the *output* side with `does not contain any stream`) and a zero-byte
  upload were both reported as "corrupted"; each now gets its own honest reason.
  `MediaFile.error_category` was renamed `error_reason` on the wire — see
  [Breaking Changes](#breaking-changes).

- **A whole class of exception echo was invisible to the leak scanner, and is now swept and
  gated** (#914). The AST taint scanner tracked assignments but not
  `container.append(str(e))` returned later, so those sites could not be found by construction.
  Six response-bound leaks were closed, disclosing — variously — MinIO/boto3 endpoints, the
  **broker URL including its password**, host filesystem paths, the OpenSearch cluster URL, and
  raw SQL with bound parameters. The worst was not a display leak at all: `llm_service`
  serialized the error text into the *combiner prompt*, making the provider `base_url` an
  egress event. Each fix keeps the facts a caller needs (which file failed, which object to
  re-mirror, the erasure subject id) and drops only the interpolation, with a sentinel test
  asserting that survival so a later "cleanup" cannot quietly remove the capability.

- **`/api/search` and the directory endpoints are rate-limited; account enumeration is closed**
  (#822, #904). Both routes previously had no limit at all, and any authenticated user could
  enumerate every account in their tenant. Limits are keyed per user-or-IP.

- **GDPR erasure audit records now agree on who did what to whom** (#828, #443). Four emitters
  across `gdpr_erasure_service` and `erasure_ledger_service` disagreed about whether `user_id`
  held the actor or the subject — the pre-#443 defect, reproduced. All four now record
  `user_id` = ACTOR and `target_user_id` = SUBJECT, and both `/audit-logs` read paths were
  corrected to match. A second, separate defect surfaced alongside it: `POST
  /admin/users/{uuid}/unlock` carried its target only in `details.target_user`, a UUID string
  invisible to `query_audit_logs`.

- **Linking an external identity now converts a local account's `auth_type`** (#912). A local
  account given an `oidc_subject`/`ldap_uid`/`pki_subject_dn` resolved through the provider-id
  login branch while `auth_type` still told every other consumer it used a local password. The
  conversion is guarded so an already-external account is never demoted between two external
  methods, and the external-email remedy now symmetrically refuses a local target.

- **A quarantined file's identity could still leak over a live WebSocket push** (#908). Read
  surfaces have hidden a taken-down file from non-admins since the takedown/quarantine work
  landed (`exclude_quarantined`/`is_hidden_for`), but the notification funnel had only one
  guarded chokepoint (`notification_service.send_task_notification`) — a full AST-verified
  inventory found 20 other `send_ws_event` call sites across the transcription pipeline,
  speaker plane, and file-creation paths that carried a filename/title/thumbnail/speaker
  display name with no quarantine check at all, plus 4 sites that published to the WebSocket
  Redis channel directly, bypassing that primitive entirely. A new
  `send_ws_event_for_file(user_id, type, data, *, file_id=… | file_uuid=… | file_uuids=…)`
  wrapper and two new `takedown_service` predicates (`is_notification_suppressed_for_uuid`,
  `filter_suppressed_file_uuids`) close every one of them, a raw progress-notification path
  (`video_processing_service.py`) is now gated inline, and an AST structural test
  (`test_ws_event_quarantine_discipline.py`) fails the build on any future unguarded call site.
  Two related findings from the same inventory pass: admin-migration progress/completion events
  (which include a `failed_files` UUID list) fell back to account id 1 whenever no requesting
  admin was known, misdirecting them to whichever account happens to hold that id; and
  `POST /speakers/{uuid}/verify` / `.../confirm-gender` resolved their target file with no
  quarantine check at all, so a non-admin who already knew a speaker's UUID could mutate it on
  a file their own file list no longer shows.
- **Export lock was enforced for subtitles only** (#673). `export_locked` gated the subtitle
  path while every other transcript export format ignored it, so an admin lock could be
  walked around by choosing a different format. It is now enforced for every format, and the
  owner's reveal state is threaded into the export request rather than re-derived.
- **Transcript segment update accepted arbitrary fields** (#722). The endpoint let a client
  rewrite the row's primary key. Mutable fields are now allow-listed.
- **LLM connection-test and model-discovery handlers were unauthenticated outbound fetchers**
  (#676) and are now rate limited.
- **Deleting a user left their objects behind** (#695, #689). Object storage and avatars are
  now reclaimed on user deletion, and admin user-deletion no longer bulk-deletes `MediaFile`
  rows without the accompanying storage cleanup.
- **nginx hardening** (#668): `robots.txt` and `X-Robots-Tag` are now served so a
  reverse-proxied install is not indexed by default.
- **Release scanning could report a pass over an image it never scanned** (#681). The scan
  stage passed when its repository list could not be derived, and only pulled
  `--platform linux/amd64`, so a multi-arch index could publish with an unscanned leg. Every
  published container is now scanned on every architecture leg.
- **security:** Gladia's `result_url` — a value the vendor's own API returns in its response and
  is then polled up to 720 times over ~2 hours, with the user's API key attached — was fetched
  unconditionally, with no SSRF validation and no redirect protection. The existing SSRF guard
  (#594) validated only the configured `base_url`, once, at construction; a self-hosted/private
  `base_url` (`ASR_ALLOW_PRIVATE_ENDPOINTS=true`) or a merely misbehaving server could point
  `result_url` anywhere, leaking the API key and reaching internal services or cloud metadata
  endpoints, and none of the outbound calls passed `allow_redirects=False` either, so even a URL
  that passed validation could redirect to an internal target after the check. Mirrors the
  pattern `llm_service.py` already uses for the identical bug class (#444): every outbound call
  now goes through `resolve_pinned_target()` plus a pinned session and `allow_redirects=False`,
  with `result_url` validated immediately after being read from the job-creation response —
  before the poll loop starts — so a blocked URL now raises immediately with a clear reason
  instead of retrying up to 720 times into a generic timeout.
- **security:** A search-result snippet's redaction masking had no path for the `custom` word
  category at all — custom words were matched only per highlight fragment, so a configured
  custom redaction word split across a `<mark>` tag boundary (e.g. a highlighted partial match)
  never appeared intact in either fragment and leaked verbatim into the search preview.
- **security:** A watch source's local-upload path-traversal guard fell back to comparing the
  watch root against itself whenever the destination's parent directory didn't exist yet —
  trivially true regardless of where the destination actually pointed — allowing a crafted
  remote path with a not-yet-existing nested parent to write an arbitrary file outside the
  configured watch root.
- **security:** A configured MediaCMS media-source hostname bypassed SSRF protection via DNS
  rebinding. The hostname validator never resolved DNS, so `169.254.169.254`, `127.0.0.1`,
  private IPs, and `metadata.google.internal` all passed as a valid host for any authenticated
  non-admin user. It now routes through the canonical `is_safe_url`, plus a defense-in-depth
  check at every outbound request. A separate defect in the same integration let its three
  outbound requests (login, media-info, download) follow an HTTP redirect after that validation
  passed, so a registered media source could 302 the real request to an internal target; it now
  uses the same `resolve_pinned_target` + pinned session + `allow_redirects=False` pattern the
  LLM service already used correctly.
- **security:** Two more SSRF gaps survived the original outbound-URL hardening. The guard
  validated a URL's resolved address but then let the actual outbound request follow redirects
  unpinned, so a public URL that redirected to `169.254.169.254` still reached cloud instance
  metadata; and RFC 6598 carrier-grade-NAT addresses (`100.64.0.0/10`) were classified as
  neither private nor global, so they passed the check either way. Outbound requests are now
  pinned end-to-end using the already-validated address, and the CGNAT range is now correctly
  treated as private.
- **security:** `allow_private=True` silently disabled the SSRF guard's cloud-metadata block
  entirely, rather than only widening the allowed address range as documented. Reachable at
  login time: OIDC discovery-document/JWKS fetching sets this flag, so an OIDC provider (or an
  admin's "Test connection") pointed at `169.254.169.254/latest/meta-data/` would dial instance
  metadata and wait out a 10-second timeout instead of being refused outright.
- **security:** A quarantined (DMCA/legal-hold) file's data kept leaking through surfaces the
  original quarantine work missed, even though the file itself 404s everywhere else:
  `GET /files/metadata-filters` and `/search/filters` facet aggregations both returned
  language/format/codec/date/size values drawn from quarantined files to any user (including,
  for search facets, the file's own owner); comments on a quarantined file were fully readable
  and editable; the speaker listing and cross-media-occurrences view leaked a quarantined file's
  speakers even to its own owner; and a tag whose only file was quarantined stayed visible. All
  six gaps are now closed through the app's existing `is_hidden_for`/`is_quarantined` pattern,
  with an explicit, default-excluded admin bypass on the two read-only facet endpoints.
- **security:** A `super_admin` account could be scoped down to only their own files when
  listing collection media, while a plain `admin` was not — `get_collection_media` hand-rolled a
  `role != "admin"` check instead of the canonical `User.is_admin` property six lines away.
- **security:** An admin lowering the configured retry ceiling to stop a runaway (e.g. metered
  cloud ASR) cost loop could still be silently ignored on the single-file retry route, and
  `reset_retry_count=true` bypassed the ceiling entirely for any file owner, not just admins — a
  second, separate gap from the three-more-routes retry-ceiling fix above. `POST
  /files/{uuid}/retry` read `MediaFile.max_retries`, a column nothing ever writes (always its
  ORM default of 3), instead of the admin-tunable system setting; both paths now route through
  the same ceiling check and require admin for a reset.
- **security:** Content redaction could silently disable itself for text in a language its
  matcher didn't recognize, while reporting a clean scan. A language-support check compared a
  raw language string (`"eng"`, `"English"`, `"en "`, …) verbatim against `{"en"}` and, on any
  mismatch, quietly dropped the PII/profanity/toxicity detectors rather than treating an
  unrecognized language as "run every detector" — so the coverage report subtracted the skip as
  legitimate, and an unresolvable language read as "covered, clean." The LLM detector had the
  same fail-open: it was credited as covered whenever enabled, even when the provider call
  failed and returned nothing. Two disagreeing `normalize_language` implementations (13 of 21
  test inputs differed) are unified into one function that never guesses a fallback language.
- **security:** A chat/summary/search read could show a person's name unmasked whenever the
  redaction model tagged it `ORGANIZATION` instead of `PERSON`. The default masked-entity list
  excluded `ORGANIZATION`, and every masking surface (transcript segments, search snippets, chat
  masking, summary masking) shares one detector and one default entity set. Measured against
  `en_core_web_sm`: a real surname like "Blackwell" scored `ORGANIZATION @ 0.85` — identical to
  an actual company name — and no confidence threshold can separate the two. `ORGANIZATION` is
  now masked by default.
- **security:** `GET /api/files/{uuid}/summary` returned the AI-generated summary completely
  unmasked (#465) — no redaction, no fail-closed branch — so a user whose policy masks PII in
  the transcript view could still see that same PII restated in the summary's own words. The
  admin redaction floor was bypassed identically. Summary masking now runs live and walks the
  summary's free-form JSON tree rather than assuming fixed field names.
- **security:** Chat egress masking used the wrong party's policy, and `blur` leaked plaintext
  outright. The design called for masking by the file *owner's* redaction policy; the shipped
  code used the *requester's* — letting a sharee with a permissive policy read PII the owner
  meant hidden. Egress masking is now "strictest wins": masked if either party's policy says to,
  resolved per file so one strict owner in a multi-owner chat scope doesn't over-mask everyone
  else's files. A related defect found only after fixing the first: the `blur` masking style
  leaked the original plaintext.
- **security:** FIPS 140-3 boot validation checked that secrets existed but not that they were
  the right algorithm or actually random. A FIPS-mode deployment with `ENCRYPTION_ALGORITHM_V3`
  set to anything other than the approved AES-256-GCM, or a padded/low-entropy `ENCRYPTION_KEY`,
  booted without complaint. Boot now validates the configured algorithm against an explicit
  allow-list and checks secret entropy before allowing FIPS mode to start. Three more FIPS
  defects fixed alongside it: JWT signing was documented as HS512 under FIPS but every real
  login path signed with the hardcoded HS256 (a dead code path, corrected in documentation, not
  a compliance violation since HMAC-SHA-256 is itself FIPS-approved); enabling FIPS mode
  silently invalidated every user's existing MFA backup codes; and an MD5 usage remained
  reachable under FIPS mode.
- **security:** The five PKI certificate-revocation settings (verify-revocation, soft-fail, CA
  cert path, OCSP timeout, CRL cache) were configurable in the admin UI and persisted to the
  database, but read by nothing (#498) — PKI auth read straight from `.env`, so an administrator
  hardening a deployment by disabling soft-fail in Settings saw no behavior change at all. All
  five now resolve through the same DB > `.env` > coded-default chain as every other setting,
  with a new cross-field rule refusing revocation verification enabled with no CA bundle
  configured.
- **security:** Comment edit and delete had no tenant check (#497) — the only two handlers in
  the comments module without the tenant-scoping gate every sibling handler applies, so a user
  could edit or delete comments on a file belonging to an organization they had since left,
  since authorship (unlike tenant membership) survives an org change.
- **security:** GDPR Article 17 erasure could report SUCCESS while transcript text and RAG
  chunks remained fully indexed and searchable. Every OpenSearch step in the erasure path was
  wrapped in a blanket exception-suppressor, so a transient OpenSearch outage during an erasure
  silently left the transcript document, chunks, and summaries in place while the response,
  audit log, and API all reported a completed erasure. Failures on this path are now recorded,
  matching the pattern voiceprint erasure already used.
- **security:** `DELETE /api/admin/users/{uuid}` performed an irreversible account/file/
  transcript deletion with no audit record at all, while its functionally identical twin
  `DELETE /api/users/{uuid}` audited the same deletion correctly (FedRAMP AU-2/AU-12, GDPR
  Art. 30(2)(d)). Now emits the same audit event as its twin. Separately, an install could be
  left with zero `super_admin` accounts through two unguarded routes: that same admin-delete
  route allowed deleting the last `super_admin` (already refused on its `/api/users/{uuid}`
  twin), and the GDPR user-erasure route carried neither a last-admin guard nor a self-erasure
  guard. Both routes now carry both guards.
- **security:** A group in one organization could gain a member from a different organization,
  and from there reach that organization's shared collections. `user_group` was the only
  user-owned table with no organization stamp, so nothing constrained group membership to one
  tenant, and adding a member resolved its target purely by UUID with no tenant check.
- **security:** Switching accounts in the same browser session (signing in as a different user
  without a full page reload) could serve the previous user's cached data to the next one.
  Several per-user caches — the tier-scoped feature-flag store, the stored-protected-media-
  credentials cache, and `apiCache`'s module-level cache (tag lists, file listings, status
  summaries, gallery/speaker/collection data, and prefetched file-detail payloads) — were
  "fetch once" latches whose only call site ran at initial app mount, which an SPA login
  transition never re-runs. `clearUserState.ts` now clears all of them on logout/login.

#### The container security gate never worked (issues #413, #414)

Two independent defects meant **no OpenTranscribe release had ever actually been scanned**, and neither produced any sign of trouble — the runs looked normal and reported success.

**It could not fail (#413).** `scripts/security-scan.sh` runs under `set -e`, and each scanner was invoked as `( scan_trivy ...; echo $? > .../trivy.status ) &`. A scanner returns non-zero when it *finds* something, which under `set -e` terminated the subshell on that very line — so the status file was written only when the scan came back clean. The collector then treated a missing status file as a pass. The result was a gate that passed **because** the scan failed, across all five tools (hadolint, dockle, sbom, trivy, grype). Each scanner now records its status through a `|| rc=$?` list, which `set -e` does not apply to, and a **missing** status is now a failure — "we have no idea what that scanner found" must never read as "clean".

**It scanned the wrong image (#414).** The `scan` stage exported `VERSION=`, but `security-scan.sh` reads `IMAGE_TAG` and defaults it to `latest`. The names never matched, so every scan silently fell back to `:latest` — locally, the *previous* release. The v0.5.0 gate was measuring the v0.4.1 image built four months earlier and reporting its CVEs as v0.5.0's. The stage now passes `IMAGE_TAG`, asserts all three images exist locally at that tag before scanning, and afterwards reads `ArtifactName` back out of each report and fails unless it ends in the version under test — the only check that would have caught the original bug.

**Gate overrides are now real and recorded.** `--force-<stage> "reason"` was documented but unimplemented. It exists now, the reason is **mandatory** (there is deliberately no bare `--force`), and an overridden gate is recorded in the ledger as `overridden` with the operator and reason rather than as a pass.

#### Known CVEs in v0.5.0 — accepted, with reasons

With the gate repaired, the real numbers for these images became visible for the first
time — and an earlier draft of this section drew the **wrong conclusion from them**,
which is worth recording because the wrong conclusion is the more plausible one:

> *"Every one of the 20 backend criticals is unfixed upstream... `Dockerfile.prod`
> already runs `apt-get upgrade -y` on every build, and the image is fully patched
> against its repositories."*

**Both halves of that were false.** 15 of the 16 carried a `FixedVersion`, and the
upgrade was not running on every build at all. Two independent defects produced it:

- **`Dockerfile.lite` had no `apt-get upgrade` whatsoever.** `Dockerfile.prod` had
  carried one since it was written; the lite file never did, so the lite image had no
  mechanism to receive a Debian security patch — it shipped what
  `python:3.13-slim-trixie` contained at the pinned tag, indefinitely. That is the
  worst place for it: `opentranscribe.sh` defaults arm64 hosts to
  `DEPLOYMENT_MODE=lite`, so `lite-arm64` is the only backend an arm64 user can
  install. `Dockerfile.blackwell` had the same gap.
- **`Dockerfile.prod`'s upgrade was frozen by the Docker layer cache.** A `RUN` is
  cached by its literal command string, so once that layer existed it was reused
  verbatim and apt never executed again. The image kept shipping whatever Debian had
  published the day that layer was *first* built — while the comment above it, and
  this changelog, both claimed it refreshed on every build.

Fixed by adding the missing upgrades and gating all three on a date-keyed
`ARG APT_SECURITY_REFRESH` (passed by `docker-build-push.sh`), so the layer genuinely
re-runs. Measured before and after on the same commit:

| Image leg | CRITICAL before | CRITICAL after |
|---|---|---|
| backend-amd64 | 16 | **1** |
| lite-amd64 | 16 | **1** |
| lite-arm64 | 19 | **4** |
| frontend (both arches) | 0 | 0 |
| docs (both arches) | 0 | 0 |

What remains genuinely has no upstream fix: `libxml2` CVE-2026-6653 is `fix=NONE` in
Debian 13, the three residual `pcre2` findings on arm64 likewise, and grype's separate
`curl`/`libcurl4t64` criticals are all marked **`wont-fix` by Debian**. That risk is
**accepted and recorded** rather than silently carried — the release ledger holds the
operator and the full justification. Tracked in **#415** for re-check when Debian
publishes fixes; a rebuild is all that will be needed, and it will now actually pick
them up. `backend/tests/unit/test_image_security_patching.py` fails the build if any
production image loses its upgrade or its cache-busting ARG again.

#### Authentication audit (issues #353, #354, #355)

A production user reported that LDAP was enabled yet users could still self-register. Auditing
that turned up a set of defects across the authentication surface, listed here by class and
impact. Everything below is fixed in this release.

- **PKI certificate revocation checks could be defeated by a malformed or forged OCSP
  response.** OCSP signature verification "soft-failed" to *verified* from its catch-all
  handler, so a forged GOOD response — or any malformed one that made verification raise — was
  accepted as proof of non-revocation and skipped the CRL cross-check entirely, defeating
  `PKI_REVOCATION_SOFT_FAIL=false`. **A revoked client certificate could authenticate.** An
  unrecognised signature algorithm, an unsupported key type, and a downloaded CRL with no loaded
  issuer certificate (trusted with no signature check at all) had the same class of bug. All
  four now fail closed, falling through to CRL and then the configured soft-fail policy.
- **OIDC group sync could silently demote an admin or bypass allow/block lists when the
  provider withholds groups.** Entra ID omits the groups claim entirely above 200 memberships;
  Google never emits one on any token. Both looked identical to "this identity has no groups,"
  which silently demoted a group-derived admin and silently bypassed the allowed/blocked group
  lists. The claims parser now detects both provider signatures and fails loudly instead of
  resolving to an empty group list.
- **A forced password-change could permanently lock a user out on a deployment with no mail
  transport** (the shipped default). Three paths set the force-change flag but only one cleared
  it — an emailed reset link — so the route the forced-change screen itself calls updated the
  password but never cleared the flag, holding the user on the same screen after every
  successful change until their password-reuse-history budget was exhausted with no way back in.
- **Content redaction could fail open on four paths beyond LLM egress** — display and export,
  not the LLM-masking gap fixed elsewhere in this list: a formatting helper wrote raw DB text
  before applying the mask; a redaction-config resolution failure returned "redaction is off" to
  every downstream reader with no compliance audit event; the same failure on the subtitle-export
  path skipped the admin force-export-redacted floor entirely, so SRT/VTT/TXT exports could ship
  fully unredacted; and an in-place subtitle-masking failure silently left raw text in place
  under a swallowed exception. All four now fail closed.
- **A failed GDPR erasure of biometric voiceprint data was recorded as a completed erasure.**
  Voiceprint erasure logged an OpenSearch failure and returned without touching the caller's
  error list, so an Art. 17 erasure whose OpenSearch step failed — including simply "OpenSearch
  unavailable" — was recorded as SUCCESS while the speaker's voiceprint embeddings remained
  indexed. Failures now propagate into the audit outcome as PARTIAL. A snippet-redaction config
  failure in hybrid search had the same shape: it returned unmasked snippet text instead of
  withholding it (profanity/custom-wordlist scope only, not PII).
- **An unreachable OpenSearch cluster could be indistinguishable from "the index doesn't
  exist" — and that ambiguity drove index deletion.** Several index-introspection helpers caught
  every exception and returned a default empty/absent result, so a genuine connection, auth, or
  config failure looked identical to "empty index." The alias-migration path used exactly that
  signal to decide which of two speaker indices to delete when reconciling — a live index could
  be deleted believing it was empty. Every destructive branch now requires a confirmed count and
  aborts rather than assuming absence.
- **There was no server-side ceiling on upload size on the presigned upload path.** The
  advertised 15 GB limit lived only in the browser; the presigned flow PUTs bytes browser→MinIO
  directly, bypassing the API entirely. A server-side ceiling is now enforced twice — against
  the client-declared size at prepare time, and against the size MinIO actually observed at
  completion (the authoritative check) — with the object and DB row cleaned up on rejection.
- **A crafted watch-source filename could inject arbitrary extra inputs into an ffmpeg
  multi-part stitch.** The concat-list builder escaped single quotes, but the concat demuxer's
  list format has no escape for a newline — a filename containing one terminates its directive
  early and the remainder parses as attacker-chosen further directives. Watch-source filenames
  originate from untrusted remote SMB/S3 listings; such paths are now refused outright. In the
  same pass: `super_admin` was excluded from watch-source authorization checks (a raw
  `role == "admin"` comparison instead of the canonical admin check), so a super_admin could not
  view, list, or reassign another user's watch source.
- **`python-jose` replaced with `joserfc` across the entire JWT spine.** `python-jose` has had
  algorithm-confusion CVEs and is effectively unmaintained. The token-purpose-claim binding that
  closes the MFA half-token bypass above, both FIPS 140-2/140-3 algorithm branches, and the
  per-user revocation-epoch comparison were all preserved and verified by cross-library interop
  tests.
- **The `TESTING`-mode mock-user shortcut could swallow an explicit auth denial.** In a relaxed
  test environment, the broad exception handler around credential resolution caught the
  exceptions raised for "no such user" and "inactive user" and replaced them with a fabricated
  authenticated user — so a **deactivated account** with an otherwise-valid token still got a
  working session under `TESTING=true`, exactly where the test suite runs. Narrowed to only
  cover what it was written for: an unavailable database.
- **MFA could be bypassed with the token the login endpoint hands out before the second factor.**
  Access, refresh and MFA tokens are all signed with the same key, and the request-authentication
  path verified the subject, the JTI and the revocation list but never *what kind of token it
  was*. The short-lived MFA token — issued to a client that has supplied only a password — was
  therefore accepted as a full session. Every token now carries a purpose claim and every
  consumer verifies the one it expects; refresh tokens are likewise no longer accepted as
  sessions, including on the WebSocket handshake, where one already worked.
- **A cross-origin page could strip a victim's MFA enrolment.** The CSRF middleware exempted the
  whole `/api/auth/mfa/` prefix so the pre-authentication verify step could work, which also
  exempted the cookie-authenticated setup endpoint — an endpoint that regenerates the TOTP secret
  and clears every backup code, with no code required. Only the pre-authentication path is exempt
  now. The middleware also skipped any request without an access-token cookie, which left token
  refresh unprotected for the seven days the refresh cookie outlives it; the CSRF cookie's own
  lifetime was raised to match so the check applies uniformly rather than being waived.
- **PKI header trust failed open in a relaxed environment.** With PKI enabled and no trusted-proxy
  allowlist, a forwarded certificate DN was accepted from any source with only a warning, and a
  DN header alone could authenticate without a certificate ever being parsed. The reverse proxy is
  what terminates mTLS and vouches for that header, so it is now refused outright when no proxy is
  allow-listed, and a DN is only trusted from a configured proxy or alongside a validated
  certificate. Hardened deployments were never exposed — startup already refused that
  configuration — but the login route also gained the rate limit and lockout recording it lacked.
  **`PKI_TRUSTED_PROXIES` is now required for any PKI deployment, not just hardened ones.**
- **One rule, two implementations, and they disagreed.** Whether an account may authenticate with
  a local password was decided in two places; only one hard-blocked LDAP. Since the login flow
  tries the first and falls through to the second, an LDAP account with the per-user fallback flag
  set could authenticate against a locally stored hash — breaking the invariant that directory
  accounts never have one. There is now a single implementation, enforced when the flag is *set*
  as well as when it is read, and the admin password-reset endpoint no longer plants a hash on an
  account whose identity lives elsewhere.
- **Changing a credential or a privilege did not end existing sessions.** Only the self-service
  password reset revoked anything. Role changes, deactivation, account lock, MFA reset, and both
  admin and self-service password changes all left every other session live — so an attacker
  holding a session kept it through the victim's password change, which is the case revocation
  exists for. All of those paths revoke now. Because access tokens are stateless there was nothing
  to revoke for the current one, which made "log out everywhere" *weaker* than "log out"; a
  per-user revocation epoch closes that.
- **Multi-factor enforcement was advisory.** `MFA_REQUIRED` was reported by the status endpoint and
  read by nothing at login, so on a deployment that required MFA an unenrolled user simply received
  a full session — enforcement existed only in the frontend, and any API client ignored it. Login
  now issues a scoped enrolment challenge instead, and completing enrolment issues the session.
  Separately, the switch governing MFA replay protection defaulted to the fail-open setting: on a
  Redis error both TOTP codes and MFA tokens became replayable. It now defaults secure in a
  hardened environment. A backup code used to disable MFA was verified but never consumed, so the
  same code worked indefinitely.
- **Account lockout was neither atomic nor crash-safe.** The Redis path issued its optimistic lock
  on one connection and its write on another, so the transaction guarded nothing and concurrent
  failures could both record the same attempt count; its error path passed the wrong object to the
  in-memory fallback and turned a Redis blip into a 500 on every login. It is a server-side
  compare-and-set now, with a working fallback. The super_admin lockout exemption was computed only
  on *successful* attempts, so the emergency-access account still locked out and a success never
  cleared its counter.
- **The interactive API documentation was published unconditionally**, enumerating the entire admin
  and authentication surface to anonymous visitors in production. It is withheld when hardened
  (`ENABLE_API_DOCS=true` opts back in) and denied at the reverse proxy as well.
- **Account takeover via an unverified email change.** Changing your own address required no
  password, notified nobody, and was unaudited — change the address, request a password reset, own
  the account. It now requires the current password, notifies the previous address, and is audited.
- **Password-reset links were written to the application log** whenever SMTP was unconfigured —
  the default, and set in none of the shipped compose files — and again on any send failure. A
  reset URL is a single-use credential; it is no longer logged, and SMTP sends now time out
  instead of holding a request thread open indefinitely.
- **Directory login could not promote an admin, and demoted platform owners.** Converting a local
  account to LDAP wrote a role/flag combination the database forbids, so any user in an LDAP admin
  group got a server error on first login and could never convert; the same path also demoted an
  existing `super_admin`. All derived-privilege writes across the LDAP, OIDC and PKI sync paths now
  go through the single canonical derivation.
- **The role invariant was not actually enforced.** The constraints added in v369 make the
  superuser flag a mirror of the role, but the role column remained nullable — and PostgreSQL
  passes a constraint that evaluates to unknown, so a row could carry the superuser flag with no
  role at all and satisfy the very check meant to prevent it. Migration `v377` makes the column
  NOT NULL, does the same for `auth_type`, and adds the missing `auth_type` constraint (an
  unrecognised value silently exempted an account from MFA enrolment).
- **Assorted**: an inactive account produced a distinguishable response that both disclosed the
  account's existence and skipped lockout recording; lockout was keyed on the submitted identifier,
  giving accounts reachable by two identifiers two independent budgets; logout could leave valid
  cookies in place when Redis was down, and a failed federated logout was reported to the user as a
  clean sign-out; several authentication routes had no rate limit; audit records attributed every
  failed login to LDAP whenever LDAP was enabled, regardless of how the attempt was actually made.
- **An external identity could take over an existing account by email coincidence.** Every
  external path — LDAP, PKI, and the JIT seam — resolved a user by the provider's own identifier
  and then fell back to matching on email address. The address is an *attribute of the external
  source*, so anyone who could write it (a directory administrator, a self-service directory, or
  anyone who could get a certificate issued) could point it at an existing account and inherit it,
  including its content and its privileges. There is now **one** rule for all four paths: link on
  an email match only when the source asserts the address is verified, and **never** link a
  `super_admin`. A refusal fails the login rather than silently creating a duplicate account, and
  returns the *same* generic error as a bad credential so it cannot be used to probe which
  addresses exist. **See Upgrade Notes — this changes behaviour on providers that do not assert
  `email_verified`.**
- **OIDC token validation accepted the wrong credential on failure.** Validation tried the ID
  token and, if it did not verify, **fell back to the access token**, accepting whichever one did.
  That turns an ID token failing audience or issuer validation into a silent downgrade onto a
  credential RFC 9068 §6 forbids the relying party from inspecting, whose `aud` means something
  else entirely, and which several major providers issue as an opaque string no JWKS can verify at
  all. Only the ID token authenticates now; a missing or invalid one is a hard 401, and `openid`
  is forced into the requested scopes so a provider cannot be configured into issuing no ID token.
  The access token is still used as a bearer credential against `userinfo`, which is what it is
  for.
- **OIDC had no admission control at all.** JIT provisioning created an account
  **unconditionally**, and the only group-shaped setting (`oidc_admin_role`) *elevates* rather
  than *admits* — so pointing the integration at a corporate realm provisioned every identity in
  it. Allow/block group lists and an optional approval queue now gate provisioning, evaluated
  before the account row is created and before any email-match link, and re-evaluated on every
  login so a group removal locks the account out rather than only affecting new users. An empty
  allow-list admits everyone, which is what preserves existing deployments on upgrade.
- **The privilege ceiling on directory-driven grants is now enforced at three layers.** IdP group
  mappings can grant at most `admin`; `super_admin` is refused by the wire contract, by the
  service before anything is persisted, and by a database CHECK constraint. `super_admin` is
  local-only by design — it is the break-glass account for exactly the identity provider that is
  failing — and directory reconciliation never demotes one either.

- **Security controls no longer weaken silently when Redis is unavailable (issue #284 A0/A1 follow-up, issue #324)**: Redis holds the state several controls depend on — the token-revocation blacklist, account-lockout counters, MFA single-use replay protection, and auth rate limiting — and that state is *shared across replicas*. When Redis was unreachable each process fell back to its own in-memory store, which is empty on start and never shared, so **a token revoked on one replica was still honoured by every other**: "log out all devices" and password-reset revocation quietly stopped meaning anything, on the exact control you reach for during an incident. It logged at `warning` and scrolled past. Redis here is a **cache**, not the system of record, so the degraded path now consults the system of record instead: `refresh_token.revoked_at` is durable and shared by every replica, so revocation keeps working and nobody is logged out during an outage. An access token (which has no durable row of its own) is denied only on **positive evidence** — the user demonstrably had sessions and every one was revoked — because "this user has no refresh tokens" is not evidence of revocation and denying on absence would lock out valid users whose auth path never mints one. With no database session, or if the fallback query itself fails, the check **denies**. Degradation now logs at `CRITICAL` and increments a new `security_state_degraded_total{control,fallback}` Prometheus counter — **alert on it**. Behaviour is identical for self-hosted single-node and cloud (the gate is `ENVIRONMENT`, which defaults to `production`; only a developer laptop keeps the in-memory convenience), and there is deliberately **no flag to disable it** — an off-switch on a security control gets flipped during exactly the incident it guards against.
- **A password reset that could not revoke sessions reported success anyway (issue #324)**: `confirm_password_reset` called a helper that commits on success and calls `db.rollback()` on *any* error — and it ran **before** the caller's own commit, so a Redis outage or failed commit silently reverted the new password hash, the history row and the used-token markers, while the function still returned success. **The user was told their password had changed when it had not, and their existing sessions were left live** — the outcome FedRAMP AC-12 exists to prevent, arriving at the moment it matters most, since a reset is frequently triggered by a suspected compromise. Revocation now runs inside the caller's transaction and a failure aborts the whole reset with a real error. The two revocation entry points are split by contract so the mistake cannot recur: `revoke_all_user_tokens_in_transaction` (commits nothing, propagates) and `revoke_all_user_tokens` (best-effort, commits, documented as unsafe to call mid-transaction).
- **An undecryptable auth secret is now treated as unset instead of returned as ciphertext (issue #324)**: `AuthConfigService.get_config` handed back the stored ciphertext when decryption failed — the comment said so outright — and had a quieter second path where a decrypt returning falsy *without raising* left the ciphertext in place and logged **nothing at all**. These values are used as real credentials (an LDAP bind password, an OIDC client secret), so ciphertext is at best a baffling authentication failure and at worst an encrypted blob shipped to an external IdP or rendered in the admin UI. Both paths now return `None` and log, naming `ENCRYPTION_KEY` as the usual cause; the caller falls through to the env value and then the coded default — a known source rather than garbage. A test had been *asserting* the old behaviour, which is how it survived.
- **A failed content-redaction scan is no longer cached as "clean" (issue #324)**: detection is deliberately detect-once/cache-forever, but the run was marked `done` **unconditionally** while the detectors underneath swallowed their own failures (per-segment PII, batch toxicity at `debug` level, and the LLM detector). A transient failure — model not loaded, out of VRAM, LLM provider down — therefore produced empty spans and a `done` status, permanently recording a transcript as containing no PII, never re-scanned. Detector exceptions are now collected and the run is marked `failed` rather than `done`. Spans that *did* succeed are still committed (they are real findings; discarding them would be strictly worse) — only the status stops claiming the pass was complete. Language-gated skips are untouched, since those are deliberate rather than failures. **See Upgrade Notes for what `failed` does and does not do.**
- **An unverifiable password-history entry is no longer silently counted as "not a match" (issue #324)**: the reuse check treated a hash it could not verify as a non-match and logged at `debug`, so if every stored hash became unverifiable — plausible after a hashing-scheme or FIPS-mode change — the control **silently stopped enforcing anything** while looking identical to a clean pass. This one is deliberately **not** fail-closed, unlike the rest of the above: rejecting the new password would leave the user on their *current* password, which is a guaranteed reuse, so permitting a *possibly* reused old one is strictly better. The fix is visibility — `ERROR` when the check is degraded, `CRITICAL` when it was completely blind, naming `FIPS_MODE`/`FIPS_VERSION` as the usual cause.
- **Breaking — tags are now per-user; tag names no longer leak across accounts (migration `v374_add_tag_user_id`)**: `tag` had **no owner column** — `id, uuid, name (globally UNIQUE), source, normalized_name` — so tags were a shared vocabulary *by schema* and `_get_or_create_tag()` reused any row by name. `GET /api/tags/unused` was literally `db.query(Tag).filter(~Tag.id.in_(used_tag_ids))` with **no user filter at all**, so any authenticated user could enumerate every unattached tag name in the deployment; `GET /api/tags` leaked the same set through its `MediaFile.id IS NULL` arm. Tag names are user-authored free text — a client name, a case number, "Project Falcon Layoffs" — so this disclosed one account's work to every other. `tag` gains a nullable `user_id` (NULL = *system* tag, i.e. the seeded `Important`/`Meeting`/`Interview`/`Personal` vocabulary everyone sees; non-NULL = that user's own), the global `UNIQUE (name)` is replaced by partial unique indexes `uq_tag_user_name` (`(user_id, name) WHERE user_id IS NOT NULL`) and `uq_tag_system_name` (`(name) WHERE user_id IS NULL`), and every read applies one visibility rule: a tag is visible if it is a system tag, owned by the caller, **or** attached to a file in `PermissionService.get_accessible_file_ids_subquery` — which already covers files shared directly and via groups plus the org tenant gate, so sharing keeps working with no second rule. `_get_or_create_tag` now takes an owner and every writer passes one: interactive endpoints attribute to the caller, background writers (auto-labeling, watch-source imports, yt-dlp playlist/URL imports, upload tag application) to the **file owner** — an unattributed tag would be a system tag and therefore published to every account. Because names are only unique per owner, `remove_tag_from_file` and `remove_tags_from_file` resolve the tag by joining `file_tag` for that file rather than by name, and the gallery's ALL-tags filter counts `DISTINCT Tag.name` instead of `Tag.id`. `tag.user_id` is a plain FK, so account deletion (`admin`) and GDPR erasure now detach and delete the subject's tags before the `user` row.
- **Breaking — deployment hardening now fails closed (issue #284 A0.3/A0.4)**: every production security control was gated on `ENVIRONMENT in ("production", "prod")`, and **nothing ever set `ENVIRONMENT`** — not `.env.example`, not any compose file. `opentr.sh` uses a shell-local variable of the same name for its own dev/prod switch and exports `BUILD_ENV` instead, so `settings.ENVIRONMENT` was always its `"development"` default in *every* deployment, including `./opentr.sh start prod`. The default-secret refusal, `DEBUG` enforcement, `REDIS_PASSWORD` requirement, PKI proxy hard-stop, and the session-cookie `Secure` flag therefore never ran anywhere. `ENVIRONMENT` now defaults to `production`, every gate routes through a new `settings.is_hardened`, and relaxation requires explicitly naming one of `development`/`dev`/`testing`/`test`/`local` — an unset, empty, or misspelled value is treated as production. The dev stack declares `ENVIRONMENT=development` itself in `docker-compose.override.yml` (never loaded in prod), so `./opentr.sh start dev` is unaffected.
- **Legacy multipart upload no longer buffers the whole file in RAM (issue #284 A1.20)**: it extended a `bytearray` to EOF, so a multi-GB upload was held entirely in memory and OOMKilled the API process — taking every *other* in-flight request, WebSocket, and SSE stream down with it, so one user's large upload could end everyone's session. It now spools to a `SpooledTemporaryFile` (RAM up to 32 MB, then disk), closed on every exit path so a failed upload cannot leave a backing file behind. The fingerprint switched from `compute_from_bytes` to `compute_from_stream`, which samples 3x128 KiB regardless of size and therefore never re-materializes the file.
- **WebSockets are drained on shutdown, and an inert GPU setting now says so (issue #284 A1.21/A1.7)**: nothing closed WebSockets during shutdown — the lifespan cancelled its background tasks but left sockets open, so the process waited on them until the orchestrator's grace period expired and SIGKILLed it, dropping every stream mid-message. They now receive a clean `1001 going away`, which the frontend's reconnect logic treats as a retry. Separately, `--max-tasks-per-child` is a **prefork-pool** feature that Celery silently ignores under `--pool=threads` — which is what the GPU workers use by design, to keep model weights pinned in VRAM. Lowering `GPU_MAX_TASKS` to bound a VRAM leak therefore did nothing at all. The worker now warns at startup when a meaningful value is set on the threads pool, and `.env.example` states the constraint; `GPU_WORKER_POOL=prefork` remains the real lever, at the cost of reloading the model per task.
- **Degraded-mode fallbacks no longer latch (issue #284 A1.16/A1.19)**: the account-lockout store fell back to per-process in-memory tracking when Redis was unreachable **and never retried** — one transient blip and that replica counted failed logins in its own memory for the rest of its life. Behind a load balancer that is an auth-throttling bypass: each replica keeps its own counter, so an attacker gets N x the allowed attempts and lockouts stop being visible across replicas at all. It now re-probes Redis (rate-limited to one attempt per 30 s, so a hard outage doesn't add a connection attempt to every login). Separately, `PIPELINE_SCRATCH_SHARED=false` now disables the scratch-volume fast path: staging the preprocessed WAV to local scratch and skipping the MinIO upload is correct only when every worker shares one filesystem, and on a multi-node deployment the CPU pod stages audio the GPU pod cannot read — failing every file with a confusing missing-file error rather than anything pointing at the mount.
- **Task time limits and worker DB-pool sizing (issue #284 A1.2/A1.5)**: there were **no** global Celery time limits, so a hung CUDA call held the single GPU slot indefinitely and no later transcription could start. A deliberately generous 3 h soft / 3 h 15 m hard ceiling now bounds it — tight limits would truncate legitimate long transcriptions (media is capped at 4 h and hybrid/CPU runs are slow), and the limits sit under the 6 h `visibility_timeout` so a timeout kill cannot race redelivery. Note `soft_time_limit` uses SIGALRM, which is unreliable under `--pool=threads` (what the GPU workers use); there the real protection remains `visibility_timeout` plus DB-status crash recovery. Separately, `DB_POOL_SIZE`/`DB_MAX_OVERFLOW` defaulted to 20 + 40 = up to **60 connections per process**, which across ~10 worker services is ~660 against a Postgres whose default `max_connections` is 100. Workers now get a small pool (2 + 3), dropping the worker ceiling to 40; the API keeps the larger default as the latency-sensitive path.
- **Startup steps that assumed a single instance are now elected (issue #284 A1.3/A1.15)**: `_clear_stale_task_state()` deletes **all** `task_progress:*` keys and every coordination lock, so with more than one API replica the second to boot wiped progress and locks belonging to work the first was actively coordinating. It — and the OpenSearch index repair — now run once per boot window via a Redis `SET NX` election that fails **open** (Redis unreachable → run the step, since skipped cleanup is worse than duplicated). `startup_recovery_task` also gained the `with_task_lock` guard it was missing, so a rollout no longer re-dispatches recovery for the same stuck files once per replica.
- **Celery broker and migration-lock correctness (issue #284 A1.1/A1.4/A1.6/A1.17/A1.18)**: no `visibility_timeout` was configured, so the Redis broker kept kombu's 3600 s default — and because the transcription tasks are `acks_late=True`, **any run over an hour was redelivered and the same file transcribed twice on the GPU, concurrently**. The migration advisory lock did nothing: it was taken on a pooled connection that `engine.dispose()` then closed *before* `command.upgrade()` ran, and the matching unlock used a fresh session, which cannot release a session-scoped lock. Per-task `engine.dispose()` defeated connection pooling entirely. `rediss://` broker URLs crashed every worker because kombu requires an explicit SSL context. `backup.run` had no overlap lock, so a double tick started two concurrent `pg_dump`s.
- **Download SSE lost-wakeup race (issue #284 A1.22)**: readiness was checked *before* subscribing to the progress channel, so a prepare finishing in that window published to an empty channel and the stream waited forever for an event that had already happened. Now check → subscribe → **re-check**, which keeps the Redis-free fast path for an already-ready download while closing the gap.
- **`file_created` reached only one replica (issue #284 A1.14)**: it used the in-process `ConnectionManager`, so behind a load balancer a user connected to a different replica never saw the new file appear. Routed through Redis pub/sub.
- **SSRF: every server-side fetch of a user-supplied URL is now validated (issue #284 A0.1/A0.2/A0.10)**: `is_safe_url` existed but had exactly **one** caller — the yt-dlp ingest path. The LLM/ASR "test connection" and model-discovery endpoints, and the watch-source S3/SMB connectors, took an arbitrary host from any authenticated user and fetched it server-side with no validation, which with open self-registration is effectively anonymous reach into the deployment's private network and cloud instance metadata. The guard itself also had two holes: `0.0.0.0` passed every check (it is neither private, loopback, nor reserved) and multicast was unchecked. It now also handles IPv6-mapped IPv4, IPv6 ULA/link-local, AWS IMDSv6, malformed ports, and multi-A-record hosts where only one record is private. Rejection reasons are logged but never returned, since distinguishing "private IP" from "cannot resolve" turns the endpoint into a network scanner. `LLM_ALLOW_PRIVATE_ENDPOINTS` (default off) and `WATCH_ALLOW_PRIVATE_ENDPOINTS` (default on — a LAN NAS is the normal single-tenant case) re-enable private targets. yt-dlp URLs are re-validated at fetch time, closing the queue-delay DNS-rebinding window; full TOCTOU closure additionally needs egress restriction on the download worker.
- **Client IP is resolved through the trusted-proxy chain everywhere (issue #284 A0.5)**: three call sites disagreed. The rate limiter honoured `RATE_LIMIT_TRUSTED_PROXIES` but took the **first** `X-Forwarded-For` entry, which a client controls when more than one proxy sits in front; `_get_client_info` used the raw peer, so every audited login recorded the reverse proxy instead of the user; and the audit middleware trusted `X-Forwarded-For`/`X-Real-IP` **unconditionally**, letting any client forge its own address in the security audit trail. All three now share `utils/client_ip.resolve_client_ip`, which walks the chain right-to-left past trusted hops and ignores forwarding headers entirely when no trusted proxy is configured. `Dockerfile.prod` gains `--proxy-headers` with `--forwarded-allow-ips` scoped to private ranges (never `*`).
- **Authorization results are no longer masked as 500s (issue #284 A0.6)**: `clear_video_cache` and `refresh_analytics` wrapped their ownership lookup in a broad `except Exception`, re-wrapping a legitimate 403/404 as a 500 and then referencing the still-unassigned `file_id` in the handler's own log line — crashing a second time with `NameError`. Both now hoist the lookup out of the `try`, re-raise `HTTPException`, and stop echoing `str(e)` in the 500 body.
- **WebSocket auth reaches parity with HTTP (issue #284 A0.7)**: the local-JWT path skipped the `is_active` and token-revocation checks the HTTP path performs, so a revoked token or a deactivated account still opened a socket and kept receiving that user's events.
- **TOTP codes are single-use (issue #284 A0.13)**: `verify_totp` never tracked used codes, so a valid code stayed valid for its whole 30-second step plus the drift window, contrary to RFC 6238 §5.2. Codes are now claimed in Redis with `SET NX`, scoped per user, with a TTL covering the full acceptance envelope. Fails open when Redis is unavailable unless `MFA_REQUIRE_REDIS=true`.
- **`/register` is rate-limited and can be closed (issue #284 A0.11)**: it was the only auth route with no limiter, while creating accounts that are immediately active and GPU-capable. Adds the standard auth limiter plus `ALLOW_OPEN_REGISTRATION` (default true for self-host; set false when an external IdP owns identity).
- **Wildcard CORS with credentials refuses to boot, and `TESTING` shortcuts are inert in production (issue #284 A0.8)**: `TESTING=true` makes the auth layer fabricate a user from the token UUID when the DB lookup fails; every such shortcut now additionally requires `not settings.is_hardened`, so the flag cannot take effect in a real deployment even if it leaks into the environment.
- **Breaking — the well-known admin credential is no longer seeded in production (issue #284 A0.9)**: `initial_data.py` created `admin@example.com` / `password` as a **`super_admin`** on every boot, with no environment gate, so any public deployment shipped with a publicly-known platform-owner login. That credential is now created only in a relaxed environment (the e2e suite and local workflow depend on it). A hardened deployment uses `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD`, or — when no password is supplied — a generated 192-bit password logged **once** at `CRITICAL` on first startup. The seeder also no longer creates a bootstrap admin when any super-admin already exists.
- **Production placeholder-key guard hardened**: the backend's production startup check refused known weak defaults but did **not** recognize the `.env.example` placeholder (`CHANGE_ME_auto_generated_on_install`), so a hand-copied `.env` could boot production with publicly-known JWT/encryption keys. Both the `JWT_SECRET_KEY` and `ENCRYPTION_KEY` checks now also reject any `change_me` placeholder value.
- **Predictable secret fallback removed from the installer**: when neither `openssl` nor `python3` was available, `setup-opentranscribe.sh` derived all credentials — including the MinIO at-rest encryption key — from the current timestamp (`date +%s`), making them brute-forceable. The fallback now reads `/dev/urandom` (cryptographically secure, coreutils-only), and setup aborts rather than ever generating predictable secrets.
- **Offline installer now generates the MinIO encryption key**: `install-offline-package.sh` left `MINIO_KMS_SECRET_KEY` at its invalid placeholder (with `MINIO_KMS_AUTO_ENCRYPTION=on`), which prevents MinIO from starting; it now generates a real key (and a `FLOWER_PASSWORD`) like the main installer.
- **Windows installer no longer bakes secrets into the package at build time**: `build-windows-installer.sh` generated all credentials (Postgres/JWT/encryption/MinIO-KMS) when the package was *built*, so every installation of the same distributed installer shared identical secrets. The package now ships `.env` with placeholders plus a new `generate-secrets.ps1` (CNG `RandomNumberGenerator`, UTF-8 no-BOM, idempotent — only replaces placeholder values) that `run_opentranscribe.bat` invokes on first launch, giving each installation unique credentials. Verified end-to-end under PowerShell 7.
- **Startup secret-guard test coverage**: new `tests/test_production_secrets_guard.py` (12 tests) locks the production validation behavior — placeholder/weak JWT and encryption keys, missing Redis password, `DEBUG=true`, and the dev-mode exemption.
- **Magic-byte validation on presigned upload completion**: bytes uploaded via the presigned path go browser→MinIO directly (never through the API), so `/files/complete` now range-reads the object header and runs `validate_uploaded_file` before dispatching to the pipeline — rejecting disguised files (e.g. an executable renamed `.mp4`) with a 400 and deleting the object + row. This brings the presigned path to security parity with the legacy multipart handler. Fail-safe: only a confirmed bad signature rejects; a transient read error logs and proceeds.
- **Redaction worker hardening**: the `celery-redaction` service runs with `no-new-privileges`, capped intra-op threads, and lower OS priority.
- **AWS credential encryption**: the AWS Access Key ID is stored AES-256-GCM encrypted (never returned; the response exposes only `has_access_key_id`), matching the existing secret-key model.
- **Frontend dependency advisories cleared**: `npm audit fix` brought known advisories (axios, @sveltejs/kit, dompurify, et al.) to 0.
- **Frontend production hardening (issue #174)**: a `dependency-audit` CI job (`npm audit` + `pip-audit`); the theme bootstrap externalized from `app.html` to a static `/theme.js` and the **CSP tightened to drop `script-src 'unsafe-inline'`** — moved to SvelteKit `kit.csp` hash mode, with the now-redundant CSP `script-src` directives removed from `nginx.conf` / `nginx-pki.conf` (verified zero console CSP violations); server-side enforcement of the speaker-label length cap (`SpeakerUpdate` `max_length`); and a documented AWS production / hardening guide (`docs/deployment/AWS_PRODUCTION.md`) capturing the security audit (no bundle secrets, no prod source maps, DOMPurify on all `{@html}`, server-side authz) plus the ALB + AWS WAF + ACM TLS + Secrets-Manager reference architecture.
- **Infrastructure host ports bound to loopback**: postgres, redis, opensearch (and admin port), minio (API + console), and flower now publish their host ports as `127.0.0.1:<port>:<container>` instead of `0.0.0.0`. These services are reached internally over the compose network (`postgres:5432`, `minio:9000`, etc.); the host ports exist only for local tooling/tests and are no longer exposed to the LAN. The application frontend/nginx ports are unchanged.
- **`no-new-privileges` on the remaining auxiliary containers**: added `security_opt: [no-new-privileges:true]` to nginx, keycloak, step-ca, lldap (LDAP test), and the Samba test share (the core services already had it), preventing setuid privilege escalation inside those containers.
- **Installer `.env` locked to owner-only (0600)**: `install-offline-package.sh` previously left the generated `.env` world-readable (`644`) after a recursive `755`; it is now `chmod 600` *after* the recursive pass so the file holding all generated secrets isn't re-loosened.
- **`OPENSEARCH_ADMIN_PASSWORD` now generated by the installers**: both `setup-opentranscribe.sh` and `install-offline-package.sh` generate a complexity-compliant admin password (upper+lower+digit+special, ≥8) so enabling the OpenSearch security plugin doesn't fail its bootstrap password check. It is only consumed when `OPENSEARCH_SECURITY_ENABLED=true`.
- **API keys no longer echoed at the setup prompt**: `setup-opentranscribe.sh` reads LLM provider API keys with `read -s` (no terminal echo) instead of plain `read`, so keys don't appear on-screen or in the scrollback during interactive setup.
- **Role is now the single source of truth for admin privileges**: `role ∈ {user, admin, super_admin}` is the sole authorization concept — `is_superuser` became a derived mirror of `role == 'super_admin'`, enforced by a DB CHECK constraint (migration `v369`, which also promotes the legacy default admin to `super_admin` and reconciles every existing row). `POST /admin/users` now requires `super_admin` to create admin/super-admin accounts, closing a privilege-escalation path where a regular admin could create a `super_admin`; `is_superuser` is always derived server-side, never taken from the client. (Authorization was already server-enforced — the JWT role claim is ignored and privileges load from the DB — but the two divergent concepts were checked inconsistently.) External IdPs (LDAP/Keycloak/PKI) grant at most `admin`: `super_admin` is local-only, and an existing local super-admin is never demoted by IdP group sync — important when the platform owner also belongs to an IdP admin group. New invariant test suite proves the constraint, derive-on-create, the escalation block, and that a forged token role claim is ignored.
- **Non-FIPS deployments issued FIPS-profile credentials**: token algorithm selection and the MFA backup-code hash context keyed off `FIPS_VERSION` — which defaults to `140-3` on every deployment — instead of the `FIPS_MODE` master switch, so ordinary installs issued HS512 JWTs (with a JWT key shorter than the 64 bytes HS512 requires) and PBKDF2 backup codes. Both now gate on `FIPS_MODE`, matching `core/security.py`; backup codes hashed under the old branch remain verifiable.
- **Revoking a share could still serve the revoked file's content from the chat retrieval cache**
  for up to 5 minutes (the cache TTL). Reproduced live: grant access → query (chunks present) →
  revoke → an identical re-query returned `cache_hit=True` with the revoked file's chunks still
  in the payload. The retrieval cache is deliberately ACL-blind (it keys on query/scope/settings/
  corpus-version, not on the caller's access), so an ACL change must invalidate it by bumping the
  corpus version — nothing did. Fixed at the one place every ACL rewrite already passes through:
  `update_file_access_index` now bumps the retrieval cache's corpus version after it finishes
  rewriting `accessible_user_ids`, including on partial failure. An endpoint-side bump was
  considered and rejected — the reindex is asynchronous, so bumping at the endpoint races the
  in-flight rewrite and can re-cache the revoked content for a fresh full TTL. **No operator
  action needed**; this closes automatically for all future share/permission changes.
- **Removing a user from a group via SCIM or an OIDC/LDAP identity-provider mapping did not
  update that group's shared files' search/chat visibility — indefinitely, not just for the
  cache TTL.** `update_file_access_index` (the task that rewrites which users can find or chat
  about a file via search) was dispatched only from the admin-UI group-membership endpoints; the
  SCIM group-membership service and the IdP group-mapping reconciler never dispatched it at all.
  A user deprovisioned from a group by their identity provider kept full search and RAG-chat
  visibility of every file shared with that group until some unrelated write happened to touch
  the same index rows — for a deployment that provisions access from an IdP, deprovisioning
  did not deprovision. Both SCIM's group-membership functions and the IdP mapping reconciler now
  dispatch the same reindex every admin-UI path already used, once per affected group, after the
  membership change is committed.

  ⚠️ **Action required if you provision group access via SCIM, OIDC or LDAP: run a full search
  reindex after upgrading.** The fix wires up *future* membership changes; it does **not**
  retroactively repair entries that went stale before the upgrade, and those do **not** heal on
  their own. `search_index_maintenance_task` only re-indexes files **missing** from the index
  (`search_maintenance_task.py:170`) — it never refreshes `accessible_user_ids` on a file that is
  already present. So a file that nobody happens to edit, rename or re-share again keeps its
  pre-upgrade access list **indefinitely**. A full reindex does fix it, because that path
  recomputes the field from scratch (`reindex_task.py:210`, via
  `PermissionService.get_users_with_file_access`). Trigger it from Settings → Search, or
  `POST /api/search/reindex`. Deployments that manage group membership only through the admin UI
  were never affected and need no action.

### Documentation

- **Authentication documentation rewritten against the shipped behaviour.**
  `docs-site/docs/authentication/` now carries `overview`, `ldap`, `oidc`, `pki` and a new
  `groups` page (IdP group mapping), all wired into the sidebar — previously only `overview` was,
  and the detail pages were unreachable from navigation. `keycloak.md` becomes a stub pointing at
  `oidc.md` (Docusaurus has no client-redirects plugin here, so the stub *is* the redirect), and
  `docs/KEYCLOAK_SETUP.md` is likewise a one-hop stub to the new `docs/OIDC_SETUP.md` because ~17
  links across the repo — including `scripts/test-all-auth.sh` and the release blog post — point
  at it. `docs-site/docs/features/authentication.md` and `docs-site/docs/user-guide/admin-panel.md`
  were rewritten too: both still described `AUTH_TYPE` (a setting nothing ever read), a two-tier
  privilege model, and a Keycloak-only SSO story. Surfaces that exist without an admin screen —
  IdP group mappings, `require_email_verification`, directory sync — are documented as
  API/settings-only rather than implied to have a panel.
- **Superseded planning prose removed from `docs/`**: `ProjectPlan.md`,
  `FORK_IMPLEMENTATION_PLAN.md`, `FORK_COMPARISON_vfilon.md`,
  `FRONTEND_AUTH_IMPLEMENTATION_PLAN.md`, `RELEASE_PLAN_v0.4.0.md`,
  `E2E_TEST_EXPANSION_PLAN.md`, `SPEAKER_PROFILE_FIX_PLAN.md`, `IMPLEMENTATION_AUDIT_REPORT.md`,
  `DOCUMENTATION_IMPLEMENTATION_SUMMARY.md`, `DOCUMENTATION_STRATEGY.md`,
  `DECEMBER_2025_INTEGRATION.md`, `OPTIMIZATION_ROADMAP.md` (superseded by
  `GPU_PIPELINE_OPTIMIZATION_PLAN.md`) and a stray `run.txt`. Each was checked for inbound
  references first; the only surviving mentions are inside historical CHANGELOG entries for
  already-published releases, which are left alone as a matter of record.
- **Homepage version badge single-sourced from `VERSION`**: the docs site hard-coded `v0.4.0` in `src/pages/index.tsx` and had drifted a release behind. `docusaurus.config.ts` now reads the repo-root `VERSION` file at build time and exposes it via `customFields`, so the badge can never disagree with what shipped. The Docker build context is `docs-site/`, which cannot reach `../VERSION`, so the value is threaded through as an `OT_VERSION` build arg (`opentr.sh` and both compose overlays pass the existing `APP_VERSION`); an unreadable or malformed version omits the badge rather than rendering a stale or `unknown` value. `VERSION` was added to the `deploy-docs` workflow's trigger paths so a release bump actually redeploys the site.
- **Mobile layout fixes (phone / tablet)**: the homepage scrolled sideways on every phone viewport (~200 px of overflow on a 375 px screen). Two independent flexbox bugs caused it — the hero install command and the comparison table were both centered flex items whose default `min-width: auto` prevented them from shrinking, pushing their left edges off-screen where no scrolling could reach them. Both are now block-level scroll containers. Document-level horizontal overflow is 0 px at 375/393/412/768/1366/1440 px.
- **Comparison table usability**: the 12-column homepage table now scrolls horizontally with the "Feature" column pinned via `position: sticky`, so a value in the rightmost column is still attributable to its row on a phone. Sticky cells were initially transparent because Infima leaves `--ifm-background-color` as `transparent` in light mode; a new opaque `--ot-bg` token backs anything that must occlude scrolling content.
- **All markdown tables are scrollable and accessible**: a new `ScrollableTable` component (wired in through `src/theme/MDXComponents.tsx`) wraps every markdown table in a scroll container with edge-fade affordances. This replaces Infima's `table { display: block; overflow: auto }`, which scrolled but stripped the element's implicit table semantics for screen readers; tables are now real `display: table` elements again, and only genuinely scrollable ones become keyboard tab stops.
- **Broken-link enforcement**: `onBrokenLinks` and `onBrokenAnchors` are both `throw` (previously `warn`), so a bad cross-reference fails the build instead of shipping. The site currently builds clean.
- **Reference corrections**: repository links across `docs-site/docs/` now point at `attevon-llc/OpenTranscribe` following the org transfer (Docker Hub images remain `davidamacey/opentranscribe-*` — that account did not move); two blog posts linked the never-registered `docs.opentranscribe.io` and now use the live `docs.opentranscribe.app`; the "pin a specific version" example in the upgrade guide no longer suggests the long-superseded `v0.3.0` tag.
- **Dark-mode parity**: the comparison table's supported/unsupported markers used hard-coded hex values that lost contrast on dark backgrounds; both now follow theme tokens and carry accessible labels.
- **Screenshots & Visual Guide published** (`getting-started/screenshots`): a 15-section visual walkthrough covering login through upload, processing, transcripts, speaker management, AI features, collections, bulk operations, and administration. The page existed but was disabled behind an underscore prefix and was unreachable — its image component was defined as `export const Img = ({src}) => <Img src={useBaseUrl(src)} />`, which rendered itself and recursed until the stack blew, and its 51 captions were indented inside their JSX wrapper so MDX parsed them as markdown paragraphs, emitting `<p>` inside `<p>` (invalid HTML, React hydration failure on every viewport). Both are fixed, images are lazy-loaded with async decoding (51 full-size screenshots on one page), and its four dead category-index links (`/docs/user-guide`, `/docs/installation`, `/docs/configuration`, and `/docs/api`, which never existed) now point at real pages. This surfaces 50 screenshots that were on disk but referenced by no published page.
- **Removed the superseded `_intro.mdx` orphan**: same self-referential image component, imported by nothing, excluded from the build, and factually stale (claimed OpenSearch 3.3.1 against the shipped 3.4, and a 7-language UI against the current 12 locales). Its content is covered by the published `getting-started/introduction`.

### Breaking Changes

#### `MediaFile.error_category` renamed to `error_reason` on the wire (issue #786)

`GET /api/files/{uuid}`, `GET /api/files` and `GET /api/tasks` sent a field called
`error_category`, but the backend also has an *unrelated* `error_category` — the retry-policy
classification (`app.utils.error_classification.ErrorCategory`) stored on
`media_file.error_category` — with the same field name and a colliding `unknown`/`worker_lost`
vocabulary. The wire field is renamed to `error_reason` to make it unambiguous which vocabulary
a client is reading (`app.services.error_categorization_service.UserErrorReason`), and so the
retry-policy column can no longer reach the wire under a name that suggests it already does.
The database column `media_file.error_category` is unchanged — this is a response-shape rename
only. Any script reading `error_category` from a file/task JSON response should read
`error_reason` instead.

#### Deployment configuration moved from `admin` to `super_admin`

Six admin panels now require the `super_admin` role instead of `admin`: **ASR provider**,
**Engine configuration**, **Backups**, **Media Mirror**, **Watch sources**, and the
**Redaction policy** floor. They configure how the deployment runs, and four of them store
infrastructure credentials (S3 keys, SMB passwords, SMTP passwords) that a team-level admin has
no reason to read or replace.

**If a plain `admin` administers those panels today, promote them to `super_admin`** (Settings →
Users → Role) before upgrading, or move the work to an existing super_admin. Nothing else changes
tier: user accounts, tasks, search and speaker maintenance stay at `admin`.

#### An OIDC login no longer takes over a local account with the same email address

Signing in through an identity provider used to adopt any existing account whose `email` matched,
regardless of what the provider actually asserted about that address. It now does so only when the
provider sets `email_verified: true`, and **never** for a `super_admin` account.

**This closes the path on two common providers**: Authentik hardcodes `email_verified` to `false`,
and Entra ID omits the claim entirely (absent is treated as unverified — the check fails closed).
On those, an OIDC login that previously absorbed a pre-existing local account now fails with the
same generic error as a bad credential, and is audited with `error_code ACCOUNT_LINK_REFUSED`.

**Remedy — pick one, per account:**

1. **Link it deliberately.** Set that account's `oidc_subject` (LDAP: `ldap_uid`; PKI:
   `pki_subject_dn`) to the provider's identifier for the person. A subject match is never
   re-litigated, so the login proceeds normally afterwards.
2. **Change one of the two addresses**, so there is no coincidental match and the OIDC login
   provisions its own account.

Doing nothing leaves the person unable to sign in via OIDC while the duplicate address exists.
There is no setting to restore the old behaviour: the address is an attribute the external
directory controls, so "trust it unconditionally" is the account-takeover vector this closes.

#### The OIDC surface is renamed — configuration keys, routes and the admin tab

Config keys are `oidc_*`, the admin tab is **OIDC**, and the routes are `/api/auth/oidc/login`
and `/api/auth/oidc/callback`. **No identity provider needs reconfiguring** (the registered
redirect URI points at the SPA's `/login` page), and **every `KEYCLOAK_*` environment variable
keeps working permanently** — the legacy spelling even wins when both are set. Stored database
configuration is renamed automatically by migration `v379`.

What does break: a script that writes `PUT /api/admin/auth-config/keycloak`, reads a
`keycloak_*` key out of `GET /api/admin/auth-config`, or calls
`/api/auth/keycloak/{login,callback}` directly. `GET /api/auth/methods` reports `"oidc"` in
`methods`; its `keycloak_enabled` field is retained for **one minor release** so a cached SPA
bundle keeps rendering the SSO button, and will be removed after that.

#### `PKI_TRUSTED_PROXIES` is now required whenever PKI is enabled

Header-sourced PKI authentication is **refused** when no trusted proxy is allow-listed, instead of
being accepted with a warning. Hardened deployments already refused to *start* in that
configuration, so this is a change only for development and evaluation stacks that enabled PKI
through the admin UI. Set it to the address the backend sees the reverse proxy arrive from.

#### `POST /api/auth/token/refresh` now requires the CSRF header for cookie-authenticated clients

It mints a new session from the refresh cookie alone, which is exactly what a forged cross-site
request would target, so it is no longer CSRF-exempt. Browsers are unaffected — the SPA already
double-submits the token, and the CSRF cookie's lifetime was extended to match the refresh
cookie's so an idle session still has one. **A non-browser API client that sends cookies must now
send `X-CSRF-Token` too**; clients using `Authorization: Bearer` are exempt as before.

#### `GET /api/auth/methods` no longer always advertises `local`

`methods` previously contained `"local"` unconditionally. It now reflects
`local_enabled`, so a deployment whose identity lives entirely in an external IdP reports only the
methods it actually accepts. The response also gained `local_enabled` and `allow_registration`.

#### Interactive API docs are withheld in a hardened environment

`/api/docs`, `/api/redoc` and `/api/openapi.json` return 404 unless `ENABLE_API_DOCS=true`. They
remain available in development.

#### API — `GET /api/files/{uuid}` returns tag objects instead of tag names (issue #326)

`MediaFileDetail.tags` was `list[str]` — the serializer selected `Tag.name` and nothing else — while
`GET /api/tags`, `POST /api/tags`, and `POST /api/tags/files/{uuid}/tags` all returned `Tag`
objects. Three surfaces, two shapes. The file-detail payload now carries the **same object** the tag
endpoints serve, so there is one definition of a tag on the API.

**Before** (`GET /api/files/{uuid}`):

```json
{
  "uuid": "019ec90a-1b2c-7def-8000-000000000001",
  "filename": "quarterly-review.mp4",
  "tags": ["Important", "Meeting"]
}
```

**After** (`GET /api/files/{uuid}`):

```json
{
  "uuid": "019ec90a-1b2c-7def-8000-000000000001",
  "filename": "quarterly-review.mp4",
  "tags": [
    { "uuid": "019ec90a-3f41-7aaa-8000-0000000000a1", "name": "Important", "source": "manual" },
    { "uuid": "019ec90a-3f41-7aaa-8000-0000000000a2", "name": "Meeting", "source": "auto_ai" }
  ]
}
```

`uuid` (string, UUID) and `name` (string) are always present; `source` is nullable and is `"manual"`
for a user-applied tag, `"auto_ai"` for one applied by the auto-labeling LLM.

**Why**: `source` is the only thing that distinguishes an AI-applied tag from a manual one, so
dropping it meant the file-detail page could not badge AI tags after a reload without a second
request; and `uuid` matters now that `v374_add_tag_user_id` makes tag names unique only **per
owner**, so a name is no longer a stable identifier for a tag row.

**Scope — exactly one endpoint changed.** `GET /api/files` (the gallery/list endpoint) has **no
`tags` field at all**, before or after; its response schema `MediaFile` never carried one, and none
was added here (the list serializer would need a per-row tag query). `GET /api/tags`, `POST
/api/tags`, `GET /api/tags/unused`, `POST /api/tags/files/{uuid}/tags`, and `DELETE
/api/tags/files/{uuid}/tags/{tag_name}` are all unchanged — they already returned objects, and the
delete route is still keyed by tag **name**.

**Not changed**: routes (no route added, removed, or re-pathed), permissions, and tag visibility.
The serializer returns exactly the tags attached to the file, as it did before; `endpoints/tags.py`
already made every tag on an accessible file fully visible to that caller via the
"attached to a file in the accessible-files subquery" arm of `_visible_to`, so the extra fields
disclose nothing `GET /api/tags` did not already return to the same user. The OpenSearch search
index still stores tags as a `keyword` array of names, so `tags` on a **search hit** is still
`string[]`.

**Frontend**: this deletes the shim that made the mismatch survivable — `TagsEditor` no longer
coerces incoming strings into objects with fabricated `temp-<name>` uuids, and `TagsSection` is
typed `MediaFileDetail` instead of `any`.

#### `DELETE /api/tags/cleanup` no longer sweeps every account by default

The endpoint previously always deleted every unreferenced tag across **all** accounts, while its
read-only sibling `GET /api/tags/unused` was already scoped to the caller — so an admin who
reviewed their own unused tags and then ran cleanup could irreversibly delete tags they were never
shown, owned by other users.

**It now defaults to the caller's own tags.** The deployment-wide sweep is still available but
must be named and acknowledged explicitly: `?scope=all_users&confirm=true` (the same double
opt-in used by `POST /api/org-admin/gdpr/erase-organization`). A bare `scope=all_users` without
`confirm` now returns 400.

**If a script or runbook relies on the old deployment-wide default, add
`?scope=all_users&confirm=true`** to preserve prior behaviour.

### Upgrade Notes

- **⚠️ READ THIS IF YOU HOST OR REDISTRIBUTE OpenTranscribe — the AGPL-3.0 obligations are now
  stated explicitly** (issue #862). The licence has always been the GNU Affero General Public
  License v3.0; what changed is that the full text now ships with the software, is surfaced
  in-app, and carries the **§13 network-use source offer**. AGPL §13 means that if you run a
  modified version and let users interact with it **over a network**, those users must be
  offered the corresponding source of your modified version. This is not a licence change and
  it imposes nothing new — but if you have been running modified code as a hosted service, this
  is the release that makes the obligation visible to your users. Every first-party manifest and
  production image now declares `AGPL-3.0-only` (the SPDX id; the previously-used bare
  `AGPL-3.0` is deprecated), and the generated SBOM reports it (#886).

- **⚠️ ACTION REQUIRED — the backend will REFUSE TO START if your `.env` lacks production
  secrets.** Security enforcement changed from fail-open to fail-closed (issue #284 A0.3):
  `ENVIRONMENT` now defaults to `production` and the gate is `settings.is_hardened` rather than
  `ENVIRONMENT in ("production", "prod")`. In v0.4.x, `ENVIRONMENT` defaulted to `development`,
  so a deployment that never set it — which is the documented normal case, since `.env.example`
  ships it commented out — **skipped every production secret check**. v0.5.0 enforces them.

  The upgrade fails with `ValueError: REDIS_PASSWORD is required in production environment` and
  the stack stays down. Caught by the release rehearsal (v0.4.1 → v0.5.0); see issue #410.

  **Before upgrading**, ensure your `.env` has all of:

  ```bash
  # Add a Redis password if you do not have one:
  echo "REDIS_PASSWORD=$(openssl rand -hex 16)" >> .env
  ```

  and that `JWT_SECRET_KEY` / `ENCRYPTION_KEY` are not the shipped placeholders, `DEBUG` is not
  enabled, and — if OIDC is configured — `OIDC_VERIFY_AUDIENCE` is set. A single-user install on
  a trusted network that wants the old behaviour can instead set `ENVIRONMENT=development`, but
  that disables every hardening control and is not recommended for anything reachable.

- **ACTION REQUIRED if a plain `admin` manages deployment settings**: the ASR provider, Engine
  configuration, Backups, Media Mirror, Watch sources and Redaction policy panels now require
  `super_admin`. Promote those accounts (Settings → Users → Role → Super Admin) before upgrading,
  or hand the work to an existing super_admin. **Creating additional super_admins is now possible
  from the UI** — the role select previously offered only `user` and `admin`, so the tier could not
  be granted at all without direct API access.
- **ACTION REQUIRED if you use OIDC with Authentik or Entra ID (or any provider that does not
  assert `email_verified`): an OIDC login will no longer take over a pre-existing local account
  with the same email address.** Authentik hardcodes `email_verified` to `false` and Entra ID
  omits the claim, and an absent claim is treated as unverified, so on those providers the
  takeover path is now closed. Affected users get the same generic login failure as a bad
  credential (deliberately — a distinct message would tell an attacker which addresses exist);
  look for `error_code ACCOUNT_LINK_REFUSED` in the audit log to identify them.
  **Remedy, per account:** either link it deliberately — set that account's `oidc_subject` (or
  `ldap_uid` / `pki_subject_dn`) to the provider's identifier for that person, after which the
  match is on the subject and is never re-litigated — or change one of the two email addresses so
  there is no coincidence and the login provisions its own account. There is no flag to restore
  the old behaviour: the address is an attribute the external directory controls, and trusting it
  unconditionally is an account-takeover path. `super_admin` accounts are **never** linked by
  email, verified or not.
- **The OIDC configuration surface is renamed, and existing setups keep working.** Your
  `KEYCLOAK_*` environment variables need no change — ever — and stored database configuration is
  renamed automatically by migration `v379`. **No identity-provider reconfiguration is needed**:
  the registered redirect URI points at the SPA's `/login` page, not at the backend routes that
  were renamed. Update only if you have a script that writes
  `PUT /api/admin/auth-config/keycloak`, reads `keycloak_*` keys from the config API, or calls
  `/api/auth/keycloak/*` — those become `oidc`. `GET /api/auth/methods` reports `"oidc"`; the
  `keycloak_enabled` field is kept for one more minor release so a cached SPA bundle keeps
  working.
- **New auth settings are all opt-in and default to today's behaviour.** `oidc_allowed_groups`
  empty = admit everyone (previously JIT provisioned every identity unconditionally);
  `require_account_approval` false = accounts usable immediately; `directory_sync.enabled` false
  with `dry_run` true; `pki_allow_password_fallback` true; `password_max_age_days` only forces a
  change for accounts that actually have a recorded `password_changed_at`. **If you point OIDC at
  a corporate realm, set `oidc_allowed_groups`** — otherwise every identity in that realm can
  provision an account.
- **Directory sync is worth arming deliberately.** Enable it with `directory_sync.dry_run=true`,
  read `directory_sync.last_result` for a few days, and only then set `dry_run=false`. The pass
  **disables accounts and revokes their sessions**; `directory_sync.max_disables_per_run`
  (default 10) is what stops a wrong search base or group DN from disabling the deployment in one
  run. There is no admin panel for it yet — it is six `SystemSettings` rows.
- **Password resets, invitations and verification links need a working mail transport.**
  Designate one email configuration to carry authentication mail (Settings → Watch Sources →
  Email configurations, then the auth-mail designation), or leave it undesignated and configure
  the `SMTP_*` environment transport. **A stock deployment has neither**, so invitations and
  self-service password resets will not be delivered until you set one up. Reset links are no
  longer written to the application log as a fallback.
- **ACTION REQUIRED for PKI deployments: set `PKI_TRUSTED_PROXIES`.** Header-sourced PKI
  authentication is refused when no trusted proxy is allow-listed, where it was previously accepted
  with a warning. Hardened deployments already refused to start without it, so this affects
  development and evaluation stacks that enabled PKI through the admin UI. Set it to the address
  the backend sees your reverse proxy arrive from (e.g. `127.0.0.1,10.0.0.0/8`).
- **Existing sessions end on upgrade.** Access tokens now carry a purpose claim and tokens minted
  before the upgrade do not have one, so they are rejected and users sign in again once. This is
  deliberate: accepting an unmarked token would leave the MFA-bypass path open for the lifetime of
  every token already in circulation.
- **Self-registration and local password login are now real switches.** The admin UI has shown an
  "Allow self-registration" toggle since v0.4.0 that was wired to nothing — the endpoint read the
  `ALLOW_OPEN_REGISTRATION` environment variable instead, and that variable had no mapping to the
  database key, so flipping the switch did nothing. It works now, as does a new `local_enabled`
  companion. **If you set `ALLOW_OPEN_REGISTRATION=false` in `.env` as a workaround, that still
  applies** (the environment remains the fallback), but the database value now takes precedence
  once you save the panel — check Settings → Authentication → Local reflects what you intend.
  For an LDAP- or OIDC-owned deployment the combination is `local_enabled=false`,
  `allow_registration=false`; an **active `super_admin` is always exempt** from `local_enabled` so
  you cannot lock yourself out of the screen that undoes it.
- **API clients that authenticate with cookies must send `X-CSRF-Token` on token refresh.** Bearer
  clients and browsers are unaffected.
- **`GET /api/auth/methods` may no longer list `local`**, and gained `local_enabled` /
  `allow_registration`. Anything asserting `"local" in methods` should assert on the flag instead.
- **Interactive API docs are withheld when hardened.** Set `ENABLE_API_DOCS=true` to restore
  `/api/docs`, `/api/redoc` and `/api/openapi.json` on a hardened deployment.
- **Every session ends once more at the login-banner and session-timeout rollout.** If
  `login_banner_enabled` is on, every user is asked to acknowledge the banner again the first time
  they load the app after upgrading — the acknowledgment is now enforced server-side, and an
  acknowledgment recorded before the wording last changed no longer counts. Session idle and
  absolute timeouts do **not** retroactively invalidate anything: their columns are nullable and
  un-backfilled, treated as "no cap recorded", and stamped on each session's first rotation.
- **Migrations `v378_idp_group_mapping`, `v379_rename_keycloak_config_to_oidc`,
  `v380_oidc_identity_columns` and `v381` apply automatically on backend startup** (dev) or via
  `alembic upgrade head` (production). `v379` moves the stored auth-config keys and carries the
  ciphertext across **unchanged** — no decrypt/re-encrypt, so `ENCRYPTION_KEY` is not needed for
  the rename. `v380` is a **single transaction** on purpose: a half-applied state would either
  lock out every OIDC user or exempt them from MFA enrolment. It also drops a duplicate
  `auth_type` CHECK constraint that had been re-asserted by three earlier revisions — one rule,
  one owner — and its consistency test pins that exactly one remains.
- **Migration `v377_harden_user_auth_invariants` applies automatically on backend startup** (dev)
  or via `alembic upgrade head` (production). It makes `user.role` and `user.auth_type` NOT NULL and
  adds an `auth_type` CHECK. Rows carrying a NULL role are repaired to `user` with the superuser
  mirror recomputed, and an unrecognised `auth_type` is repaired to `local` — both backfills only
  ever remove privilege, never grant it. A correctly-migrated database has neither and the backfills
  are no-ops.
- **Flower's persistent database moved off the code directory.** It was mounted at `/app`, which is
  where the application code lives, so the named volume shadowed the image's code and pinned Flower
  to whatever it contained when the volume was first created — a rebuilt image was never picked up.
  It now lives under `/app/temp`. Existing deployments can delete the old `flower_data` volume
  (`docker volume rm <project>_flower_data`); it holds only task history.
- **The Queue Dashboard link now works on every deployment, and is admin-only.** `/flower/` was
  served only by the optional nginx overlay, so the button 404'd on prod and PKI stacks; it is now
  proxied by the frontend image too, gated by an `auth_request` check against the app session, and
  hidden from non-admins. Flower exposes task names and arguments, so it was previously reachable
  by any logged-in user (and, where the overlay injected credentials, by anyone who could load the
  origin).

- **Redaction runs that hit a detector failure are now marked `failed`, and are NOT retried automatically**: previously such a run was recorded as `done` with empty spans, so a transcript that was never fully scanned looked permanently clean. It is now recorded honestly as `failed`, with the failed detector names logged at `ERROR`. Two consequences worth knowing:
  - **Nothing blocks.** `failed` never withholds a transcript (only `pending`/`processing` do), so users see their transcripts exactly as before. You may simply start seeing `failed` where you previously saw `done` — that is the fix surfacing pre-existing failures, not a new fault.
  - **Re-detection is a deliberate action, not automatic.** The lazy re-dispatch on read only fires for files that have *never* been scanned (status `NULL`), so a `failed` file stays failed until you re-run detection — `redaction.reindex_all`, or the admin re-detect path. This is intentional: retrying on every read would let a persistently failing detector (missing model, no VRAM, dead LLM provider) hammer the `celery-redaction` worker with a job that cannot succeed. Bounded automatic retry with an attempt counter is deliberately left as future work. **Treat `failed` as "a human should look"** — check the worker logs for the detector names.
- **Alert on `security_state_degraded_total`**: a non-zero rate on this new Prometheus counter means a security control is running without its shared state store (see Security). On AWS, run **ElastiCache for Redis with Multi-AZ and automatic failover** rather than a single Redis container, so the degraded window is seconds of failover instead of the length of an outage. Note Redis is also the Celery broker, so a Redis outage stops transcription regardless — highly available Redis protects throughput and security posture together. Managed Redis with encryption in transit: point `REDIS_URL` at `rediss://` and Celery enables TLS for both the broker and the result backend. Full detail in `docs-site/docs/operations/production-deployment.md`.
- **ACTION REQUIRED — production deployments must set real secrets before upgrading**: hardening now fails closed (see Security), so a deployment still running a default or placeholder `JWT_SECRET_KEY` / `ENCRYPTION_KEY`, or with no `REDIS_PASSWORD`, will **refuse to start** instead of booting insecurely as it silently did before. Set real values (the installer generates them; `.env.example` documents each) before upgrading. To relax intentionally — a LAN-only or evaluation stack — set `ENVIRONMENT=development` explicitly. `./opentr.sh start dev` needs no change.
- **ACTION REQUIRED — production admin login changes**: the `admin@example.com` / `password` super-admin is no longer seeded outside development. Existing accounts are untouched and you keep signing in as before. On a **new** production deployment, either set `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD`, or grep the backend startup log for `GENERATED password` to retrieve the one-time generated credential and change it after first login.
- **Breaking — removed media endpoints**: external consumers of `GET /api/files/{uuid}/video`, `/simple-video`, `/content`, `/download`, and `/download-with-token` must migrate to `GET /api/files/{uuid}/stream-url` (playback) and `POST /api/files/{uuid}/prepare-download` (downloads).
- **Breaking — bulk export endpoint**: `POST /api/files/bulk-export` (sync streamed ZIP) is replaced by `POST /api/files/bulk-export/prepare` + the SSE `GET /api/files/bulk-export-stream`.
- **Breaking — file-detail `tags` payload (issue #326)**: **if your script reads `tags` from `GET /api/files/{uuid}` as strings, read `tag.name` instead** — e.g. `file.tags.map(t => t.name)` in JS, `[t["name"] for t in file["tags"]]` in Python. `"Important" in file["tags"]` and `", ".join(file["tags"])` are the two patterns that break. There is no migration and no server-side action: this is a response-shape change only, routes/permissions/tag-visibility are unchanged, and `GET /api/files` (list) still sends no `tags` field. Full before/after JSON in Breaking Changes above.
- **Breaking — file fingerprints regenerated**: the server-side `imohash` fingerprint now uses the real `imohash` package (murmur3 over sampled windows + size) instead of the previous hand-rolled blake2b stand-in, so **every existing `media_file.imohash` value changes**. A one-time recompute runs automatically on first startup after upgrade (`asyncio` task gated by the `imohash_package_recompute_complete` system-settings flag, same pattern as the thumbnail/embedding migrations) and overwrites all rows via fast ranged reads — no manual action required. Cross-pipeline dedup (watch sources, re-upload detection) is unreliable for not-yet-recomputed rows until it finishes; an admin "Recompute File Fingerprints" button is available to re-trigger it.
- **New required service**: deployments must run the new `celery-redaction` worker — redaction detection runs once per transcript regardless of user settings. It is included in the standard compose overlays; no action is needed when using `./opentr.sh`.
- **Breaking (unreleased-master only) — v367 schema rewritten**: the cloud-seams migration was rewritten in place to be vendor-neutral (`external_id`/`external_org_id`; billing columns removed from core). No tagged release shipped the old shape; deployments tracking unreleased master (or commercial pins) are repaired automatically by the new `v371` migration, which renames the legacy columns idempotently on startup — no manual action required.
- **Breaking — tag ownership split (`v374_add_tag_user_id`)**: `tag.name` is **no longer globally unique**, so anything reading the table directly (a report, an export script, a `SELECT ... FROM tag WHERE name = ?`) can now get several rows back and must scope by `user_id` or join through `file_tag`. The migration backfills automatically on backend startup and needs no manual step: every tag attached to at least one file is claimed by the **lowest-numbered** owning user, and a tag attached to files owned by *several* users is **split** — each additional owner gets their own copy (same name/source/normalized name, fresh uuid) with only their `file_tag` rows repointed at it, so no file loses a tag and nobody inherits another account's row. Tags attached to no file stay ownerless and become **system tags**, visible to everyone — this is what keeps the seeded picker defaults in place. A seeded default that happened to be in use (someone had tagged a file "Meeting") is claimed like any other attached tag; the seeder recreates the ownerless row on the same startup, so the shared vocabulary is whole again and the claiming user keeps their attachment. Expect the tag list to *shrink* for most users after upgrade — that is the fix: you now see your own tags, the system vocabulary, and tags on files shared with you, instead of everyone's. `DELETE /api/tags/cleanup` (admin) still sweeps deployment-wide but now skips system tags, which are unattached by nature. The `downgrade()` is deliberately partial: it drops the column and indexes but does **not** restore the global `UNIQUE (name)` when the split produced duplicate names, since merging them would silently re-share one user's tag with another. One residue to be aware of: `GET /api/tags` is read-through cached in Redis for 5 minutes (`TTL_TAGS`), so a user whose list was cached just before the upgrade can still be served the pre-fix (leaky) payload until that key expires — flush `cache:tags:*` if you want the fix to take effect instantly.
- **Database migrations** `v360_add_file_pipeline_timing`, `v361_add_media_file_imohash`, `v362_add_pipeline_timing_markers`, `v363_add_asr_access_key_id`, `v364_add_content_redaction`, `v365_add_prompt_shared_by`, `v366_add_watch_sources`, `v367_add_cloud_seams` (rewritten), `v368_uuid_native_type_guard`, `v369_superuser_role_invariant`, `v370_add_media_file_quarantine`, `v371_repair_cloud_seams_columns`, `v372_add_audit_organization_id`, `v373_add_cluster_organization_id`, `v374_add_tag_user_id`, `v375_add_chat_tables`, `v376_add_chat_projects`, `v377_harden_user_auth_invariants`, `v378_idp_group_mapping`, `v379_rename_keycloak_config_to_oidc`, `v380_oidc_identity_columns`, `v381_approval_state`, `v382_scim_tokens`, and `v383_saml_auth_type` apply automatically on backend startup (idempotent). No manual `alembic` step is required in dev.
- **New env vars** are optional (sensible coded defaults): redaction tuning (`REDACTION_*`, `DOWNLOAD_REDACTION_MODELS`, `PRELOAD_REDACTION_MODELS`), derived-cache retention (`DERIVED_CACHE_RETENTION_DAYS`), hybrid mode (`WHISPER_HYBRID_MODE`, `WHISPER_HYBRID_CPU_MODEL`), engine/multi-GPU (`ENGINE_GPU_SPLIT`, `ENGINE_TRANSCRIBER_BACKEND`, `ENGINE_DIARIZER_BACKEND`, `GPU_TRANSCRIBE_DEVICE_ID`, `GPU_DIARIZE_DEVICE_ID`), DB pool (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`), `SEARCH_LARGE_TRANSCRIPT_CHUNKS`, `FFMPEG_THREADS`, and timing (`ENABLE_BENCHMARK_TIMING`). Boundary-correction and redaction behavior is primarily DB/admin-UI driven. `MEDIA_URL_EXPIRE_SECONDS` default changed 300→21600 (6h).
- **Optional multi-GPU split**: enable with `ENGINE_GPU_SPLIT=true` and launch via `./opentr.sh start dev --with-gpu-split` (runs dedicated `gpu-transcribe` / `gpu-diarize` workers). Without those workers, leave it off — tasks would otherwise wait on an unstaffed queue.
- **Hybrid mode** auto-activates on small-VRAM CUDA GPUs and on macOS (`WHISPER_HYBRID_MODE=auto`); force with `true`/`false`. No action needed for standard A6000-class GPUs.
- **Watch sources**: to watch a local folder, mount it via `WATCH_HOST_PATH` (the only watch env var; defaults to `./watch`) and start with `./opentr.sh start dev --with-watch` — every other watch setting (per-source connections/credentials/schedules and the global tuning knobs) is DB-backed and managed live from the admin UI with no restart. New backend dependencies `smbprotocol`, `msal`, and `watchdog` are added to `requirements.txt` (installed automatically on image build). New optional test container: `./opentr.sh start dev --with-smb-test`. **Email notifications are experimental** — delivery has not yet been verified against a live SMTP/M365/Exchange provider; test your configuration before relying on it.

- **ACTION REQUIRED if a script or runbook calls `DELETE /api/tags/cleanup` expecting the old
  deployment-wide sweep**: it now defaults to the caller's own tags. Add
  `?scope=all_users&confirm=true` to preserve the previous behaviour; a bare `scope=all_users`
  without `confirm` is now a 400.

## [0.4.1] - 2026-04-14

### Overview

Patch release fixing LDAP group filtering for Active Directory Distinguished Names (issue #188) and adding Keycloak-as-PKI-broker compliance for government/FedRAMP deployments.

### Fixed

- **LDAP group DN parsing** ([#188](https://github.com/davidamacey/OpenTranscribe/issues/188)): Group lists containing full Active Directory DNs (e.g. `CN=Whisper_Users,CN=Users,DC=domain,DC=local`) were silently broken because the code split on commas — which are structural delimiters inside DNs. Group lists now use **semicolons** as the multi-group separator. A single full DN with no semicolons is treated as one group correctly. Existing simple group names (no `=` characters) continue to work unchanged.
- **PKI admin DN parsing**: `PKI_ADMIN_DNS` suffered the same comma-split bug. Fixed to use semicolon-delimited parsing via the same shared helper.
- **Government cert display name**: Government X.509 certificates carry space-separated CNs in the form `LastName FirstName emailusername`. `extract_display_name_from_gov_dn()` now parses this 3-token format and renders it as `First Last`.

### Added

- **Keycloak-as-PKI-broker support**: When Keycloak acts as the X.509/PKI broker (government CAC/PIV deployments), cert claims injected into the OIDC token are now extracted and stored on the user record. Both short claim names (`cert_dn`, `cert_serial`) and Keycloak's `x509_cert_*` aliases are handled automatically.
- **PKI admin promotion via Keycloak**: Users authenticating through Keycloak with a cert DN listed in `PKI_ADMIN_DNS` are promoted to admin even if they lack the Keycloak realm role — matching the standalone PKI auth behaviour.
- **Documentation**: New "Government / FedRAMP: Keycloak as X.509 PKI Broker" section in `docs/KEYCLOAK_SETUP.md` covering authenticator setup, cert claim mapping table, DN format, and `PKI_ADMIN_DNS` configuration.

### Upgrade Notes

- **LDAP group list format change** — If you previously used comma-separated group names that happened to work (e.g. `GroupA,GroupB` where neither name contained `=`), update to semicolons: `GroupA;GroupB`. Full AD DNs **must** use semicolons: `CN=Group1,DC=domain,DC=local;CN=Group2,DC=domain,DC=local`.
- `PKI_ADMIN_DNS` also switches to semicolon delimiters if you have multiple DNs.
- No database migrations required.

## [0.4.0] - 2026-03-22

### Overview

Major release combining enterprise-grade authentication, native transcription pipeline, neural search, GPU optimizations, cloud ASR providers, comprehensive speaker intelligence, Progressive Web App support, a frontend security hardening sprint, and dozens of features built from processing 1,400+ real-world recordings over two months of development (281 commits). This release significantly improves security, performance, search capabilities, and mobile usability.

### Added

#### Enterprise Authentication System
- **Multi-Method Authentication**: Support for 4 simultaneous authentication methods:
  - Local authentication with bcrypt hashing
  - LDAP/Active Directory integration with auto-provisioning
  - OIDC/Keycloak with identity federation and social login
  - PKI/X.509 certificate authentication with OCSP/CRL revocation checking
- **Super Admin Configuration UI** - Comprehensive settings interface for managing authentication methods without restart
- **Multi-Factor Authentication (MFA)** - RFC 6238 compliant TOTP with Google Authenticator, Authy, Microsoft Authenticator compatibility
- **Password Policies** - FedRAMP IA-5 compliant password requirements with complexity, history, and expiration
- **Account Lockout** - NIST AC-7 compliant protection with configurable failed attempt thresholds and progressive lockout
- **Rate Limiting** - Per-IP and per-user rate limiting for authentication and API endpoints
- **Audit Logging** - Comprehensive authentication audit trail in structured JSON/CEF format with OpenSearch integration
- **Session Management** - JWT token-based sessions with refresh token rotation and concurrent session limits
- **Database-Driven Configuration** - All auth settings stored encrypted (AES-256-GCM) in database, accessible via admin UI

#### PyAnnote v4 Migration & Optimization
- **Automatic Migration System** - Admin UI for seamless migration from PyAnnote v3 to v4 with progress tracking
- **Speaker Overlap Detection** - Identifies and visualizes overlapping speakers with confidence scoring
- **Warm Model Caching** - Eliminates 40-60 second cold-start delays by pre-loading models on startup
- **Fast Speaker Assignment** - Efficient speaker assignment using WhisperX's built-in speaker mapping
- **Flexible Embedding Mode** - Per-file toggle between PyAnnote v3, v4, or auto-detection
- **Native Word-Level Timestamps** - Always-on word-level timestamps for all 100+ languages via cross-attention DTW (no separate alignment model needed)
- **Asynchronous Embedding Extraction** - Non-blocking speaker embedding processing

#### OpenSearch Native Neural Search
- **ML Commons Integration** - Native OpenSearch neural search using ML Commons plugin
- **Server-Side Embeddings** - Embedding generation moved from client to server for better performance
- **Hybrid Search** - Combines BM25 full-text with neural semantic search using RRF merging
- **Model Registry** - 6 embedding models organized by quality tier (smallest/fastest to largest/most accurate)
- **Offline/Airgapped Support** - Model downloading scripts for environments without internet access
- **Dynamic Model Management** - Add/remove embedding models via admin UI

#### Unified Transcription Pipeline
- **Native Word-Level Timestamps** - Word timestamps now provided natively by faster-whisper cross-attention DTW for all 100+ languages (previously only ~42 languages via wav2vec2 alignment)
- **Unified Pipeline** - Single streamlined transcription pipeline replaces the previous parallel_pipeline/whisperx_service split
- **User-Configurable VAD Settings** - Exposed Voice Activity Detection threshold and minimum silence duration as user-tunable settings
- **Word Timestamp Validation** - Post-processing validation and correction of word-level timestamps to prevent drift and ensure monotonicity

#### Performance Improvements
- **Default Model Change** - Switched from large-v2 to large-v3-turbo (6x faster transcription)
  - Note: large-v3-turbo cannot translate; use large-v3 for translation needs
- **Batch Size Optimization** - Intelligent batch sizing based on available VRAM
- **Neural Model Endpoints** - RESTful API for model lifecycle management
- **GPU Memory Leak Fixes** - Gated model preloading with `PRELOAD_GPU_MODELS` env var to prevent 15 GB CPU worker leak; forced CPU for speaker clustering under 500 speakers to prevent 44 GB prefork child leak
- **Vectorized Speaker Assignment** - NumPy matmul replaces O(n×m) linear scan, 13x speedup (80s → 6s for 4.7-hour files)
- **TF32 Acceleration** - Enabled at worker startup and after diarization for Ampere+ GPUs
- **GPU Pipeline Benchmarks** - 40.3x single-file realtime, 54.6x peak at concurrency=8, perfect linear scaling 1–12 workers on RTX A6000

#### Cloud ASR Providers
- **Multi-Provider Cloud ASR** - 8 cloud speech providers: Deepgram, AssemblyAI, OpenAI Whisper API, Google, AWS Transcribe, Azure Speech, Speechmatics, Gladia (#150)
- **pyannote.ai Integration** - Cloud diarization via pyannote.ai API (`/v1/diarize`)
- **Independent Diarization Provider Architecture** - `diarization_source` selector with four modes: ASR built-in, local (PyAnnote GPU), pyannote.ai cloud, or off — independent of transcription provider choice
- **API-Lite Deployment Mode** - CPU-only image (~2 GB vs 8.9 GB) for organizations without GPUs; cloud-transcribed files still get local speaker embedding extraction for cross-file matching
- **Custom Vocabulary** - Domain-specific hotwords (medical, legal, corporate, government) used as faster-whisper hotwords and cloud provider keyword boosting
- **Admin-Pinned ASR Model** - Admins control local Whisper model selection; model loaded once at startup, shared across all workers; per-user override removed
- **Per-Transcription Model Selection** - Users can override the admin-pinned model per upload (#153)

#### Speaker Intelligence
- **Speaker Pre-Clustering** - GPU-accelerated speaker clustering groups speakers across files based on voice similarity (#144)
- **Global Speaker Management Page** - Dedicated page for cross-file speaker profile management
- **Gender Classification** - Neural network gender prediction from voice characteristics using Apache 2.0 licensed model; results stored on profiles for cross-video consistency
- **Gender-Informed Cluster Validation** - Cross-gender cluster assignment requires higher similarity threshold; minority-gender members flagged for review
- **Speaker Profile Avatars** - Avatar images for speaker profiles
- **Jump-to-Timestamp Links** - Speaker editor includes links to timestamps in transcript (#147)
- **Speaker Metadata Parsing** - Cross-reference pipeline with metadata hints display for LLM-assisted speaker identification (#141)
- **Unassign and Blacklist** - Remove speaker assignments and blacklist erroneous profiles
- **Outlier Analysis** - Detect and flag outlier embeddings in speaker clusters
- **Play/Pause Toggle** - Inline audio playback in speaker cluster views
- **OpenSearch Cosine Score Fix** - OS `cosinesimil` returns `(1+cos)/2`; all 8 kNN score read locations now convert to raw cosine (`2.0 * score - 1.0`)
- **Profile Embedding Fix** - `add_speaker_to_profile_embedding` now delegates to `update_profile_embedding` for correct centroid averaging

#### Search Improvements
- **Hybrid Search Overhaul** - Fixed OpenSearch 3.4 `ArrayIndexOutOfBoundsException` crash when using `aggs` + `hybrid` + `collapse` + RRF pipeline (was silently falling back to BM25-only)
- **Score Gate Removed** - Replaced hard suppression with soft demotion (`_apply_semantic_demotion`); semantic results no longer dropped
- **Dynamic Over-Fetch** - Cap raised from 200 to 1000 via `SEARCH_MAX_OVERFETCH` env var for large indexes
- **BM25 Improvements** - Fuzziness AUTO, cross-fields, phrase slop; rank_constant 40→30
- **Stop/Cancel Reindex** - Cancel in-flight reindex operations from Admin UI (#5994)
- **Search Reliability** - Word-boundary regex for RRF collapse fallback; synthetic highlights for semantic results

#### Collaboration & Sharing
- **User Groups & Collection Sharing** - Create user groups and share collections with groups or individual users (#148)
- **Speaker Profile Sharing** - Share speaker profiles via collection sharing infrastructure
- **Config/Prompt Sharing** - Share LLM configs, prompts, media sources, and org contexts between users
- **Per-Collection AI Prompts** - Different AI summarization prompts for different collections (#146)
- **Bidirectional Prompt-Collection Links** - Prompts show linked collections on their cards

#### Upload & Media
- **TUS 1.0.0 Resumable Uploads** - Resumable chunked uploads with MinIO multipart storage; survives network interruptions (#10)
- **Collection & Tag Selection at Upload** - Select collections and tags during file upload (#145)
- **URL Download Quality Settings** - Configure video resolution, audio-only mode, and bitrate for yt-dlp downloads (#122)
- **File Retention / Auto-Deletion** - Admin-configurable file retention with automatic deletion (#134)

#### Export & Settings
- **Configurable TXT Export** - Persistent export preferences including speaker grouping options
- **Disable AI Summary** - Option to skip AI summarization per upload (#152)
- **Disable Speaker Diarization** - Option to skip diarization per upload (#151)
- **Stepper Reprocess UI** - Step-by-step reprocessing with stage picker for selective pipeline stages (#143)
- **Organization Context** - Inject domain knowledge into all LLM prompts for context-aware summaries (#142)

#### Infrastructure & Monitoring
- **Flower Monitoring Upgrade** - Industry-standard Celery/Flower integration with persistent task history, queue visibility, and worker status
- **Multi-GPU Stats with Stepper UI** - Real-time per-GPU stats display with stepper interface
- **Resumable Upload Sessions** - TUS protocol session management in database
- **Progressive Web App (PWA) & Mobile Overhaul** - Installable PWA, 2-column mobile grid, hamburger nav, full-screen modals, scroll locking, touch-optimized UI (#155)
- **Security Hardening** - CSP headers, private MinIO buckets, AES-256-GCM encryption, non-root containers, FIPS 140-3 readiness
- **Auto-Labeling** - AI suggests tags and collections from transcript content with fuzzy deduplication (#140)
- **Codebase Modularization** - 9 new shared backend modules, 6 new UI components, speaker task splits, dead code removal
- **Embedded Documentation** - New `opentranscribe-docs` container serving the Docusaurus documentation site; accessible at `/docs/` through the app's NGINX proxy (and `http://localhost:3030/docs/` directly); fully offline-capable for air-gapped deployments

#### Authentication Additions (v0.3.3 integrated)
- **Keycloak Federated Logout** - Session termination propagates to Keycloak OIDC end-session endpoint (#125)
- **Super Admin PKI + Local Password Fallback** - PKI-authenticated super admins can retain local password as fallback (#127)

#### Upload Modal Redesign
- **6-Step Stepper Flow** - Replaced the accordion-inside-modal upload UX with a linear stepper: Media → Tags → Collections → Speakers → Options → Submit. Conditional Extract step appears automatically for large video files
- **Unified Across All Upload Sources** - File, URL, and recording uploads now share steps 2-6, so URL downloads and recordings gain full access to tags/collections/speaker settings (previously file-only)
- **Remember Previous Values** - Upload modal pre-fills tags, collections, speaker settings, whisper model, and skip-summary from the last upload. One-click "Review with defaults" shortcut lets power users jump straight to submit
- **Clickable Stepper Navigation** - Users can click any previously-visited step to go back and edit. Dot + label is a single clickable button per step (Fitts's Law / Apple HIG 44×44pt touch-target compliance)
- **Decomposed Monolith** - The 4,603-line `FileUploader.svelte` split into a 1,294-line coordinator plus 9 focused components under `frontend/src/components/upload/` (each under ~470 lines). New `upload-shared.css` provides a unified chip/dropdown pattern reused across tags and collections
- **Conditional Extraction Step** - Large video files (>100MB by default) trigger an inline Extract step with radio-button choice (Extract Audio Only vs Upload Full Video). Extraction runs on final Submit, not at selection time, so users can still change their mind while stepping through tags/collections
- **Backdrop-Click No Longer Closes** - Modal only closes via X button or Escape key, preventing data loss from stray clicks on in-progress upload state

#### Skeleton Loaders on Major Pages
- **Structural Loading States** - Replaced generic `<Spinner size="large">` on home gallery, search results, file detail page, and speaker clusters/profiles/inbox with skeleton components that mirror the final layout. Perceived load time ~20% faster per Nielsen Norman research
- **Reusable Skeleton Components** - New `FileDetailSkeleton.svelte` (full 2-column layout with header/video/transcript), `ui/CardGridSkeleton.svelte` (parametric with media/profile/search variants), and `ui/ListRowSkeleton.svelte` (avatar + title + actions rows)
- **Gallery Click Feedback** - Clicking a file card now dims + scales it instantly (opacity 0.72, scale 0.985) with `pointer-events: none` to prevent double-clicks. Prefetch kicks off on `mousedown` ~50-100ms before the click handler runs

#### Collection & Share Modal Polish
- **Help Text and Empty States** - Create/Edit Collection modals gained intro banners explaining what collections are, field hints with `maxlength` indicators, and proper `aria-labelledby` wiring
- **Universal Content Analyzer Default** - New collections auto-select the system-default prompt (via `is_system_default` lookup), matching the behavior users typically want without requiring manual selection
- **Share Modal Intro and Permission Guide** - Share Collection modal now includes an introductory explanation, a collection name banner with folder icon, and a visible permission-level reference card showing Viewer/Editor labels inline with descriptions (previously only in tooltips). Empty state added for collections with no existing shares
- **Manage Collections Visual Fix** - Fixed nested-card glitch where the inner `.collections-panel` had its own surface background inside the outer modal container, producing a visible "card in a card" look

#### Unified Color System
- **2-Color Toolbar** - Gallery toolbar replaced a 7-color rainbow (blue, purple, green, amber, red, gray, purple) with a consistent 2-color system per Apple HIG: primary blue for the main action (Upload, Process), surface/gray for all secondary actions (Collections, Select, Organize), red for destructive only (Delete)
- **Purple Removed from UI** - All purple button and badge colors (`#8b5cf6`, `#7c3aed`, `#a855f7`) replaced across 9 components: gallery toolbar, speaker cluster Split button, shared-permission badge, AI suggestion indicators, AI tag/collection chips, LLM analysis badge, and search source-speaker badge. Speaker diarization palette and FedRAMP CUI classification banner retain purple as intentional domain-specific colors
- **AI Accent Color Variable** - New `--ai-accent-color: var(--primary-color)` in `theme.css` replaces scattered purple `#a855f7` fallbacks. AI-suggested tags, collections, and LLM analysis indicators now inherit the primary blue through the CSS cascade
- **Dark Mode Hover Direction Fixed** - `--primary-hover` changed from `#93c5fd` (lighter) to `#3b82f6` (darker). Hover should always darken per Apple HIG — the old lighter hover made buttons appear to deactivate on interaction. Same fix applied to `--link-hover`

### Security

#### Frontend Session Hardening
- **Flash of Authenticated Content (FOAC) fix** - `+layout.svelte` now gates all protected content behind `authReady && isAuthenticated && !isPublicPath`, showing a loading screen in route-mismatch states while async redirects are in flight. Previously, unauthenticated users hitting `/` briefly saw the gallery slot render before the redirect fired, leaking ~1-2 frames of protected UI and triggering `/files` API calls
- **Centralized User State Cleanup** - New `frontend/src/lib/session/clearUserState.ts` is the single source of truth for session teardown. Clears 17+ subsystems on every login/logout transition: toast, websocket, uploads, gallery filters, search results, sharing, LLM status, settings modal, transcript, groups, downloads, notifications, recording (with media track cleanup), thumbnail cache, media URL cache, speaker colors, plus user-scoped localStorage keys. Preferences (theme, locale, view mode, recording settings) are explicitly preserved. Replaces ad-hoc cleanup previously scattered across `auth.ts`
- **Session-Scoped Request Cancellation** - Session-scoped `AbortController` in `lib/axios.ts` attached to every request via interceptor (except `/auth/login`, `/auth/logout`, `/auth/token/refresh` which must always complete). `logout()` now calls `abortAllRequests()` before `clearUserState()`, closing the race window where a late API response could repopulate a cleared store with stale data from the previous session. New `isRequestCancelled()` helper exported for catch blocks to suppress error toasts on cancelled requests
- **bfcache Invalidation on Back Button** - `+layout.svelte` now listens for `pageshow` events with `event.persisted === true` and forces `window.location.reload()` to discard the restored DOM/JS snapshot. Prevents users from hitting the back button after logout and seeing the previously-protected page restored from memory on shared devices
- **Toast Cross-Session Leak Fixed** - `toastStore.clear()` is called from every login success path (local, Keycloak callback, PKI, MFA) and from `logout()` via `clearUserState()`. Previously, notifications from User A's session could persist into User B's login screen or the next user's session
- **Keycloak Redirect URL Validation** - `loginWithKeycloak()` now parses and validates the `authorization_url` returned by `/auth/keycloak/login` (requires `http:` or `https:` protocol) before calling `window.location.href`. Prevents open-redirect or `javascript:`/`data:` URL injection if upstream config drifts

#### XSS Hardening
- **DOMPurify-Backed HTML Sanitization** - New `lib/utils/sanitizeHtml.ts` provides `sanitizeHighlightHtml()` (whitelist allows `mark`, `span`, `br`, `ul`, `li`, `em`, `strong`, `div`, `p` with `class` and `data-match-index` attributes) and `sanitizeToPlainText()`. Added `dompurify` and `@types/dompurify` as dependencies
- **Defense-in-Depth Across 8 Render Sites** - Wrapped every `{@html}` directive that renders API-sourced or LLM-generated content with `sanitizeHighlightHtml()`: TopicsList, TranscriptDisplay, TranscriptModal, SearchTranscriptModal, SearchOccurrence, SearchResultCard, SummaryDisplay
- **Bypassable Regex Sanitizer Replaced** - `SearchOccurrence.svelte` and `SearchResultCard.svelte` previously used `html.replace(/<(?!\/?mark[\s>])[^>]*>/g, '')` which was bypassable via `</mark><script>alert(1)</script><mark>` payloads (the regex only matched opening tags). Now uses DOMPurify with a strict tag whitelist

#### Build & Configuration Hardening
- **Production Source Maps Disabled** - `vite.config.ts` now uses `sourcemap: mode !== 'production'`, ensuring `.js.map` files are only generated for dev/preview builds. Previously, production builds shipped source maps exposing variable names, API endpoint URIs, error messages, and full business logic to any visitor via DevTools or automated crawlers
- **Defense-in-Depth Home Page Guard** - `routes/+page.svelte` `onMount` now early-returns if `!get(isAuthenticated)`, preventing `fetchFiles()` and WebSocket subscriptions from running if the component is somehow mounted unauthenticated (belt-and-suspenders beyond the layout-level route guard)

### Changed

- **Default Whisper Model** - Changed from `large-v2` to `large-v3-turbo` for significantly faster transcription with maintained accuracy
  - New default: `WHISPER_MODEL=large-v3-turbo` (6x faster, excellent for English and most languages)
  - For translation to English: Use `WHISPER_MODEL=large-v3` (large-v3-turbo cannot translate)
  - For maximum accuracy: Use `WHISPER_MODEL=large-v3` (slightly better accuracy than turbo)
- **PyAnnote Embedding Dimension** - v4 uses 256-dim embeddings instead of 192-dim for better voice matching
- **Speaker Embedding Storage** - Database schema updated to support v3/v4 dual-mode during migration
- **Authentication Configuration** - Moved from environment variables to database for better security and manageability
- **Model Caching** - Improved caching strategy with warm-start support and automatic prefetching
- **Word-Level Timestamps** - Now native for all 100+ languages via cross-attention DTW (previously only ~42 languages supported via wav2vec2 alignment model)
- **Transcription Pipeline** - Consolidated into a single unified pipeline; removed separate parallel pipeline and WhisperX service layer

### Removed

- **wav2vec2 Alignment Model** - No longer needed; word-level timestamps are now native via faster-whisper cross-attention DTW
- **`whisperx_service.py`** - Removed separate WhisperX service abstraction (functionality merged into unified pipeline)
- **`parallel_pipeline.py`** - Removed parallel pipeline module (replaced by unified pipeline)
- **`pyannote_compat.py`** - Removed PyAnnote compatibility shim
- **`fast_speaker_assignment.py`** - Removed custom speaker assignment utility (using WhisperX built-in assignment)
- **`batched_alignment.py`** - Removed batched alignment utility (alignment no longer needed)
- **`ENABLE_ALIGNMENT` env var** - Deprecated and ignored (alignment is always-on natively)
- **`TRANSCRIPTION_ENGINE` env var** - Deprecated and ignored (single unified engine)

### Breaking Changes

- **Authentication Configuration**: Auth settings now configured via Super Admin UI (Settings → Authentication) instead of environment variables. Database configuration takes precedence if set.
- **PyAnnote Migration**: Existing installations may need to migrate speaker embeddings for optimal overlap detection (optional but recommended)
- **wav2vec2 Alignment Model Removed**: The separate wav2vec2 alignment model is no longer used. Word-level timestamps are now provided natively by faster-whisper cross-attention DTW. The `ENABLE_ALIGNMENT` and `TRANSCRIPTION_ENGINE` environment variables are deprecated and silently ignored.

### Fixed

- Speaker overlap detection accuracy improved
- Neural search relevance and ranking improved (hybrid search was silently falling back to BM25-only due to OpenSearch 3.4 crash)
- Authentication rate limiting prevents brute force attacks
- PKI certificate validation with OCSP/CRL revocation checking
- OpenSearch cosine similarity scores now correctly converted from OS range `(1+cos)/2` to raw cosine
- Speaker profile centroid embeddings now correctly averaged across all constituent embeddings
- GPU memory leaks fixed (CPU worker CUDA context initialization, prefork child VRAM leak)
- HuggingFace gated model authentication for PyAnnote diarization
- Login flicker and empty-state flash on navigation eliminated
- YouTube bot-bypass anti-blocking with 2026 yt-dlp best practices (Deno JS runtime, client rotation)
- Admin bypass and shared editor access across all API endpoints
- Alembic migration chain linearized after branch merges
- LDAP user bcrypt crash when verifying non-local passwords
- **WebSocket notification queue leak** - `clearAll()` now called on logout; previously persisted in localStorage across sessions, exposing User A's notification history to User B on shared devices
- **Upload queue persistence leak** - `localStorage['upload_queue']` is now cleared on logout via new `uploadsStore.reset()`; previously leaked file UUIDs, metadata, and processing status across sessions
- **Dropdown clipping in upload modal** - Removed nested `overflow-y: auto` on the stepper body that was clipping tag and collection dropdowns. Primary modal container now handles all scrolling with `z-index: 200` on the dropdown list
- **Double-card visual in Manage Collections** - `.collections-panel` previously had its own `surface-color` background + border inside the outer modal container, producing a visible "card in a card" look. Root set to `background: transparent` when rendered inside the modal
- **Debug console.logs removed** - `AuthenticationSettings.svelte` no longer logs full auth config on every load; `files/[id]/+page.svelte` no longer logs every 5 minutes on video URL refresh
- **Dead code removed** - Deleted unused `routes/Tasks.svelte.old` (868 lines) and the unused `AudioExtractionModal.svelte` (replaced by inline stepper step)
- **Avatar lazy-loading** - Profile and cluster avatars on the Speakers page now use `loading="lazy"` and `decoding="async"`, preventing synchronous load-block on page init
- **Dark mode hover direction** - `--primary-hover` was lighter than `--primary-color` in dark mode (`#93c5fd` vs `#60a5fa`), making buttons appear to deactivate on hover. Fixed to `#3b82f6` (darker) for consistent interaction feedback across both themes

### Upgrade Notes

#### Standard Upgrade (Non-Breaking)

```bash
# Pull latest images
docker compose pull

# Restart services (automatically runs migrations)
docker compose up -d
```

After upgrading, users should **hard-reload the frontend** (Ctrl+Shift+R / Cmd+Shift+R) to pick up the new service worker and clear any stale cached assets. The service worker will automatically cache the new build on next visit.

The system will automatically detect the authentication configuration mode and function correctly. To use new authentication features:

1. Log in as super admin
2. Navigate to Settings → Authentication
3. Enable desired authentication methods
4. Configure each method in its dedicated section

#### PyAnnote v4 Migration (Optional)

To take advantage of new speaker overlap detection and improved performance:

1. Navigate to Settings → Embeddings
2. Click "Migrate to PyAnnote v4"
3. Monitor progress with the real-time progress bar
4. No restart required

#### Model Selection for Your Language

- **English audio**: Keep default `large-v3-turbo` for fastest transcription
- **Non-English (no translation needed)**: Keep default `large-v3-turbo` for 6x faster speed
- **Translation to English**: Switch to `large-v3` (turbo cannot translate)
  - In Settings → Transcription → Model Selection, choose `large-v3`
- **Maximum accuracy needed**: Switch to `large-v3` for best overall accuracy
  - In Settings → Transcription → Model Selection, choose `large-v3`

#### wav2vec2 Model Cache Cleanup (Optional)

The wav2vec2 alignment model is no longer used. You can reclaim ~360MB of disk space by removing it from your model cache:

```bash
# Remove wav2vec2 alignment model cache (~360MB)
rm -rf ${MODEL_CACHE_DIR:-./models}/torch/hub/checkpoints/wav2vec2_*
```

No reprocessing of existing transcriptions is needed -- existing word-level timestamps are preserved.

#### Environment Variable Cleanup (Optional)

The following environment variables are deprecated and silently ignored. You may remove them from your `.env` file:

```bash
# These can be safely removed from .env:
# ENABLE_ALIGNMENT=true        (alignment is now always-on natively)
# TRANSCRIPTION_ENGINE=whisperx (single unified engine, setting ignored)
```

### Contributors

Special thanks to the community members whose code contributions and issue reports shaped this release:

**Code Contributors:**
- [@vfilon](https://github.com/vfilon) (Vitali Filon) — Implemented the entire LDAP/Active Directory authentication feature (PR #117): initial auth engine, username attribute support, auth_type handling, password change restrictions for non-local users, conditional settings UI, documentation, and migration detection logic (9 commits)
- [@imorrish](https://github.com/imorrish) (Ian Morrish) — Submitted PR #117, contributed the Postgres password reset guide to the troubleshooting docs (PR #1)

**Issue Reports Implemented:**
- [@imorrish](https://github.com/imorrish) — #129 scrollable speaker dropdown, #138 filename in AI summary template, #145 collection/tag selection at upload, #146 per-collection default AI prompt
- [@it-service-gemag](https://github.com/it-service-gemag) — #151 disable diarization per upload, #152 disable AI summary per upload, #153 per-transcription Whisper model selection
- [@Politiezone-MIDOW](https://github.com/Politiezone-MIDOW) — #134 file retention and auto-deletion system
- [@coltrall](https://github.com/coltrall) — #137 Docker daemon detection in installation script
- [@SQLServerIO](https://github.com/SQLServerIO) (Wes Brown) — #109 pagination for large transcripts (file detail page hang with thousands of segments)

---

## [0.3.3] - 2026-01-14

### Overview
Community contributions release featuring Russian language support, protected media authentication for corporate video portals, and various bug fixes and improvements.

Special thanks to [@vfilon](https://github.com/vfilon) for contributing all four PRs in this release!

### Added

#### Internationalization
- **Russian Language Support** - Added Russian (Русский) as the 8th supported UI language (#114)
- **Protected Media Translations** - Added translations for protected media feature to all 7 non-English languages

#### Protected Media Authentication (#115)
- **Plugin Architecture** - New extensible plugin system for authenticated media downloads from corporate/internal video portals
- **MediaCMS Provider** - Built-in support for MediaCMS installations requiring authentication
- **Frontend UI** - Username/password fields appear automatically when entering URLs from configured protected media hosts
- **Security** - Credentials are transmitted securely and never stored in the database

#### URL Utilities (#116)
- **Centralized URL Construction** - New `getFlowerUrl()`, `getAppBaseUrl()`, and `getVideoUrl()` utilities for consistent URL handling across dev and production environments

### Fixed

- **VRAM Monitoring** - Added validation for VRAM monitoring keys to prevent KeyError on non-CUDA devices (#113)
- **Loading Screen** - Fixed "app.loadingApplication" raw key displaying during initial page load by using hardcoded text before i18n initializes

### Changed

- **Flower Dashboard** - Refactored URL construction to use centralized utility function
- **Video Playback** - Updated video URL construction to work correctly behind nginx reverse proxy

### Upgrade Notes

Standard Docker Compose update:
```bash
docker compose pull
docker compose up -d
```

To use protected media authentication, configure allowed hosts in `.env`:
```bash
MEDIACMS_ALLOWED_HOSTS=media.example.com,mediacms.internal
```

---

## [0.3.2] - 2025-12-17

### Overview
Patch release fixing critical bugs in the one-liner installation script that prevented successful setup on fresh installations.

**Note:** This is a scripts-only release. No Docker container rebuild required.

### Fixed

#### Setup Script Fixes
- **Scripts Directory Creation** - Fixed curl error 23 ("Failure writing output to destination") when downloading SSL and permission scripts by creating the `scripts/` directory before download attempts
- **PyTorch 2.6+ Compatibility** - Applied `torch.load` patch to `download-models.py` for PyTorch 2.6+ compatibility, mirroring the fix already present in the backend (from Wes Brown's commit 8929cd6)
  - PyTorch 2.6 changed `weights_only` default to `True`, causing omegaconf deserialization errors during model downloads
  - The patch sets `weights_only=False` for trusted HuggingFace models

### Upgrade Notes

For existing installations, no action required - Docker containers already have the PyTorch fix.

For new installations, the one-liner setup script will now work correctly:
```bash
curl -fsSL https://raw.githubusercontent.com/davidamacey/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

---

## [0.3.1] - 2025-12-16

### Overview
Patch release with enhanced setup scripts, HTTPS/SSL support improvements, and comprehensive documentation updates for v0.2.0 and v0.3.0 features.

### Added

#### Setup Script Enhancements
- **HTTPS/SSL Setup Command** - New `./opentranscribe.sh setup-ssl` interactive command for easy SSL configuration
- **Version Command** - New `./opentranscribe.sh version` to check current version and available updates
- **Update Commands** - New `update` (containers only) and `update-full` (containers + config files) commands
- **NGINX Auto-Detection** - Automatic NGINX overlay loading when `NGINX_SERVER_NAME` is configured
- **NGINX Health Check** - Added NGINX health monitoring to `./opentr.sh health`

#### Documentation
- **NGINX Setup Guide** - Comprehensive `docs-site/docs/configuration/nginx-setup.md` with homelab and Let's Encrypt instructions
- **Universal Media URL Docs** - Updated documentation to reflect 1800+ platform support via yt-dlp
- **Garbage Cleanup Docs** - Added documentation for auto-cleanup of erroneous transcription segments
- **System Statistics FAQ** - Added FAQ entry explaining how to view system resource usage
- **Large Transcript Pagination FAQ** - Added FAQ entry about automatic pagination for long transcripts

### Changed

- **Setup Script** - Downloads NGINX configuration files during initial setup
- **Management Script** - Displays HTTPS URLs when NGINX/SSL is configured
- **Documentation** - Updated all README and Docusaurus docs to cover v0.2.0 and v0.3.0 features

### Upgrade Notes

For existing installations, run the full update to get new scripts:
```bash
./opentranscribe.sh update-full
```

Or manually update scripts:
```bash
curl -fsSL https://raw.githubusercontent.com/davidamacey/OpenTranscribe/master/opentranscribe.sh -o opentranscribe.sh
chmod +x opentranscribe.sh
```

---

## [0.3.0] - 2025-12-15

### Overview
Major feature release integrating valuable contributions from the [@vfilon](https://github.com/vfilon) fork, along with critical UUID/ID standardization fixes and production infrastructure improvements.

### Added

#### Universal Media URL Support
- **1800+ Platform Support** - Expand beyond YouTube to support virtually any video platform via yt-dlp
- **Dynamic Source Detection** - Automatically detect source platform from yt-dlp metadata
- **User-Friendly Error Handling** - Clear messages for authentication-required platforms
- **Platform Guidance** - Helpful messages for common platforms (Vimeo, Instagram, TikTok, etc.)
- **Recommended Platforms** - YouTube, Dailymotion, Twitter/X highlighted as best supported

#### NGINX Reverse Proxy with SSL/TLS (Closes [#72](https://github.com/davidamacey/OpenTranscribe/issues/72))
- **Production-Ready SSL** - Full NGINX reverse proxy configuration for HTTPS deployments
- **docker-compose.nginx.yml** - Optional overlay for production environments
- **SSL Certificate Generation** - Script for self-signed certificates (`scripts/generate-ssl-cert.sh`)
- **WebSocket Proxy** - Full WebSocket support through NGINX
- **Large File Uploads** - 2GB upload support for large media files
- **Service Proxying** - Flower dashboard and MinIO console accessible through NGINX
- **Browser Microphone Recording** - Enabled on remote/network access via HTTPS

#### Infrastructure Improvements
- **GPU Overlay Separation** - `docker-compose.gpu.yml` for optional GPU support on cross-platform systems
- **Task Status Reconciliation** - Better handling of stuck tasks with multiple timestamp fallbacks
- **Auto-Refresh Analytics** - Analytics refresh when segment speaker changes
- **Ollama Context Window** - Configurable `num_ctx` parameter for Ollama LLM provider
- **Model-Aware Temperature** - Temperature handling based on model capabilities
- **Explicit Docker Image Names** - Cache efficiency with named images

#### Documentation
- **NGINX Setup Guide** - Comprehensive `docs/NGINX_SETUP.md` documentation
- **Fork Comparison** - `docs/FORK_COMPARISON_vfilon.md` with detailed analysis
- **Implementation Plan** - `docs/FORK_IMPLEMENTATION_PLAN.md` checklist
- **Test Videos** - `docs/testing/media_url_test_videos.md` with platform test URLs

### Changed

#### Backend
- **Service Rename** - `youtube_service.py` → `media_download_service.py` for platform-agnostic naming
- **URL Validation** - Generic HTTP/HTTPS URL pattern instead of YouTube-specific
- **Minio Version** - Updated minimum version to 7.2.18

#### Frontend
- **Media URL UI** - Renamed `youtubeUrl` → `mediaUrl` throughout FileUploader
- **Notification Text** - Changed "YouTube Processing" → "Video Processing" (all 7 languages)
- **Platform Info** - Added collapsible "Supported Platforms" section with limitations warning
- **WebSocket Token Encoding** - Added `encodeURIComponent()` for auth tokens

### Fixed

#### UUID/ID Standardization (60+ files)
- **Speaker Recommendations** - Fixed recommendations not showing for new videos
- **Profile Embedding Service** - Fixed returning UUID as `profile_id` when integer expected
- **Consistent ID Handling** - Backend uses integer IDs for DB, UUIDs for API responses
- **Frontend UUIDs** - All entity references now use UUID strings consistently
- **Comment System** - Fixed UUID handling in comments
- **Password Reset** - Fixed password reset flow
- **Transcript Segments** - Fixed segment update UUID handling

### Contributors

Special thanks to:
- **[@vfilon](https://github.com/vfilon)** - Original fork contributions (Universal Media URL concept, NGINX configuration, task reconciliation)

### Upgrade Notes

Users running self-hosted deployments should pull the latest images:
```bash
docker pull davidamacey/opentranscribe-frontend:v0.3.0
docker pull davidamacey/opentranscribe-backend:v0.3.0
```

For NGINX/SSL setup, see `docs/NGINX_SETUP.md`.

---

## [0.2.1] - 2025-12-13

### Overview
Security patch release addressing critical container vulnerabilities identified in security scans.

### Security

#### Container Base Image Updates
- **Frontend**: Upgraded `nginx:1.29.3-alpine3.22` → `nginx:1.29.4-alpine3.23`
- **Backend**: Upgraded `python:3.12-slim-bookworm` → `python:3.13-slim-trixie` (Debian 12 → Debian 13)

#### Resolved Critical CVEs (4 → 0)
- **CVE-2025-47917** (libmbedcrypto) - CRITICAL - Fixed in 3.6.4-2
- **CVE-2023-6879** (libaom3) - CRITICAL - Fixed in 3.12.1-1
- **CVE-2025-7458** (libsqlite3) - CRITICAL - Fixed in 3.46.1-7
- **CVE-2023-45853** (zlib) - CRITICAL - Fixed in 1.3.1

#### Frontend Security Fixes
- Fixed 3 HIGH severity libpng vulnerabilities
- Fixed 2 MEDIUM severity libpng vulnerabilities
- Fixed 1 MEDIUM severity busybox vulnerability
- Remaining: 3 tiff CVEs (no Alpine fix available)

#### Additional Improvements
- Added `HEALTHCHECK` instructions to both frontend and backend Dockerfiles
- Updated Python from 3.12 to 3.13
- Updated pip to latest version (25.3)

### Changed
- Backend now runs on Debian 13 "trixie" (released August 2025)
- Python site-packages path updated from 3.12 to 3.13

### Upgrade Notes
Users running self-hosted deployments should pull the latest images:
```bash
docker pull davidamacey/opentranscribe-frontend:v0.2.1
docker pull davidamacey/opentranscribe-backend:v0.2.1
```

---

## [0.2.0] - 2025-12-12

### Overview
Community-driven multilingual release! This version features significant contributions from the open source community, including 7 pull requests from [@SQLServerIO](https://github.com/SQLServerIO) (Wes Brown) and a critical multilingual feature request from [@LaboratorioInternacionalWeb](https://github.com/LaboratorioInternacionalWeb).

### Added

#### Multilingual Transcription Support
- **100+ Language Support** - Expanded from 50+ to 100+ languages via WhisperX
- **Configurable Source Language** - Auto-detect or manually specify source language for improved accuracy
- **Translation Toggle** - Choose to keep original language or translate to English (default: keep original)
- **Word-Level Alignment Indicators** - UI shows which languages (~42) support word-level timestamps
- **LLM Output Language** - Generate AI summaries in 12 languages (EN, ES, FR, DE, PT, ZH, JA, KO, IT, RU, AR, HI)

#### UI Internationalization (i18n)
- **7 UI Languages** - English, Spanish, French, German, Portuguese, Chinese, Japanese
- **Language Settings** - User-configurable UI language preference
- **Locale Store** - Persistent language preference with localStorage
- **Translation System** - Comprehensive i18n system across all frontend components

#### Speaker Management Enhancements
- **Speaker Merge UI** - Visual interface to combine duplicate speakers with segment preview
- **Segment Reassignment** - Automatic segment speaker reassignment during merge
- **Per-File Speaker Settings** - Configure min/max speakers at upload or reprocess time
- **User-Level Speaker Preferences** - Save default speaker detection settings (always prompt, use defaults, use custom)

#### LLM Integration Improvements
- **Anthropic Model Discovery** - Native /v1/models API for dynamic model listing
- **Model Auto-Discovery** - Extended to support vLLM, Ollama, and Anthropic providers
- **Edit Mode API Key Support** - Stored API keys work in edit mode (no need to re-enter)
- **Updated Default Models** - Anthropic: claude-opus-4-5-20251101, Ollama: llama3.2:latest
- **Improved Configuration UX** - Toast notifications replace inline errors, better API key toggle positioning

#### User Settings
- **Transcription Settings** - User-level transcription preferences stored in database
- **Garbage Cleanup Settings** - User-configurable automatic cleanup of erroneous segments
- **Automatic Database Migrations** - Migrations run automatically on startup

#### Admin & System
- **System Statistics** - CPU, memory, disk, and GPU usage visible to all authenticated users
- **Admin Password Reset** - Secure password reset with validation
- **Compact Action Buttons** - Icon-only action buttons with tooltips in admin UI

### Changed

- **Provider Consolidation** - `claude` provider deprecated in favor of `anthropic`
- **LLM Provider Enum** - Reordered with legacy CLAUDE at end
- **Error Display** - Converted inline errors to toast notifications in LLM config modal

### Fixed

- **Large Transcript Pagination** - Fixed page hanging with thousands of segments ([PR #110](https://github.com/davidamacey/OpenTranscribe/pull/110))
- **Garbage Segment Cleanup** - Automatic detection and removal of erroneous transcription segments ([PR #107](https://github.com/davidamacey/OpenTranscribe/pull/107))
- **UUID Admin Endpoints** - Fixed admin endpoints to use UUID instead of integer ID ([PR #106](https://github.com/davidamacey/OpenTranscribe/pull/106))
- **PyTorch 2.6+ Compatibility** - Updated for newer PyTorch versions ([PR #102](https://github.com/davidamacey/OpenTranscribe/pull/102))
- **vLLM Endpoint Configuration** - Fixed summaries not working with vLLM in OpenAI mode ([Issue #100](https://github.com/davidamacey/OpenTranscribe/issues/100))
- **API Key Whitespace** - Added .trim() to all API key validations
- **Race Conditions** - Fixed race conditions when editing existing LLM configurations
- **Speaker Dropdown Visibility** - Fixed flickering and visibility issues

### Code Quality

- **Reduced Cyclomatic Complexity** - Refactored 47 functions across 27 files
- **ESLint Integration** - Improved frontend linting and type safety
- **Removed Unused Code** - Cleaned up unused error variables and CSS classes

### Contributors

Special thanks to our community contributors:
- [@SQLServerIO](https://github.com/SQLServerIO) (Wes Brown) - 7 pull requests
- [@LaboratorioInternacionalWeb](https://github.com/LaboratorioInternacionalWeb) - Multilingual feature request

## [0.1.0] - 2025-11-05

### Overview
First official release of OpenTranscribe! This release marks the transition from internal development to public availability. What started as a weekend experiment in May 2025 has evolved into a full-featured, production-ready AI transcription platform over 6 months of dedicated development.

### Added

#### Core Transcription Features
- **WhisperX Integration** - High-accuracy speech recognition with faster-whisper backend
- **Word-Level Timestamps** - Precise timing for every word using cross-attention DTW
- **Multi-Language Support** - Transcribe in 50+ languages with automatic English translation
- **GPU Acceleration** - 70x realtime speed with large-v2 model on NVIDIA GPUs
- **CPU Fallback** - Complete CPU-only mode for systems without GPUs
- **Apple Silicon Support** - MPS acceleration for M1/M2/M3 Macs
- **Batch Processing** - Process multiple files concurrently with intelligent queue management

#### Speaker Diarization & Management
- **Automatic Speaker Detection** - PyAnnote.audio integration for speaker identification
- **Cross-Video Speaker Recognition** - AI-powered voice fingerprinting to match speakers across different media files
- **Speaker Profile System** - Global speaker profiles that persist across all transcriptions
- **Voice Similarity Analysis** - Advanced embedding-based speaker matching with confidence scores
- **LLM-Enhanced Speaker Identification** - Content-based speaker name suggestions using conversational context
- **Manual Verification Workflow** - Accept/reject AI suggestions to improve accuracy over time
- **Speaker Analytics** - Talk time distribution, cross-media appearances, and interaction patterns
- **Configurable Speaker Limits** - Support for 1-20 speakers by default, scalable to 50+ for large conferences
- **Auto-Profile Creation** - Automatic speaker profile creation when speakers are labeled
- **Retroactive Speaker Matching** - Cross-video matching with automatic label propagation

#### Media Support & Processing
- **Universal Format Support** - Audio (MP3, WAV, FLAC, M4A, OGG, AAC) and Video (MP4, MOV, AVI, MKV, WEBM)
- **YouTube Integration** - Direct URL processing with automatic video download
- **YouTube Playlist Support** - Extract and queue all videos from playlists for batch transcription
- **Large File Support** - Upload files up to 4GB (supports GoPro and high-quality video content)
- **Interactive Media Player** - Plyr-based player with click-to-seek transcript navigation
- **Audio Waveform Visualization** - Interactive waveform with precise timing and click-to-seek
- **Browser Microphone Recording** - Built-in microphone recording with real-time audio level monitoring (works over localhost or HTTPS)
- **Background Recording** - Record audio in the background while using other application features
- **Recording Controls** - Pause/resume recording with duration tracking and quality settings
- **Custom File Titles** - Edit display names for media files with real-time search index updates
- **Metadata Extraction** - Comprehensive file information using ExifTool
- **Subtitle Export** - Generate SRT/VTT files for accessibility
- **File Reprocessing** - Re-run AI analysis while preserving user comments and annotations
- **Auto-Recovery System** - Intelligent detection and recovery of stuck or failed file processing

#### Upload & File Management
- **Advanced Upload Manager** - Floating, draggable upload interface with real-time progress tracking
- **Concurrent Upload Processing** - Multiple file uploads with intelligent queue management
- **Drag-and-Drop Support** - Intuitive file upload interface with direct media file upload
- **Video File Size Detection** - Automatic detection of large video files with client-side audio extraction option to reduce upload size and processing time
- **Client-Side Audio Extraction** - Extract audio from video files in the browser before upload for faster processing and reduced bandwidth
- **Duplicate Detection** - Hash-based verification to prevent duplicate uploads
- **Automatic Recovery** - Retry logic for failed uploads with exponential backoff
- **Background Upload Processing** - Seamless integration with background task queue
- **YouTube URL Upload** - Direct video processing from YouTube URLs without manual download
- **YouTube Playlist Batch Upload** - Process entire YouTube playlists via URL with automatic queuing

#### AI-Powered Features
- **LLM Integration** - Support for 6+ providers (OpenAI, Anthropic Claude, vLLM, Ollama, OpenRouter, Custom)
- **AI-Powered Summaries** - Generate comprehensive summaries with customizable formats and structures
- **BLUF Format Summaries** - Bottom Line Up Front structured summaries with action items, key decisions, and follow-ups
- **Custom AI Prompts** - Create and manage unlimited AI prompts with ANY JSON structure
- **Flexible Schema Storage** - JSONB storage supporting multiple prompt types simultaneously
- **Intelligent Section Processing** - Automatic context-aware processing (single or multi-section) based on transcript length
- **Section-by-Section Analysis** - Handles transcripts of any length with intelligent chunking at speaker/topic boundaries
- **LLM Configuration Management** - User-specific LLM settings with encrypted API key storage
- **Provider Testing** - Test LLM connections and validate configurations before use
- **AI-Powered Topic Generation** - Automatic topic extraction from transcript content for intelligent tag suggestions
- **AI-Generated Collections** - Intelligent collection suggestions based on content analysis and topic clustering
- **Smart Tag Recommendations** - AI-powered tag suggestions based on transcript content, speakers, and themes
- **Real-Time Topic Extraction** - AI-powered topic extraction with granular progress notifications
- **Speaker Name Suggestions** - LLM-powered speaker identification based on conversation context
- **Local & Cloud Processing** - Support for both privacy-first local models and cloud AI providers

#### Search & Discovery
- **Hybrid Search** - Combine keyword and semantic search capabilities using OpenSearch 3.3.1
- **Full-Text Indexing** - Lightning-fast content search with Apache Lucene 10
- **9.5x Faster Vector Search** - Significantly improved semantic search performance
- **25% Faster Queries** - Enhanced full-text search with lower latency
- **75% Lower p90 Latency** - Improved aggregation performance
- **Advanced Filtering** - Filter by speaker, date, tags, duration, and more with searchable dropdowns
- **Smart Tagging** - Organize content with custom tags and categories
- **Collections System** - Group related media files into organized collections for better project management
- **Speaker Usage Counts** - Track which speakers appear most frequently across your media library
- **Inline Collection Editing** - Tag-style interface for managing file collections
- **Searchable Dropdowns** - Enhanced filter UI for better usability

#### Analytics & Insights
- **Advanced Content Analysis** - Comprehensive speaker analytics including talk time, interruptions, and turn-taking patterns
- **Speaker Performance Metrics** - Speaking pace (WPM), question frequency, and conversation flow analysis
- **Meeting Efficiency Analytics** - Silence ratio analysis and participation balance tracking
- **Real-Time Analytics Computation** - Server-side analytics with automatic refresh capabilities
- **Cross-Video Speaker Analytics** - Track speaker patterns and participation across multiple recordings

#### User Interface & Experience
- **Progressive Web App** - Installable app experience with offline capabilities
- **Responsive Design** - Optimized for desktop, tablet, and mobile devices
- **Interactive Waveform Player** - Click-to-seek audio visualization with precise timing
- **Floating Upload Manager** - Draggable upload interface with real-time progress
- **Smart Modal System** - Consistent modal design with improved accessibility
- **Timestamp-Based Comments** - Add user comments anchored to specific timestamps in videos and transcripts
- **Comment Navigation** - Click comments to jump to the corresponding moment in the media playback
- **Annotation System** - Rich annotation capabilities with timestamp markers throughout the transcript
- **Enhanced Data Formatting** - Server-side formatting service for consistent display of dates, durations, and file sizes
- **Error Categorization** - Intelligent error classification with user-friendly suggestions and retry guidance
- **Smart Status Management** - Comprehensive file and task status tracking with formatted display text
- **Auto-Refresh Systems** - Background data updates without manual page refreshing
- **Theme Support** - Seamless dark/light mode switching
- **Keyboard Shortcuts** - Efficient navigation and control via hotkeys
- **Full-Screen Transcript View** - Dedicated modal for reading and searching long transcripts
- **Smart Notification System** - Persistent notifications with unread count badges and progress updates
- **WebSocket Integration** - Real-time updates for transcription, summarization, and upload progress

#### Infrastructure & Performance
- **Docker Compose Architecture** - Base + override pattern for different environments
  - `docker-compose.yml` - Base configuration (all environments)
  - `docker-compose.override.yml` - Development overrides (auto-loaded)
  - `docker-compose.prod.yml` - Production overrides
  - `docker-compose.offline.yml` - Offline/airgapped overrides
  - `docker-compose.gpu-scale.yml` - Multi-GPU scaling configuration
- **Multi-GPU Worker Scaling** - Optional parallel processing on dedicated GPUs (4+ workers per GPU)
- **Specialized Worker Queues** - GPU (transcription), Download (YouTube), CPU (waveform), NLP (AI features), Utility (maintenance)
- **Parallel Waveform Processing** - CPU-based waveform generation runs simultaneously with GPU transcription
- **Non-Blocking Architecture** - LLM tasks don't delay next transcription (45-75s faster per 3-hour file)
- **Configurable Concurrency** - GPU(1-4), CPU(8), Download(3), NLP(4), Utility(2) workers for optimal resource utilization
- **Model Caching System** - Simple volume-based caching (~2.6GB total) with natural cache locations
- **PostgreSQL Database** - Reliable relational database with JSONB support for flexible schemas
- **MinIO Object Storage** - S3-compatible storage for media files
- **OpenSearch 3.3.1** - Full-text and vector search with Apache Lucene 10
- **Redis Message Broker** - High-performance task queue and caching
- **Celery Distributed Tasks** - Background AI processing with multiple specialized queues
- **Flower Monitoring** - Real-time task monitoring and management dashboard
- **NGINX Production Server** - Optimized reverse proxy for production deployments
- **Complete Offline Support** - Full airgapped/offline deployment capability

#### Security & Privacy
- **Non-Root Container User** - Backend containers run as non-root user (appuser, UID 1000)
- **Automatic Permission Management** - Startup scripts automatically fix model cache permissions
- **Principle of Least Privilege** - Reduced security risk from container escape vulnerabilities
- **Security Scanning Integration** - Trivy and Grype integration for vulnerability detection
- **Role-Based Access Control** - Admin/user permissions with file ownership validation
- **Encrypted API Key Storage** - User-specific LLM settings with secure key storage
- **Session Management** - Secure JWT-based authentication
- **Local Processing** - All data stays on your infrastructure (except optional cloud LLM calls)

#### Developer Experience
- **Comprehensive Utility Scripts** - `opentr.sh` and `opentranscribe.sh` for all operations
- **Hot Reload Support** - Development mode with automatic code reloading
- **Database Backup/Restore** - Easy data migration and disaster recovery
- **Service Health Checks** - Container orchestration with health monitoring
- **Docker Build Scripts** - Automated multi-platform builds with security scanning
- **Version Management** - Centralized VERSION file for consistent versioning
- **Code Quality Tooling** - ESLint, TypeScript strict mode, Black, Ruff
- **Comprehensive Documentation** - Docusaurus documentation site with screenshots and guides
- **TypeScript Integration** - Type-safe frontend development
- **API Documentation** - OpenAPI/Swagger automatic API docs

#### Documentation & Resources
- **Complete Documentation Site** - docs.opentranscribe.app with comprehensive guides
- **Visual Screenshots** - Step-by-step visual guides for all features
- **Installation Guides** - Multiple deployment options (Docker Hub, source, offline)
- **Configuration Reference** - Detailed environment variable documentation
- **Troubleshooting Guide** - Common issues and solutions
- **Developer Resources** - Contributing guidelines and architecture documentation
- **Blog** - Release announcements and development updates
- **One-Line Installer** - Quick setup script with hardware detection

### Changed
- **License** - Migrated from MIT to GNU Affero General Public License v3.0 (AGPL-3.0) to protect open source and ensure network copyleft
- **Version Numbering** - Starting at 0.1.0 with path to v1.0.0
- **Documentation Structure** - Migrated to dedicated Docusaurus site for better organization

### Technical Stack

#### Frontend
- Svelte 5.39.9 - Reactive UI framework
- TypeScript 5.9.3 - Type-safe development
- Vite 6.1.7 - Build tool and dev server
- Plyr 3.8.3 - Media player
- Axios 1.12.2 - HTTP client
- FFmpeg.wasm 0.12.15 - Browser-based media processing
- date-fns 4.1.0 - Date formatting
- imohash 1.0.3 - Fast file hashing

#### Backend
- Python 3.11+ - Programming language
- FastAPI - Modern async web framework
- SQLAlchemy 2.0 - ORM with type safety
- Alembic - Database migrations
- Celery - Distributed task queue
- Redis - Message broker and caching
- PostgreSQL - Relational database
- WhisperX - Speech recognition with native word-level timestamps
- PyAnnote.audio - Speaker diarization
- OpenSearch 3.3.1 - Search engine (Apache Lucene 10)
- MinIO - S3-compatible object storage
- Sentence Transformers - Semantic embeddings
- NLTK - Natural language processing
- ExifTool - Metadata extraction
- yt-dlp - YouTube download

#### AI/ML Stack
- faster-whisper - Optimized Whisper inference
- PyAnnote segmentation-3.0 - Speaker segmentation
- PyAnnote speaker-diarization-3.1 - Speaker identification
- faster-whisper cross-attention DTW - Native word-level timestamps
- Sentence Transformers all-MiniLM-L6-v2 - Semantic search (~80MB)
- Multiple LLM provider support (OpenAI, Claude, vLLM, Ollama, OpenRouter)

#### Infrastructure
- Docker & Docker Compose - Containerization
- NGINX - Reverse proxy
- Flower - Celery monitoring
- GitHub Actions - CI/CD

### Performance Benchmarks
- **Transcription Speed** - 70x realtime with large-v2 model on GPU
- **Vector Search** - 9.5x faster than previous generation
- **Query Performance** - 25% faster with 75% lower p90 latency
- **Multi-GPU Scaling** - 4 parallel workers can process 4 videos simultaneously
- **Model Cache Size** - ~2.6GB total for all AI models

### Deployment Options
- **Quick Install** - One-line installer with hardware detection
- **Docker Hub** - Pre-built images for instant deployment
- **Source Build** - Full source code with development environment
- **Offline/Airgapped** - Complete offline deployment support
- **Multi-Platform** - AMD64 and ARM64 support

### Breaking Changes
- None (first release)

### Migration Notes
- This is the first public release - no migration required
- For future releases, we will strive for backwards compatibility
- Breaking changes will be clearly announced in release notes

### Known Issues
- None critical at release time
- See GitHub Issues for community-reported items

### Contributors
- David Macey (@davidamacey) - Project Lead
- OpenTranscribe Community - Testing and feedback

### Links
- **Documentation**: https://docs.opentranscribe.app
- **GitHub Repository**: https://github.com/davidamacey/OpenTranscribe
- **Docker Hub Backend**: https://hub.docker.com/r/davidamacey/opentranscribe-backend
- **Docker Hub Frontend**: https://hub.docker.com/r/davidamacey/opentranscribe-frontend
- **Issues**: https://github.com/davidamacey/OpenTranscribe/issues
- **License**: https://github.com/davidamacey/OpenTranscribe/blob/master/LICENSE

---

## Future Roadmap

Looking ahead to v1.0.0, we plan to add:
- Real-time transcription for live streaming
- Enhanced speaker analytics and visualization
- Better speaker diarization models
- Google-style text search
- LLM powered RAG Chat with transcript text
- Other refinements along the way!

We welcome community feedback and contributions as we work towards the v1.0.0 release!

[Unreleased]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.3.3...v0.4.0
[0.3.3]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/attevon-llc/OpenTranscribe/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/attevon-llc/OpenTranscribe/releases/tag/v0.1.0
