# v0.8.0 optimization, Wave 4: live transcription and live speaker identification

- **Date:** 2026-12-05.
- **Parent plan:** `docs/design/v080_optimization_plan.md` (**MP**). Lane IDs, gate G4 and
  decisions D1–D21 are defined there. This file details MP §9 "Wave 4" and MP §6. It follows the
  shape of `v080_opt_wave0_baseline_and_gates_plan.md` (**W0**).
- **Other inputs, cited by tag:** `v080_cleanroom_engine_design.md` §7 (**CR**),
  `v080_engine_plan_reconciliation.md` (**RC**), `v080_research_native_stt_stack.md` §9 (**R**),
  `v080_backend_hot_path_audit.md` §11 (**A**), `v080_security_governance_plan.md` §6 (**SEC**).
- **Status:** executable briefs. Each lane section is meant to be handed to a fresh agent, which
  needs this file (its own section plus §0, §2 and §3) and the files that section names.
- **State of the tree when this was written.** Nothing of v0.8.0 is implemented: `engine/`,
  `tools/engine-spikes/`, `scripts/parity/` and `docs/benchmark-results/v080/` do not exist yet.
  The briefs for Waves 1, 2, 3, E, 5–6 and track WN were being written on the same day. §2 was
  checked against the Wave 1 and Wave 2 briefs as they stood (`v080_opt_wave1_plan.md` §2.3,
  `v080_opt_wave2_plan.md` §2.5, §5.3, §10) and uses their names. Every number that comes from a
  Wave 0 spike is **provisional** here and is named by the row of
  `docs/benchmark-results/v080/go-no-go.md` that replaces it. Each lane's first step is to
  re-derive the real names from the merged tree.
- **Binding rulings used:** D3 (NVIDIA model opt-in, operator-downloaded), D15 (three live
  engines chosen by the user; licence accepted at setup and recorded), D17 (HIGH match display
  follows the batch policy), D6a, D14, D16, D18. **D7 (WebSocket) and D10 (browser direct to the
  engine with an API-minted token) are listed as open in MP §11 with a standing recommendation;
  this plan builds on the recommendation.** If the owner overrules either, L4-A and L4-F are
  re-planned; the other lanes are unaffected.

## 0. Rules for every Wave 4 lane

1. **Worktree, branch, target dir.**
   `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`. Rust lanes
   set `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`. Remove
   both when the lane merges (`git worktree remove`, `git worktree prune`). Never run
   `pre-commit install` from a worktree.
2. **Light checks only.** Unit and contract tests for the touched code, each new test **watched
   failing first**; hooks through `scripts/safe-precommit.sh run --files <paths>`. **No stack, no
   GPU, no database, no compose, no integration, e2e or load run in a lane.** Tests that need one
   are written, marked, and listed under "Pending wave run". Rust crates build and test on the
   CPU feature set with trait fakes that live in test code only.
3. **Docs before code.** Each brief has a "Read first" list. Cite what was read in a `Docs:`
   commit trailer. Custom code is justified against the library it does not use.
4. **Commits.** One per concern, conventional, ONE scope, no commas. Never `--no-verify`.
5. **GPU rules (root `CLAUDE.md`).** GPU 0 is never named. Nothing kills a process. Only the
   coordinator uses GPU 1, in §17. GPU 2 only when `nvidia-smi` shows it idle.
6. **Contracts are fixed in §3.** A lane that needs a field §3 does not have stops and reports
   it; it does not add the field alone. L4-A owns the protocol files; other lanes change them
   only through L4-A or the coordinator.
7. **Model weights and licences.** The NVIDIA streaming model is never committed and never
   downloaded by a lane. Unit tests use recorded token fixtures.
8. **Privacy rules that no lane may weaken.** Nothing from a live session is written to the DB as
   a final speaker label. The engine never decides which profiles a user may see. A deleted
   profile must stop matching within 1 s. Voiceprint vectors never travel on Redis pub/sub.
9. **Where outputs go.** Scratch only in `<worktree>/.claude/tmp/`, deleted at lane end.
   Committed results only under `docs/benchmark-results/v080/live/` (coordinator, §17).

## 1. Lane overview and order

| Lane | Scope in one line | Can start | Blocks | Model / effort |
|---|---|---|---|---|
| L4-A | Protocol, token, `/v1/live` socket, sequence slots, session API, schema, Alembic | Wave 3 (needs L1-C merged) | every other lane's merge | sonnet / high |
| L4-I | Licence acceptance at setup, recorded, imported, read by catalog and engine | now (needs L2-L merged) | L4-B1, L4-F engine list | sonnet / medium |
| L4-J | **Live load harness** with simulated streams, latency scorer, `live.*` gate keys | with L4-A (from §3) | §17 (G4) | sonnet / high |
| L4-B1 | Live ASR, NVIDIA streaming model in Direct-style slots | L4-A, L2-C, L4-I | G4 streaming rows | sonnet / high |
| L4-B2 | Live ASR, Parakeet and Whisper re-decode with LocalAgreement-2 | L4-A, L2-A, L2-B, S6b | G4 re-decode rows | sonnet / high |
| L4-C | Online diarization, stable generic numbers | L4-A, L1-E | L4-G | opus / high |
| L4-G | GPU voiceprint index and matcher | L4-C, L1-G, S10 | G4 voiceprint rows | opus / high |
| L4-H | Python side: internal servicer, profile scope, change events, display policy | L4-A, LE-A | L4-G wave tests, L4-E | sonnet / high |
| L4-D | Priority control loop: live-open caps, AIMD | L4-B1, L4-B2, L2-C | G4 "under batch load" | opus / high |
| L4-E | Persistence: multipart archive, checkpoints, sweeper, draft, batch handoff | L4-A, L4-H, L2-F | G4 end-of-session rows | sonnet / medium |
| L4-F | Frontend live view in 12 locales | L4-A schema (§3.4) | G4 browser check | sonnet / high |
| **M4** | Coordinator measurement session for G4 (not a lane) | all merged, sweep green | G4 | coordinator |

```mermaid
flowchart LR
  A[L4-A protocol + slots] --> B1[L4-B1 streaming]
  A --> B2[L4-B2 re-decode]
  A --> C[L4-C online diarization]
  A --> H[L4-H Python sync]
  A --> E[L4-E persistence]
  A --> F[L4-F frontend]
  A --> J[L4-J load harness]
  I[L4-I licence] --> B1
  I --> F
  C --> G[L4-G voiceprint index]
  H --> G
  H --> E
  B1 --> D[L4-D control loop]
  B2 --> D
  J --> M4[M4 / G4]
  D --> M4
  G --> M4
  E --> M4
  F --> M4
```

L4-A, L4-I, L4-J and L4-F start together (L4-J and L4-F code against §3, not against L4-A's
branch). The rest start when L4-A merges. MP §8.1 allows the protocol and frontend lanes to start
during Wave 3.

## 2. Preconditions from earlier waves

**Step 0 of every lane:** confirm each row below in the merged tree with `rg`, and use the merged
name where it differs. Report the difference in the lane report; do not rename earlier-wave code.

| Needed | From | Assumed name (MP §9) | Used by |
|---|---|---|---|
| Engine server, `Class { Live, Interactive, Bulk, Backfill }`, `ClassQueue<T>`, `Admission`, bounded stage DAG, metrics registry, SIGTERM drain; internal secret as `authorization: Bearer <secret>` from `auth.internal_secret_file`; `CapacityReply.live_slots_free` | L1-C, L1-B | `engine/crates/ot-engine-core`, `ot-engine-server`. **The Wave 1 brief gives admission no live-slot lease**, so L4-A's `SlotTable` owns the live slot count and feeds `live_slots_free` | L4-A, L4-D |
| `engine.proto`, tonic and Python codegen, drift hook, `contract_version` and feature list | L1-B | `engine/proto/ot_engine/v1/engine.proto`, `backend/app/engine_client/_gen/` | L4-A, L4-H, L4-E |
| File-backed PCM spool, object-store client, least-privilege write to the live prefix | L1-D | `ot-engine-audio::PcmSpool`; `object_store` or `aws-sdk-s3` (L1-D's choice) | L4-C, L4-E |
| speakrs segmentation and embedding behind per-model batchers; batch pipeline; `Embed` | L1-E | `ot-engine-diar` (`SegmentationBackend`, `EmbeddingBackend`) | L4-C, L4-G |
| Engine overlay, `--with-engine`, provisioning, internal secret generated at setup | L1-F | `docker-compose.engine.yml`, `scripts/lib/` | L4-A, L4-H, L4-I |
| `cosine_topk` kernel with a host reference | L1-G | `ot-engine-gpu/src/topk.rs` | L4-G |
| Engine TOML, profiles, `deny_unknown_fields` | L1-K | `ot-engine-config`, `engine/config/profiles/*.toml` | all Rust lanes |
| Parakeet adapter, token to word assembly, bias constants, slice rotation (`rotation.rs`: "Wave 4's re-decode windows enter here as class `Live`") | L2-A | `ot-engine-asr/src/parakeet/` | L4-B1, L4-B2 |
| Whisper bridge, shared word module, window scheduler, live-open cap hook | L2-B | `ot-engine-asr/src/whisper/` (`words.rs`) | L4-B2 |
| GPU executor, VRAM governor, model registry, per-model batchers over `Class` | L2-C | `ot-engine-gpu`: `Governor`, `Lease`, `LeaseKind::{Weights, Workspace, Arena, Index}`, `ModelRegistry`, `BatcherCore<T, K>` (config key `live_open_max_batch`), `ModelRunner` with `gate.live_open()` (always false until L4-D) and `gate.checkpoint()`. scriptrs and speakrs batch internally through their own knobs (`SchedulerConfig`) | L4-B1, L4-B2, L4-C, L4-D, L4-G |
| Word to speaker assignment | L2-D | `ot-engine-assemble` | L4-C, L4-E |
| Python thin client, `dispatch_transcription_pipeline` on the engine | L2-F | `backend/app/engine_client/` | L4-E |
| LID | L2-K | `ot-engine-asr/src/lid.rs` | L4-B2 |
| Licence-aware catalog and the generated engine model manifest | L2-H, L2-L | `backend/app/core/local_asr_catalog.py` → `engine/config/models.gen.json` (`ot-engine-models/v1`: `licence {id, commercial_use, acceptance_required, url}`, `timing_offset_ms`), read by `ot-engine-asr/src/manifest.rs` | L4-I, L4-B1, L4-F |
| `speakers_v5`, profile `voice_state` | LE-A, GE | `services/opensearch_service/` | L4-H |
| Parity scorers and gate runner, `parity_thresholds.json` | L0-B, L0-C | `scripts/parity/`, `scripts/parity_gate.py` | L4-J |

**G0 rows this wave reads** (`docs/benchmark-results/v080/go-no-go.md`):

| Row | Spike | Feeds | Provisional value used below |
|---|---|---|---|
| Streaming capacity at p95 ≤ 150 ms per chunk | S6 | `live.max_streams`, G4 | 32 |
| Largest batch class that holds the live budget, per engine | S6 | `live.open_cap_launch_ms`, per-model `live_open_max_batch` | 40 ms; Parakeet 4; Whisper 2 |
| Are upstream scheduler hooks needed? | S6 | L4-D scope (§12.4) | no |
| Re-decode capacity and latency | S6b | `live.max_redecode_sessions`, the `live.redecode.*` thresholds, the commit rule L4-B2 ports | Parakeet 8, Whisper 4 |
| Live bands for 1.5 / 3 / 5 s windows; GEMM latency; FP16 or FP32 index | S10 | L4-G, L4-H band constants | HIGH 0.75, MEDIUM 0.50, fp16 |
| Residency with live on | S7 | which family is evicted when the streaming model loads | non-default family evicted |
| One process per card, stream priorities exposed | S5 | L4-D item 3 | one process; no priorities |

If a row is missing when a lane starts, the lane uses the provisional value, keeps it in config
(never in code), and lists it as "pending G0" in its report.

## 3. Shared contracts (fixed here so the lanes run in parallel)

### 3.1 Session lifecycle

```mermaid
stateDiagram-v2
  [*] --> minted: POST /api/live/sessions
  minted --> open: engine accepted the socket (Heartbeat)
  minted --> abandoned: not opened within 5 min (sweeper)
  open --> ending: stop, max duration, idle, revoked, engine shutdown, socket lost
  ending --> ended: SessionEnded stored, draft saved, batch dispatched
  open --> abandoned: no heartbeat for live.abandon_after_s (sweeper finalises)
  abandoned --> ended: sweeper completed the archive and dispatched batch
  open --> recovered: browser uploaded its backup (POST .../recover)
  abandoned --> recovered: same
  recovered --> ended: batch dispatched on the backup
  ended --> [*]
```

There is **no mid-session resume in protocol v1** (§19 DV-11). A lost socket ends the engine
session with what it has; the browser keeps recording locally and can recover the whole session
from its backup.

### 3.2 REST: session API (Python, owned by L4-A; `/recover` by L4-E)

| Route | Body | Reply | Errors |
|---|---|---|---|
| `POST /api/live/sessions` | `{title?, language: "en"\|…\|"auto", engine: "auto"\|"nvidia_streaming"\|"parakeet"\|"whisper", voiceprint_consent: "granted"\|"declined"\|"unset", collection_uuids?: []}` | `201 {session_uuid, file_uuid, ws_url, subprotocol: "ot-live.v1", token, token_expires_at, engine_id, engines_available: [...], identity_display, captions: "live"\|"after_session", max_duration_s}` | `403` legal or privacy gate, or a service token; `409` user at its session cap; `503` + `Retry-After` when no engine has a free slot; `422` engine not offered |
| `POST /api/live/sessions/{uuid}/token` | — | a fresh token for a session still `minted` (the first one expired unused) | `409` if not `minted` |
| `GET /api/live/sessions/{uuid}` | — | `{state, end_reason, file_uuid, duration_s}` | `404` outside the caller's scope |
| `POST /api/live/sessions/{uuid}/recover` (L4-E) | multipart upload of the browser backup | `202 {file_uuid}` | `409` if `ended` with a complete archive |
| `GET /api/live/engines` | — | the catalog view for the selector: `[{engine, installed, licence_accepted, languages, latency_class, capacity_free}]` | — |

`ws_url` is same-origin: `/engine/<engine_id>/v1/live` (nginx in prod, the Vite proxy in dev), so
the SPA's `connect-src 'self'` CSP holds and no engine port is published.

### 3.3 Live token (owned by L4-A; MP §14 security interface)

- **Format:** compact JWS, `alg: EdDSA` (Ed25519; RFC 8037), header `{alg, kid, typ: "ot-live+jwt"}`.
  Verifiers accept exactly that `alg` and `typ` (RFC 8725 §3.1, §3.11).
- **Keys:** an Ed25519 pair generated at setup. The private PEM is readable only by the API
  container. Public PEMs sit in a directory mounted read-only into every engine, one file per key
  id: `<secrets>/live-keys/<kid>.pub.pem`, `kid` = first 16 hex of the SHA-256 of the public key
  DER. Rotation: add the new public file, switch the API to the new private key, remove the old
  public file after 5 minutes. The engine re-reads the directory every 60 s and on SIGHUP.
- **Claims:**

  | Claim | Value |
  |---|---|
  | `iss` | `opentranscribe-api` |
  | `aud` | `ot-engine-live` |
  | `sub` | user uuid |
  | `sid` | live session uuid |
  | `fid` | media file uuid (`file_ref`; logs only) |
  | `eng` | engine id the slot was reserved on |
  | `org` | organisation uuid, or absent |
  | `jti` | random uuid, single use |
  | `iat`, `nbf`, `exp` | `exp − iat ≤ 60` s; engine leeway 5 s |
  | `lang` | session language or `auto` |
  | `engs` | engines this session may use (installed, licence accepted, allowed by policy) |
  | `max_s` | hard duration limit (the user's recording limit, ≤ 7200 by default) |
  | `vp` | `true` if voiceprints are allowed for this session, else `false` |
  | `idp` | `name_unconfirmed` or `suggestion_only` (D17, §11) |
  | `txt` | `live` or `after_session` (§19 DV-9) |
  | `fk` | fairness key (the HMAC of MP §3.5), for consolidation jobs |

- **Single use:** the engine runs `SET live:jti:<jti> 1 NX EX 120` on Redis at the handshake. A
  failed `NX`, or Redis unreachable, refuses the socket (fail closed).
- **Lifetime after connect:** `exp` bounds only the connect. An open session lives until `stop`,
  `max_s`, idle timeout or revocation. Python revokes by publishing
  `{sid}` or `{sub}` on Redis channel `live_control`; the engine closes with 4004. The publishers
  are the existing `publish_session_revocation` / `publish_token_revocation` call sites
  (`backend/app/utils/websocket_notify.py`).
- **Service tokens:** `otst_` tokens are refused on every route of §3.2 in v0.8.0 (403).
  `media:stream` stays a reserved name (SEC §6.1).
- **Presenting the token to Python:** the engine sends the same JWS in every `LiveControl` call
  (§3.5). Python checks the signature, `aud`, that `sid` is a row in state `minted`, `open` or
  `ending`, and that `eng` equals the calling engine. It does **not** check `exp` there: the
  session row is the authority on liveness.

### 3.4 WebSocket protocol v1 (`/v1/live`)

**Handshake.** `GET /v1/live` with `Sec-WebSocket-Protocol: ot-live.v1, ot-live.token.<JWS>`.
The engine verifies the token and the `Origin` (allow-list `live.allowed_origins`) **before** it
upgrades, answers `Sec-WebSocket-Protocol: ot-live.v1`, burns the `jti`, and reserves the slot.
A `token` query parameter is refused with HTTP 400 (§19 DV-1). The client must send `start`
within 5 s.

**Client → server.**

| Frame | Content |
|---|---|
| text `start` | `{"type":"start","v":1,"language":"en","engine":"auto","lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40}` |
| binary audio | 20-byte little-endian header, then PCM16 LE mono 16 kHz. Header: `u8 kind=1`, `u8 version=1`, `u16 flags=0`, `u64 first_sample_index`, `u64 send_unix_us`. Payload 20–200 ms (640–6400 bytes), even length |
| text `clock` | `{"type":"clock","t0_us":…}`; sent at start and every 10 s; used to estimate the clock offset for the ingress metric |
| text `pin` | `{"type":"pin","speaker":2,"profile_uuid":"…"\|null}` after the user confirmed an identity through the Python API |
| text `stop` | `{"type":"stop"}` |

**Server → client.** JSON text. Every event has `type`, `seq` (u64, strictly increasing per
session) and `t` (session seconds at emission).

| Event | Fields | Meaning |
|---|---|---|
| `ready` | `session_uuid, engine, engine_reason, model, tick_ms, commit_policy: "streaming"\|"local_agreement_2"\|"none", latency_class: "low"\|"medium"\|"high", voiceprints: "ready"\|"loading"\|"off", identity_display, captions, limits{max_s,max_frame_ms,send_buffer_ms}` | sent once after `start` |
| `partial` | `utt, rev, text, words[{w,start,end,conf}]` | the unstable tail of utterance `utt`; replaces the previous `partial` of that `utt` |
| `final` | `utt, idx, words[{w,start,end,conf,speaker?}], speaker: n\|null, eou: bool` | committed words, appended at word index `idx`. **Immutable**. A word the diarizer has already settled carries `speaker` (the turn it overlaps most, by `ot-engine-assemble`); `speaker` of the `final` is set when every word has one. Later words omit it and take their speaker from the `turn` events (L4-WS) |
| `turn` | `start, end, speaker, provisional: bool` | who spoke when; the client assigns speakers to words by time overlap |
| `speaker` | `speaker, first_heard` | a new generic speaker number (the client renders "Speaker n" in its locale) |
| `speaker_relabel` | `from, to, reason: "consolidation"\|"merge"` | the only way a number changes |
| `speaker_identity` | `speaker, profile_uuid, confidence, unconfirmed: true` | HIGH band where `idp = name_unconfirmed` |
| `speaker_suggestion` | `speaker, profile_uuid, confidence, band: "high"\|"medium", margin, evidence_s` | needs a user click |
| `speaker_identity_withdrawn` | `speaker, profile_uuid, reason: "hysteresis"\|"profile_deleted"\|"index_stale"` | remove a shown identity or suggestion now |
| `voiceprints` | `state: "ready"\|"paused"\|"off", profiles: n` | index state changed |
| `degraded` | `what: "partials_skipped"\|"asr_skipped"\|"no_engine_for_language", from?, to?` | non-terminal; the batch pass covers the gap |
| `clock` | `t0_us, t1_us, t2_us` | reply to `clock` (receive and send stamps) |
| `busy` | `retry_after_ms, reason: "live_slots"\|"vram"\|"model_loading"` | then close 1013 |
| `error` | `code, message, fatal` | fatal ones are followed by a close |
| `ended` | `reason: "client_stop"\|"max_duration"\|"idle"\|"revoked"\|"engine_shutdown"\|"client_lost", duration_s, file_uuid, final_words` | then close 1000 |

The engine never sends a profile name. The browser resolves `profile_uuid` through the Python API
under the normal visibility rules. When `captions = after_session`, no `partial` or `final` is
sent; every speaker event still is.

**Close codes.** 1000 normal · 1013 busy (RFC 6455 §7.4.1) · 4003 token invalid, expired or
replayed · 4004 session revoked (same number as `/api/ws`) · 4400 protocol error · 4403 origin
not allowed · 4408 no `start` in time, or the client stopped reading · 4413 frame too large ·
4429 audio faster than real time beyond the ring.

**Flow control (every queue bounded).**

- Per-session PCM ring: 30 s (`live.ring_s`). The socket reader writes into the ring and the
  archive buffer and returns; it never waits for the GPU.
- A consumer that falls behind **coalesces**: it takes all pending audio at its next tick. If the
  unread audio would exceed the ring, the oldest unread span is skipped for ASR and diarization
  only (`degraded{what:"asr_skipped",from,to}`); the archive always keeps every sample.
- Outbound events: a bounded channel of 256 per session. When full, the oldest `partial` is
  dropped (a newer one replaces it anyway). `final` and speaker events are never dropped; if they
  cannot be queued for 10 s the socket is closed with 4408 and the session ends `client_lost`.
- The server sends a WebSocket Ping every 10 s; two missed Pongs end the session `client_lost`.
- The client keeps at most 2 s of audio unsent (`WebSocket.bufferedAmount` ≤ 64 000 bytes). Over
  that it stops sending, tells the user, and continues **recording only**.

**Schema source.** The Rust serde types in `ot-engine-live/src/protocol.rs` are the source.
`live.schema.json` (JSON Schema) is generated from them and committed; the TypeScript types are
generated from that file. Both are checked for drift by hooks (L4-A), the same pattern as
`backend/openapi.json` → `frontend/src/lib/api/generated/openapi.d.ts`.

### 3.5 `LiveControl` gRPC: engine → Python (proto by L4-A, servicer by L4-H, two handlers by L4-E)

Added to `engine/proto/ot_engine/v1/engine.proto`. Every call carries the internal secret (`authorization: Bearer <secret>`,
the same file and rule as L1-C's gRPC layer) **and** `session_token`. Python listens on `internal-rpc:8720`, on the
internal network only (§19 DV-4).

```protobuf
service LiveControl {
  rpc Heartbeat(LiveHeartbeat) returns (LiveAck);                                  // open, every 10 s
  rpc GetProfileCentroids(ProfileCentroidsRequest) returns (stream ProfileCentroidsChunk);
  rpc ValidateIndexVersion(IndexVersionRequest) returns (IndexVersionReply);
  rpc Checkpoint(LiveCheckpoint) returns (LiveAck);                                // every 30 s
  rpc SessionEnded(LiveSessionEnded) returns (LiveAck);                            // idempotent on sid
}
message ProfileCentroidsRequest { string session_token = 1; repeated bytes profile_uuids = 2; } // empty = whole scope
message ProfileCentroidsChunk {
  string scope_key = 1;            // opaque; equal for sessions with the same owner scope
  bytes  scope_version = 2;        // opaque 16 bytes; compared for equality only
  string embedding_model = 3; string model_revision = 4; string math = 5;
  LiveBands bands = 6;             // first chunk only
  repeated ProfileRow rows = 7;    // <= 2000 per chunk
  repeated bytes not_visible = 8;  // requested uuids the owner may not (or no longer) see
  bool last = 9;
}
message ProfileRow { bytes profile_uuid = 1; uint64 version = 2; bytes vector_f32le = 3; } // 256 x f32, L2-normalised
message LiveBands { float high = 1; float medium = 2; float margin = 3; float hysteresis = 4; uint32 hold_ticks = 5; float min_evidence_s = 6; }
message IndexVersionRequest { string session_token = 1; bytes scope_version = 2; }
message IndexVersionReply { bool current = 1; bool voiceprints_allowed = 2; }
message LiveCheckpoint {
  string session_token = 1; uint64 seq = 2; double duration_s = 3;
  repeated Segment segments = 4;   // new final segments since seq-1, JobResult.segments shape, generic speaker numbers
  LiveArchive archive = 5;
}
message LiveArchive { string object_key = 1; string upload_id = 2; repeated ArchivePart parts = 3; }
message ArchivePart { uint32 number = 1; string etag = 2; uint64 bytes = 3; }
message LiveSessionEnded {
  string session_token = 1; string reason = 2; double duration_s = 3;
  string object_key = 4; uint64 bytes = 5; string sha256 = 6; bool archive_complete = 7;
  repeated Segment tail_segments = 8; Provenance provenance = 9; repeated LivePin pins = 10;
}
```

### 3.6 `voiceprint_changes` (Redis pub/sub, published by Python, L4-H)

Channel `voiceprint_changes`. JSON, **no vectors**:

```json
{"v":1,"op":"upsert|delete|scope_changed","profile_uuid":"…","owner":"<hmac of owner uuid>",
 "org":"<hmac of org uuid>|null","version":17,"published_unix_us":1796400000000000}
```

- `delete`: every engine tombstones that profile in every loaded index at once, with no call
  back to Python.
- `upsert`: each engine, for each loaded index whose owner or org matches, calls
  `GetProfileCentroids(session_token, [profile_uuid])` with the token of a session using that
  index. Python answers with the row, or lists it in `not_visible`.
- `scope_changed` (a share, an unshare, a consent or policy change, a membership change): the
  matching indexes are re-validated at once with `ValidateIndexVersion` and re-loaded if stale.
- Pub/sub can lose a message, so every index is also re-validated at each session start and
  every 60 s (MP §6.5).

### 3.7 Rust layout and the seams between lanes

New crate `engine/crates/ot-engine-live/` (scaffold by L4-A). Each lane owns its modules; nobody
edits another lane's module.

| Path | Owner | Contents |
|---|---|---|
| `src/protocol.rs`, `src/bin/live_schema.rs` | L4-A | wire types, schema export |
| `src/auth.rs`, `src/ws.rs`, `src/session.rs`, `src/ring.rs`, `src/slots.rs`, `src/clock.rs`, `src/control.rs`, `src/metrics.rs` | L4-A | token check, socket, session loop, PCM ring, **sequence slots**, latency stamps, `LiveControl` client, metric set |
| `src/asr/mod.rs` | L4-A | `LiveAsr` trait, `auto` resolution table (data filled by B1/B2) |
| `src/asr/streaming.rs` | L4-B1 | NVIDIA streaming engine |
| `src/asr/redecode.rs`, `agreement.rs`, `endpoint.rs`, `oldest.rs` | L4-B2 | re-decode engines |
| `src/diar/{mod,online,cluster,consolidate,labels}.rs` | L4-C | online diarization |
| `src/voiceprint/{mod,index,store,matcher,sync}.rs` | L4-G | index and matcher |
| `src/persist.rs` | L4-E | archive and checkpoints |
| `engine/crates/ot-engine-gpu/src/sched.rs` | L4-D | control loop |
| `engine/crates/ot-engine-config/src/licence.rs` | L4-I | acceptance reader |
| `engine/crates/ot-engine-bench/` | L4-J | load harness |
| `engine/crates/ot-engine-server/src/live.rs` | L4-A creates; each lane adds one line | builds a session's parts |

Seams (defined by L4-A in `ot-engine-live`, object-safe, `Send`):

```rust
pub trait LiveAsr {            // one per engine kind; shared by all its sessions
    fn kind(&self) -> LiveEngineKind;
    fn open(&self, cfg: &AsrSessionCfg, lease: SlotLease) -> Result<Box<dyn AsrSession>, LiveError>;
}
pub trait AsrSession { fn on_audio(&mut self, ring: &PcmRing, now: SessionTime); fn on_stop(&mut self); }
pub trait LiveDiarizer { fn open(&self, cfg: &DiarSessionCfg) -> Box<dyn DiarSession>; }
pub trait IdentityMatcher { fn open(&self, cfg: &IdSessionCfg) -> Result<Box<dyn IdSession>, LiveError>; }
pub trait Archive { fn open(&self, cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError>; }
pub struct LiveParts { pub asr: Vec<Arc<dyn LiveAsr>>, pub diar: Option<Arc<dyn LiveDiarizer>>,
                       pub ident: Option<Arc<dyn IdentityMatcher>>, pub archive: Option<Arc<dyn Archive>> }
```

Sessions emit through an `EventSink` (the bounded channel of §3.4). A part that is `None` is a
real product state, not a stub: no ASR engine for the language means diarization-only
(MP §6.3), `vp = false` means no matcher. GPU work is never called from a tokio worker: each
`LiveAsr`, the diarizer and the matcher own an OS thread and receive ticks over bounded channels.

### 3.8 Metrics, and how every latency target is measured

"Arrival" is the wall time at which the engine wrote a sample into the session ring. The ring
keeps one arrival stamp per received frame, so the arrival of any sample index is known.

| Target (MP §6.1) | Metric (label sets fixed in code) | Definition | Owner |
|---|---|---|---|
| Transport p50 ≤ 20 / p95 ≤ 50 ms | `ot_engine_live_ingress_seconds` | ring write time − (`send_unix_us` + clock offset from the `clock` exchange, minimum-RTT sample) | L4-A |
| Streaming ASR p50 ≤ 60 / p95 ≤ 150 ms | `ot_engine_live_chunk_latency_seconds{engine}` | chunk complete in the ring → its `partial` queued | L4-B1 |
| First word p50 ≤ 400 / p95 ≤ 700 ms | `ot_engine_live_word_latency_seconds{engine,kind="partial"}` | first event containing the word − arrival of the sample at the word's end | B1, B2 |
| Finalization | `…{kind="final"}` and `ot_engine_live_eou_latency_seconds{engine}` | per word: `final` queued − arrival of the word's end sample. Per utterance: endpoint sample arrival → last `final` of the utterance. p50 ≤ 600 ms / p95 ≤ 1.2 s for the per-utterance metric on the streaming engine | B1, B2 |
| Speaker label p50 ≤ 1.0 / p95 ≤ 2.0 s | `ot_engine_live_speaker_label_seconds` | `speaker` queued − arrival of that speaker's `first_heard` sample | L4-C |
| Label stability ≤ 1 per 10 min | `ot_engine_live_relabels_total` | relabels per speaker after the first 60 s | L4-C |
| Match compute p50 ≤ 0.2 / p95 ≤ 1 ms | `ot_engine_live_voiceprint_lookup_seconds{backend,n_bucket}` | query batch ready → top-k on the host | L4-G |
| Who is talking p50 ≤ 1.5 / p95 ≤ 3.0 s | `ot_engine_live_identity_seconds` | first `speaker_identity` or `speaker_suggestion` − arrival of `first_heard` | L4-G |
| Profile sync p50 ≤ 1 / p95 ≤ 2 s; erasure ≤ 1 s | `ot_engine_live_voiceprint_sync_seconds{op}` | applied − `published_unix_us` | L4-G |
| Session start p50 ≤ 50 / p95 ≤ 200 ms warm | `ot_engine_live_session_start_seconds{phase}` | `verify`, `slot`, `index` phases | L4-A, L4-G |
| Live-open cap held | `ot_engine_batch_slice_seconds` with `ot_engine_live_sessions > 0` | no batch launch group above `live.open_cap_launch_ms` | L4-D |

Also: `ot_engine_live_sessions{engine}`, `ot_engine_live_slots{engine,state}`,
`ot_engine_live_busy_total{reason}`, `ot_engine_live_partials_skipped_total{engine}`,
`ot_engine_live_asr_skipped_seconds_total`, `ot_engine_live_voiceprint_index_bytes`,
`ot_engine_live_voiceprint_profiles`.

The same quantities are measured a second time **from outside** by the L4-J harness (event
receive time against its own send schedule), which adds the network leg. G4 gates the engine
histograms for the server-side rows and the harness numbers for the end-to-end and accuracy rows
(§17).

### 3.9 Configuration

- **Engine TOML (`[live]`, infrastructure; L1-K's schema, extended by L4-A):** `max_streams`,
  `max_redecode_sessions.{parakeet,whisper}`, `open_cap_launch_ms`, `max_session_idle_ms`,
  `ring_s = 30`, `allowed_origins`, `keys_dir`, `control_url`, `idle_evict_s`,
  `[live.streaming] chunk_ms = 160, endpoint_silence_ms = 320, catchup_max_chunks_per_tick = 4`,
  `[live.redecode.parakeet] hop_ms = 320, window_max_s = 20`,
  `[live.redecode.whisper] hop_ms = 1000, window_max_s = 28, prompt_words = 200`,
  `[live.redecode] endpoint_silence_ms = 600, context_s = 1.0`,
  `[live.diar] tick_ms = 500, window_s = 10, consolidate_every_s = 60, consolidate_window_s = 600, tau_active, rho_update, delta_new, relabel_margin = 0.1`,
  `[live.voiceprint] device_cap_mb = 200, cpu_below_profiles, revalidate_s = 60`,
  `[live.archive] part_mib = 5`.
- **DB-backed `SystemSettings` (user-facing; coded defaults in `backend/app/core/constants.py`):**
  `live.enabled` (true), `live.max_sessions_per_user` (1), `live.default_engine` (`auto`),
  `live.identity_display` (`follow_batch` | `suggestion_only`, restrict-only),
  `live.abandon_after_s` (120). User setting: preferred live engine. No new env var except the
  key and secret file paths L1-F's convention requires, mirrored in `.env.example`.

---

## 4. L4-A: live protocol, token, socket, sequence slots, session API

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-A`. **Branch:** `v080/L4-A-<slug>`.

### 4.1 Why

- There is no audio ingress today. `/api/ws` carries server-to-client JSON only, and the browser
  recorder sends nothing until stop ([A §11.1]).
- D10 puts the audio path browser → engine, so Python must mint a credential the engine can
  check offline, and the engine must refuse instead of queueing when it is full ([RC] A13, A14).
- Every other Wave 4 lane plugs into the session loop and the slot table this lane builds.

### 4.2 Read first

- MP §3.5, §3.11.3 (sequence-batcher row), §6 (all), §14; CR §7.1, §7.2, §7.8; SEC §1.2 T5, §6.1;
  A §11.2.
- **Triton sequence batcher** (triton-inference-server/server, `main`, read 2026-12-05):
  `docs/user_guide/batcher.md` § "Sequence Batcher"; `docs/user_guide/model_execution.md`
  § "Stateful Models" and "Control Inputs" (`CONTROL_SEQUENCE_START`, `_END`, `_READY`,
  `_CORRID`); `docs/user_guide/implicit_state_management.md` § "Scheduling Strategies": Direct
  ("each sequence is routed to a dedicated batch slot within the model instance"; "If no batch
  slot is available for the new sequence, Triton places the inference request in a backlog") and
  Oldest ("never includes more than one request from a given sequence in a batch");
  `triton-inference-server/common` `protobuf/model_config.proto` `ModelSequenceBatching`
  (`max_sequence_idle_microseconds`: "a default value of 1000000 (1 second) is used").
  **Two deliberate differences:** we have no backlog (a session that finds no slot gets `busy`,
  [RC] A13), and our idle limit is 30 s because "idle" here means the socket sent no frames, not
  that the model saw no request.
- axum `extract::ws` (docs.rs, the pinned version): `WebSocketUpgrade::protocols`,
  `max_message_size`, `max_frame_size`, `on_failed_upgrade`; the `websockets` example. tokio:
  bounded `mpsc`, `time::interval` and `MissedTickBehavior`, `select!` cancellation safety.
- RFC 6455 §1.9 and §4 (subprotocols), §7.4 (close codes; 4000–4999 are private use).
- RFC 8037 (EdDSA in JOSE), RFC 8725 (JWT best practice). `jsonwebtoken` crate docs
  (`DecodingKey::from_ed_pem`, `Validation`: `set_audience`, `set_issuer`, `leeway`, `algorithms`).
  `joserfc` docs for the pinned version (`OKPKey`, `jwt.encode`, and whether `EdDSA` must be
  listed explicitly in `algorithms`).
- `redis` crate docs (`SET` with `NX` and `EX`; pub/sub with reconnect). `schemars` docs
  (`JsonSchema` derive, `schema_for!`). `json-schema-to-typescript` README.
- Code: `backend/app/api/websockets.py` (origin check `:788-797`, close codes `:47`),
  `backend/app/services/ws_admission.py`, `backend/app/auth/token_service.py`,
  `backend/app/legal/processing_gate.py:232-243`, `backend/app/services/privacy/gates.py`,
  `backend/app/services/task_recovery_stuck.py:259`, `backend/app/models/media.py`,
  `backend/alembic/CLAUDE.md`, `backend/app/api/CLAUDE.md`, `nginx/site.conf.template:111-135`,
  `frontend/vite.config.ts:92-145`, `setup-opentranscribe.sh:1320-1350`, and L1-F's secret
  generation in `scripts/lib/`.

### 4.3 Files and types

**Engine.**

- `engine/crates/ot-engine-live/` (new crate; `#![forbid(unsafe_code)]`), modules as §3.7.
  - `protocol.rs`: `ClientMsg`, `ServerEvent`, `AudioHeader`, `CloseCode`, `LiveEngineKind`,
    `EndReason`. All derive `serde` and `schemars::JsonSchema`, with
    `#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]`.
  - `auth.rs`: `LiveClaims`, `KeySet` (directory of public PEMs, reloaded), `verify(token, now)
    -> Result<LiveClaims, AuthError>`, `JtiStore` trait with a Redis implementation.
  - `ring.rs`: `PcmRing` (fixed capacity, `i16` samples, absolute sample index, per-frame
    arrival stamps, `read_from(index)`, `oldest()`), single writer and many readers.
  - `slots.rs`: **sequence slots.** `SlotTable<K>` with `reserve(kind) -> Result<SlotLease, Busy>`,
    `touch(lease)`, `sweep_idle(now)`. Direct-style: one slot per session for its lifetime,
    capacity per engine kind from config. The table is the one place live slots are counted; it
    feeds `CapacityReply.live_slots_free` and the Redis registry record. START = `reserve`,
    READY = the session's ring holds a full tick, END = lease drop, CORRID = session id,
    idle = `live.max_session_idle_ms`.
  - `session.rs`: `Session` state machine (`AwaitStart → Running → Stopping → Ended`), the loop
    that feeds `LiveParts`, `EventSink` with the drop-oldest-partial rule, `max_s` and idle
    timers, revocation.
  - `clock.rs`: `SessionTime`, sample index ↔ seconds, clock-offset estimator.
  - `control.rs`: tonic client for `LiveControl` with a timeout on every call (default 2 s; 10 s
    for the centroid stream) and bounded retry.
  - `ws.rs`: axum handler: header checks, upgrade, reader task, writer task, Ping.
  - `metrics.rs`: the metric set of §3.8 registered in L1-C's registry.
  - `src/bin/live_schema.rs`: prints the schema; `--check <file>` exits 1 on drift.
- `engine/proto/ot_engine/v1/engine.proto`: add `LiveControl` (§3.5); regenerate both sides.
- `engine/proto/ot_engine/live/v1/live.schema.json` (generated, committed).
- `engine/crates/ot-engine-server/src/live.rs`: route `/v1/live`, `LiveParts` builder, capacity
  (`live_slots_free` per kind) added to `Admin.Capacity` and the Redis registry record.
- `engine/crates/ot-engine-config`: the `[live]` section of §3.9; the six shipped profiles
  updated; `config check` rejects `max_streams > 0` with no `keys_dir`.

**Python.**

- `backend/app/services/live/tokens.py`: `mint_live_token(session, claims) -> str`,
  `verify_live_token_for_control(token, engine_id) -> LiveTokenClaims` (rules of §3.3).
- `backend/app/services/live/sessions.py`: `create_session`, `remint_token`, `mark_open`,
  `mark_ending`; gates in this order: service token refused → `live.enabled` → legal gate →
  per-user cap → engine pick from the registry (a free slot for an allowed engine) → privacy
  (`vp`, `idp`, `txt`) → rows → token.
- `backend/app/services/live/session_queries.py`: all SQL for the two new tables.
- `backend/app/models/live_session.py`, `backend/app/schemas/live.py`.
- `backend/app/api/endpoints/live.py`: thin handlers for §3.2 (not `/recover`). Rate-limited like
  the other session-creating routes.
- `backend/alembic/versions/v<N>_add_live_sessions.py` (number assigned at merge):
  - `media_file.live` boolean, not null, default false; partial index where true.
  - `live_session`: `id` int PK, `uuid` unique; `media_file_id` FK unique; `user_id`,
    `organization_id`; `engine_id`; `state` (CHECK list of §3.1); `language`,
    `engine_requested`, `engine_resolved`; `created_at`, `opened_at`, `last_heartbeat_at`,
    `ended_at`, `end_reason`; `archive` JSONB; `checkpoint_seq` int; index
    `(state, last_heartbeat_at, id)` for the sweeper; index `(user_id, state)` for the cap.
  - `live_session_checkpoint`: `id` int PK; `live_session_id` FK; `seq` int; `payload` JSONB;
    `created_at`; unique `(live_session_id, seq)`.
- `backend/app/services/task_recovery_stuck.py`: `recover_stuck_files_without_celery_tasks` and
  any sibling that selects `PROCESSING` files must exclude `media_file.live` rows whose session
  is not `ended` (MP §6.6: the sweeper is their recovery).
- `backend/openapi.json` and `frontend/src/lib/api/generated/openapi.d.ts` regenerated.

**Deployment.**

- `scripts/lib/live_keys.sh` (`--help`, shellcheck clean): `openssl genpkey -algorithm ed25519`,
  the public half, the `kid`; idempotent; called from `setup-opentranscribe.sh` and from
  `./opentr.sh start` when the key is missing, in the same place L1-F creates the internal
  secret. Mounts added to `docker-compose.engine.yml` (public dir, read-only) and the backend
  service (private file, read-only).
- `nginx/site.conf.template`, `frontend/nginx.conf`, `frontend/nginx-pki.conf`,
  `scripts/pki/nginx-pki-dev.conf`: `location ~ ^/engine/(?<eng>[a-z0-9-]+)/v1/live$` proxied to
  the engine through a variable and `resolver 127.0.0.11` (the optional-upstream rule in
  `frontend/CLAUDE.md`), `Upgrade`/`Connection` set, `Origin` forwarded, `proxy_read_timeout`
  above `max_s`, `access_log` without the `Sec-WebSocket-Protocol` header.
- `frontend/vite.config.ts`: a `/engine` proxy entry with `ws: true` for dev.

### 4.4 Tests (red first)

Rust, in `ot-engine-live` (tokio tests with paused time; a fake `JtiStore`, fake `LiveControl`):

- `auth`: expired, not-yet-valid, wrong `aud`, wrong `typ`, `alg: none`, `alg: HS256` signed with
  the public key bytes, unknown `kid`, wrong key, replayed `jti`, and a `jti` store error are
  each refused; a key added to the directory is accepted after reload. **Watch the replay test
  fail before the `NX` check exists.**
- `ws`: a `?token=` query is refused; a disallowed `Origin` is refused before upgrade; no `start`
  within 5 s closes 4408; a 7 000-byte audio payload closes 4413; an unknown JSON field closes
  4400.
- `slots`: capacity N admits N and returns `Busy` for N+1 with no queue; a slot is freed on
  drop; an idle slot is swept after `max_session_idle_ms`; a busy session receives `busy` then
  close 1013.
- `ring`: wrap-around keeps sample indexes and arrival stamps; a reader that fell behind reads
  the coalesced span; beyond capacity `oldest()` advances and the gap is reported.
- `session`: with the event channel full, `partial`s are dropped oldest-first and no `final` is
  lost; a stalled reader for 10 s closes 4408; `max_s` ends the session `max_duration`; a
  `live_control` revocation closes 4004.
- Schema snapshot: `live_schema --check` fails when a field is added without regenerating
  (watched), and a fixture of every message round-trips.

Python (`backend/tests/unit/`):

- `test_live_token.py`: claims of §3.3 present; `exp − iat ≤ 60`; verify-for-control accepts an
  expired token for an `open` session and refuses one for an `ended` session or another engine.
- `test_live_session_api.py`: a service token gets 403 (**red first**); the legal gate and the
  per-user cap answer 403 and 409; no free slot answers 503 with `Retry-After`; an engine the
  catalog does not offer answers 422; `vp` is false when `voiceprints_allowed` says no.
- `test_live_recovery_exclusion.py`: a `PROCESSING` live file with an open session is not picked
  by stuck-file recovery (**red first** on the current query).
- `test_nginx_live_route.py` (static, in the style of `test_nginx_websocket_origin_headers.py`):
  the live location exists in every nginx file, forwards `Origin`, and uses a variable upstream.
- Shell: `scripts/lib/live_keys.sh` is idempotent and prints the same `kid` twice (bats or the
  repo's existing shell-test style).

**Pending wave run:** migration up/down; query-plan tests for the sweeper and cap queries; a real
socket through nginx in the dev stack; PKI overlay route.

### 4.5 Commands

```bash
cd .claude/worktrees/L4-A
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-A
(cd engine && cargo fmt --all -- --check && cargo clippy -p ot-engine-live -p ot-engine-server \
   -p ot-engine-config --all-targets -- -D warnings && cargo test -p ot-engine-live \
   -p ot-engine-config --locked && cargo run -p ot-engine-live --bin live_schema -- \
   --check proto/ot_engine/live/v1/live.schema.json)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_live_token.py \
  backend/tests/unit/test_live_session_api.py backend/tests/unit/test_live_recovery_exclusion.py \
  backend/tests/unit/test_nginx_live_route.py
TESTING=True /mnt/nvm/repos/transcribe-app/backend/venv/bin/python scripts/generate-openapi.py --check
scripts/safe-precommit.sh run --files <every touched path>
```

### 4.6 Commits

1. `feat(engine): add the live wire protocol and its schema`
2. `feat(engine): verify live tokens and burn each one once`
3. `feat(engine): add sequence slots and the live session loop`
4. `feat(engine): serve the live WebSocket route`
5. `feat(live): add live session tables`
6. `feat(live): mint live session tokens behind the legal and privacy gates`
7. `fix(recovery): leave open live sessions to the live sweeper`
8. `feat(deploy): generate the live token key and route the live socket`

### 4.7 Acceptance, and the metric it moves

- Every test above green after being seen red; hooks clean; schema and OpenAPI drift checks green.
- **Metric:** `ot_engine_live_session_start_seconds{phase="verify"|"slot"}` and
  `ot_engine_live_ingress_seconds` exist and are fed. Measured in M4 rows T1 and T2 (§17): warm
  session start p50 ≤ 50 ms / p95 ≤ 200 ms; ingress p50 ≤ 20 ms / p95 ≤ 50 ms on the LAN.

---

## 5. L4-I: model licence acceptance at setup (D15)

**Agent:** sonnet / medium. **Worktree:** `.claude/worktrees/L4-I`. **Branch:** `v080/L4-I-<slug>`.

### 5.1 Why

D15: the NVIDIA Open Model License is accepted in the **setup or model-download step**, and the
acceptance is recorded (who, when, model, licence version). Without a record for the current
licence version the model is not offered and the engine refuses to load it (MP §6.3, G4).

### 5.2 Read first

- MP §6.3, §11 (D3, D15), R9; RC §6.
- The model card and licence file of the streaming model in the catalog (L2-L's entry), and
  NVIDIA's Open Model License page. Record the licence line and URL in the catalog entry.
- `scripts/download-models.sh`, `scripts/model_download/` (all modules), `setup-opentranscribe.sh`
  (model step), `backend/app/api/endpoints/local_models.py`,
  `backend/app/services/local_models/`, `backend/app/api/endpoints/first_run_wizard.py`,
  `backend/app/core/local_asr_catalog.py` and its generator for `engine/config/models.gen.json`
  (after L2-H and L2-L), `backend/app/startup/`,
  `backend/alembic/CLAUDE.md`, the audit-event writer used by other admin actions.
- Python docs: `fcntl.flock` (append under a lock), `json` lines.

### 5.3 Files and types

- **Catalog data** (`backend/app/core/local_asr_catalog.py`): for each model whose `licence`
  has `acceptance_required = true`, add `text_path` and `text_sha256` to its `licence` object.
  The generated manifest (`ot-engine-models/v1`, `deny_unknown_fields`) gains `text_sha256` in
  the same commit, through L2-H's generator, with its fixture and schema test. The licence text is vendored at
  `scripts/model_download/licences/<licence-id>.txt`; its SHA-256 **is** the licence version.
- **Record format** `<models volume>/licences/acceptances.jsonl`, one line per acceptance:

  ```json
  {"schema":"ot-licence-acceptance/v1","model_id":"…","licence_id":"nvidia-open-model-license",
   "licence_sha256":"…","accepted_at":"2026-12-05T10:00:00Z",
   "accepted_by":{"kind":"os_user|app_user","os_user":"…","host":"…","user_uuid":null},
   "method":"setup_script|download_script|flag|first_run_ui|admin_ui","tool_version":"0.8.0"}
  ```

- `scripts/model_download/licence.py`: `show_and_accept(entry, *, interactive, accept_flag)`,
  `append_acceptance(path, record)` (flock, fsync), `has_current_acceptance(path, model_id,
  sha256)`. Interactive: page the text, require the typed word `accept`. Non-interactive: only
  `--accept-licence <licence-id>@<first 12 hex of the sha256>`; nothing is ever implied. Before
  downloading, compare the upstream repository's licence file hash with the vendored hash and
  **refuse on a difference** (the operator cannot accept text we have not reviewed).
- `scripts/download-models.sh`, `setup-opentranscribe.sh`: call it for every selected model that
  has a `licence` entry; restricted models stay unselected by default.
- `backend/alembic/versions/v<N>_add_model_licence_acceptance.py`: `model_licence_acceptance`
  (`id` int PK, `uuid`, `model_id`, `licence_id`, `licence_sha256`, `accepted_at`,
  `accepted_by_kind`, `accepted_by_user_id` FK null, `accepted_by_os_user`, `accepted_by_host`,
  `method`, `line_sha256` unique, `created_at`; index `(model_id, licence_sha256)`).
- `backend/app/services/local_models/licence_acceptance.py` (service),
  `licence_acceptance_queries.py` (SQL), `backend/app/startup/` import step: read the file,
  insert unseen lines (idempotent on `line_sha256`), write one audit event per new row.
- `backend/app/api/endpoints/local_models.py`: `GET` returns `licence` and `licence_accepted` per
  model; `POST /api/local-models/licence-acceptances` (admin) appends to the file, then imports;
  the download route refuses a model whose current licence is not accepted.
- `engine/crates/ot-engine-config/src/licence.rs`: `AcceptanceLog::load(path)`,
  `is_accepted(model_id, licence_sha256) -> bool`. The engine compares the acceptance with
  `licence.text_sha256` of the model's entry in `models.gen.json`.
- UI: the first-run wizard and the model settings show the licence text and an accept action
  (strings in 12 locales). The engine selector strings are L4-F's.

### 5.4 Tests (red first)

- `backend/tests/unit/test_model_licence_acceptance.py`: no acceptance → the model is not offered
  and its download is refused (**red first**); an acceptance for an old hash does not count
  (**red first**: change the vendored text in the test); importing the same file twice inserts
  nothing the second time; a malformed line is skipped and reported, not fatal; the API append
  and the script append produce byte-compatible lines.
- `test_download_models_licence.py`: non-interactive without the flag exits non-zero and writes
  nothing; with a wrong hash prefix it exits non-zero; an upstream hash mismatch refuses.
- Rust `licence.rs`: accepted, not accepted, stale hash, missing file (= not accepted), corrupt
  line ignored.
- vitest for the accept dialog; `npm run check:i18n`.

**Pending wave run:** migration up/down; a fresh `--fresh` stack shows the model as unavailable,
then available after `scripts/download-models.sh` with acceptance.

### 5.5 Commands and commits

```bash
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v \
  backend/tests/unit/test_model_licence_acceptance.py backend/tests/unit/test_download_models_licence.py
(cd engine && cargo test -p ot-engine-config --locked licence)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(models): record licence acceptance in the model download step`
2. `feat(models): import licence acceptances and gate the catalog on them`
3. `feat(engine): read licence acceptances before loading a gated model`
4. `feat(frontend): show and accept a model licence in setup`

### 5.6 Acceptance, and the metric it moves

- G4 row: "without an acceptance record for the current NVIDIA licence version the streaming
  model is neither offered nor loadable" is proven by the unit tests here and one wave test.
- **Metric:** none on latency. Measured as a boolean gate row (§17 X3).

---

## 6. L4-J: live load harness with simulated streams

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-J`. **Branch:** `v080/L4-J-<slug>`.

### 6.1 Why

G4 is "32 concurrent live streams replayed from AMI audio in real time while batch runs".
MP §6.1 says the load generator measures it, but MP §9 schedules that tool (L5-A) in Wave 5.
The live half is therefore built here (§19 DV-2); L5-A later adds the batch mixes, the soak and
the tuner to the same crate.

### 6.2 Read first

- MP §6.1, §8.2 (G4, G5), §9 (L5-A, L5-D); W0 §3.0 (hypothesis schema), §4 (gate runner), §8.
- W0 §5.2 and the `spike-stream` / `spike-redecode` real-time replay code under
  `tools/engine-spikes/` (or where Wave 1 moved it): **move and extend it; do not write a second
  replay loop.** The Wave 5 brief (`v080_opt_wave5_wave6_plan.md` §4) extends this crate.
- `tokio-tungstenite` docs (client, subprotocols, `Message::Binary`), tokio `time::interval`
  with `MissedTickBehavior::Burst` and why a paced sender must correct drift; `hdrhistogram`
  crate docs; `hound` (WAV reading); `clap` derive; tonic server (for the fake control service).
- `scripts/parity/` (the normaliser and word alignment L0-B wrote) and `scripts/parity_gate.py`
  (L0-C): reuse them, do not write a second normaliser or a second gate.
- `/mnt/nas/datasets/speech/MANIFEST.tsv`, `docs/benchmark-corpus/parity_ami_test16.json`.

### 6.3 Files and types

`engine/crates/ot-engine-bench/` (new crate; bins need no GPU):

- `src/schedule.rs`: `Plan::from_seed(seed, manifest, n_sessions, stagger_s)`: which audio each
  session plays, its start offset and its engine. 32 sessions = each AMI test-16 meeting twice,
  the second copy offset by 300 s. Deterministic for a seed.
- `src/pacer.rs`: real-time frame pacer (40 ms frames, drift-corrected against a monotonic
  clock; never sleeps to catch up; records `sent_at` per frame).
- `src/client.rs`: one simulated stream: handshake with the subprotocol token, `start`, `clock`
  exchange, paced audio, `stop`; writes every received event with its receive time.
- `src/mint.rs`: tokens from a local test key (`--mint local --key <pem>`) or from the real API
  (`--mint api --api-url … --cookie-jar …`).
- `src/fake_control.rs`: a tonic `LiveControl` server for engine-only runs: serves synthetic or
  file-provided centroids (`--profiles 100000 --seed`, `--enrol <dir>` with `index.json` and raw `f32` vectors), answers version
  checks, records checkpoints and `SessionEnded`, and publishes `voiceprint_changes` on request
  (`--upsert-at 60s:<uuid>`, `--delete-at 120s:<uuid>`) so sync and erasure latency can be
  measured.
- `src/fake_engine.rs` (bin `ot-live-fake-engine`): an axum server speaking protocol v1 from a
  script (`events.jsonl` with delays). Used by this crate's tests, by L4-F's manual checks and by
  the e2e smoke when no GPU is available. It is a test tool; nothing in `ot-engine-server`
  depends on it.
- `src/batch_load.rs`: submits ladder files through `Jobs.Submit` at a set concurrency and
  reports aggregate throughput, for the "while batch runs" condition. It is a saturator, not
  a benchmark: product-path batch numbers stay with `run_benchmark.py`.
- `src/report.rs`: `ot-live-run/v1` (JSONL: the plan, per-frame send times, per-event receive
  times, a scrape of the engine `/metrics` at start and end).
- Bin `ot-live-sim`: `run`, `plan --print`, `--help`.
- `docker-compose.live-bench.yml` and `./opentr.sh start dev --fresh <name> --with-live-bench`
  (§17.2 shape A): runs `fake_control` as a service of the fresh project, sets the engine's
  `live.control_url` and a test key directory, and publishes the engine's HTTP and gRPC ports
  on `127.0.0.1` with the fresh port offset. `opentr.sh` **refuses the flag without
  `--fresh`**, so a real stack can never be pointed at a fake control service.

Python (scoring, so the text rules stay in one place):

- `scripts/score_live_latency.py`: reads `ot-live-run/v1` plus the corpus references and writes
  `ot-live-latency/v1`:
  - from engine histograms: every server-side row of §3.8 (p50, p95, count);
  - from the event log: first-word and finalization latency against the harness send schedule
    (the end-to-end LAN row), speaker-label latency against the reference RTTM first onsets,
    relabel rate, `speaker_identity` precision at HIGH against the enrolment truth, erasure
    latency (delete published → last event naming that profile);
  - a check that **no committed word ever changed** (for each `utt`, the concatenation of
    `final` events is prefix-stable) and that `seq` is strictly increasing;
  - final-text hypotheses in `ot-parity-hyp/v1`, so `score_asr_parity.py` gives WER and word
    timing, and `score_diar_parity.py` gives online DER from the `turn` events.
- `scripts/parity_gate.py`: accept `--live-report <ot-live-latency/v1>` and check the `live.*`
  keys of `docs/benchmark-corpus/parity_thresholds.json`. Keys (provisional values = MP §6.1 and
  G4; re-decode values come from S6b):

  ```
  live.transport.ingress_ms            {p50: 20,  p95: 50}
  live.streaming.chunk_ms              {p50: 60,  p95: 150}
  live.streaming.first_word_ms         {p50: 400, p95: 700}
  live.streaming.eou_final_ms          {p50: 600, p95: 1200}
  live.redecode.<engine>.s<1|4|8>.first_word_ms / .final_ms   from S6b
  live.diar.label_ms                   {p50: 1000, p95: 2000}
  live.diar.relabels_per_speaker_10min {max: 1}
  live.diar.online_der                 {max: 0.35}
  live.vp.lookup_ms@100k               {p50: 0.2, p95: 1.0}
  live.vp.identity_ms                  {p50: 1500, p95: 3000}
  live.vp.sync_ms                      {p50: 1000, p95: 2000}
  live.vp.erasure_ms                   {max: 1000}
  live.vp.high_precision               {min: 0.95}
  live.session.start_warm_ms           {p50: 50, p95: 200}
  live.session.start_cold_100k_ms      {p95: 500}
  live.final.wer_delta_pp              {max: 2.0}     vs the batch Parakeet reference
  live.final.word_start_median_ms      {max: 80}      the Parakeet G2 bound
  live.committed_word_changes          {max: 0}
  live.batch.slice_over_cap            {max: 0}
  ```

### 6.4 Tests (red first)

- Pacer (virtual clock): 10 minutes of frames drift < 5 ms in total; a 300 ms stall is followed
  by on-schedule frames, not a burst beyond the documented catch-up. Watch the drift test fail
  with a naive `sleep(40 ms)` loop first.
- Plan: the same seed gives the same plan; two seeds differ; 32 sessions cover every meeting
  twice.
- End to end against `ot-live-fake-engine` on localhost: a script that emits each `partial`
  250 ms after its audio gives a measured first-word p50 of 250 ms ± 15 ms; the same run scored
  with a threshold of 200 ms makes `parity_gate.py --live-report` exit 1 (**the planted
  regression, watched red**), and with 300 ms exit 0.
- Scorer: a log in which a `final` word is later changed is reported and fails the gate; a
  profile matched 1.5 s after its `delete` fails `live.vp.erasure_ms`.
- `fake_control`: serves exactly N rows across chunks of ≤ 2 000; `--delete-at` publishes once.
- `backend/tests/unit/test_opentr_fresh_aux_isolation.py`: `--with-live-bench` is isolated to
  the fresh project, and is refused without `--fresh` (**red first**).

**Pending wave run:** every M4 row.

### 6.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-J
(cd engine && cargo clippy -p ot-engine-bench --all-targets -- -D warnings \
   && cargo test -p ot-engine-bench --locked && cargo run -p ot-engine-bench --bin ot-live-sim -- --help)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_score_live_latency.py \
  backend/tests/unit/test_parity_gate.py
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(bench): add a paced live stream simulator`
2. `feat(bench): add a scripted fake engine and control service for tests`
3. `feat(bench): score live latency from a run log`
4. `feat(parity): gate live latency thresholds`

### 6.6 Acceptance, and the metric it moves

The harness is the measuring instrument for every G4 number; it moves none itself. It is
accepted when the planted-regression test is red then green and `ot-live-sim plan --print` is
deterministic.

---

## 7. L4-B1: live ASR on the NVIDIA streaming model

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-B1`. **Branch:** `v080/L4-B1-<slug>`.

### 7.1 Why

The streaming model is the lowest-latency live engine and the only one that reaches 32 streams
on the 3080 Ti (MP §6.1, §6.3; R §9.1: 64 streams at p99 9.1 ms per 160 ms chunk on a 5090). It
is stateful: each stream keeps encoder caches and decoder state on the device (about 15 MB), so
it is served the way Triton serves a stateful model with the **Direct** strategy: one slot per
sequence for its lifetime, one batched call over the ready slots per tick.

### 7.2 Read first

- MP §3.3 (residency row for the streaming model), §3.7, §3.11.3, §6.1–6.3; R §9.1, §9.4, §9.5.
- The Triton pages listed in §4.2 (Direct strategy, control inputs, implicit state).
- scriptrs README and source for the pinned version: `StreamingModel`, `Stream` (`push`,
  `process(&mut [&mut Stream])`, `transcript()`), `max_streams`, `max_batch`, chunk sizes and
  lookahead, precision modes, the `stream_bench` example. Confirm what `process` does with a
  stream that has more than one chunk pending.
- The model cards of Nemotron Speech Streaming EN 0.6B and Nemotron 3.5 ASR Streaming (languages,
  licence line, chunk sizes).
- `ot-engine-asr/src/parakeet/` token → word assembly and calibration (L2-A): reuse it.
- `ot-engine-gpu` model registry and governor (L2-C); `ot-engine-config/src/licence.rs` (L4-I).
- W0 §8.4 row S6 and its result file `docs/benchmark-results/v080/spikes/S6.md`.

### 7.3 Files and types

`engine/crates/ot-engine-live/src/asr/streaming.rs`:

- `StreamingEngine` (implements `LiveAsr`): holds the one `StreamingModel` through L2-C's
  registry (lazy load on the first session that selects it, evicted after `live.idle_evict_s`
  with no session; never evicted while a slot is bound). `open` checks, in order: the licence
  acceptance (`LiveError::LicenceNotAccepted` → `error{code:"licence_not_accepted"}`), the
  session language against the model's set, a VRAM lease for the per-stream state, then creates
  the `Stream` and binds it to the `SlotLease`.
- `Ticker`: one OS thread. Every `chunk_ms`: collect the slots whose ring holds a full chunk
  (READY), push the audio, call `process` once for all of them, then run up to
  `catchup_max_chunks_per_tick − 1` extra rounds containing **only** lagging slots, so a slow
  session catches up without delaying the others. Each tick is submitted as one unit at
  `Class::Live` through L2-C's lease so the control loop (L4-D) can see and time it.
- `StreamWords`: turns new tokens into words with L2-A's assembly; a word is complete when the
  next word-start token arrives or at an endpoint. Complete words are emitted as `final` at once
  (a greedy transducer does not revise them). The trailing incomplete word and the lookahead
  tail are the `partial`. Endpoint = `live.streaming.endpoint_silence_ms` of VAD silence (the
  engine VAD module both batch families use); it flushes the last word with `eou: true`.
- Word times: token times + chunk offset → session timeline + the model's bias constant from
  the model manifest (`timing_offset_ms`, the same field batch models use; measured in M4 row
  T0, not guessed).
- Metrics: `ot_engine_live_chunk_latency_seconds{engine="nvidia_streaming"}`,
  `ot_engine_live_word_latency_seconds`, `ot_engine_live_eou_latency_seconds`.
- One line in `ot-engine-server/src/live.rs` to register the engine; catalog languages added to
  the `auto` table in `asr/mod.rs`.

### 7.4 Tests (red first)

With a fake `StreamingBackend` (the trait this lane puts around scriptrs) and recorded token
fixtures (`engine/crates/ot-engine-live/tests/fixtures/streaming_tokens/*.json`, a few KB each):

- Load refused without a current acceptance (**red first**); accepted with one.
- One `process` call per tick for N ready slots (call-count assertion); a slot with no full
  chunk is not in the batch.
- A session three chunks behind catches up within two ticks while an on-time session's chunk
  latency is unchanged.
- Words: fixtures with word pieces, punctuation and a mid-word chunk boundary produce the same
  words as L2-A's batch assembly on the same tokens; a `final` word never appears in a later
  `partial`; the endpoint flush emits `eou`.
- The slot's `Stream` is dropped, and its VRAM lease released, on stop, idle and error.
- A language outside the model's set returns `LiveError::LanguageNotCovered` (so `auto` falls
  through to re-decode).

**Pending wave run:** M4 rows T0, T3, T4 (§17).

### 7.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-B1
(cd engine && cargo clippy -p ot-engine-live --all-targets -- -D warnings \
   && cargo test -p ot-engine-live --locked asr::streaming)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): serve live streams on the streaming model in sequence slots`
2. `feat(engine): emit timed words from streaming tokens`
3. `feat(engine): refuse the streaming model without a licence acceptance`

### 7.6 Acceptance, and the metric it moves

- **Metrics moved:** chunk latency p50 ≤ 60 / p95 ≤ 150 ms; first word p50 ≤ 400 / p95 ≤ 700 ms;
  end-of-utterance final p50 ≤ 600 ms / p95 ≤ 1.2 s; all at 32 streams under batch load.
- **Measured by:** the engine histograms of §3.8 and the harness, M4 rows T3 and T4. Final WER
  within +2 pp of the batch Parakeet reference and word timing within the Parakeet G2 bound,
  scored by `score_asr_parity.py` on the harness hypotheses.

---

## 8. L4-B2: live ASR by re-decoding the batch weights (Parakeet, Whisper)

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-B2`. **Branch:** `v080/L4-B2-<slug>`.

### 8.1 Why

D15: live must work out of the box with the open models, and in Whisper's languages. Both
engines re-decode a trailing window of audio on the **batch** weights at live priority and commit
only what two consecutive hypotheses agree on.

### 8.2 Read first

- MP §3.5, §3.11.3 (Oldest row), §6.3, R20, R21; CR §7.3, §7.4, §7.8; RC §2.2, §2.3.
- **Macháček, Dabre and Bojar, "Turning Whisper into Real-Time Transcription System",
  IJCNLP-AACL 2023 System Demonstrations, arXiv:2307.14743** (read 2026-12-05), §3:
  - LocalAgreement (Liu et al., Interspeech 2020; used by CUNI-KIT at IWSLT 2022, Polák et al.)
    "outputs the longest common prefix of the model on n consecutive source chunks"; n = 2 "was
    the most effective policy".
  - Update loop and `MinChunkSize`; the audio buffer is reprocessed from its start at every
    update; "Changes to the transcription in the confirmed portion are disregarded".
  - Skipping the confirmed part: words within 1 s of the last confirmed word are compared by
    1- to 5-gram with the confirmed suffix.
  - Trimming: the buffer "is limited to around 30 seconds" and is cut at a confirmed sentence
    end.
  - Prompt: "the last 200 words from the confirmed output of previous audio buffers".
  - Reported latency: 3.3 s average for English on ESIC with large-v2 on an A40.
  Reference implementation: `ufal/whisper_streaming` (MIT). It is the algorithm reference; the
  code is ours.
- The Triton pages of §4.2: **Oldest** strategy (a dynamic batch with at most one request per
  sequence) and `max_queue_delay_microseconds`.
- `docs/benchmark-results/v080/spikes/S6b.md` and the `spike-redecode` source under
  `tools/engine-spikes/` (W0 §6.2): **this lane ports the commit rule S6b measured.** Any change
  to the rule is re-measured in M4 before it is gated.
- L2-A's adapter (how a window is submitted, slices, calibration), L2-B's window scheduler and
  `words.rs`, L2-C's `BatcherCore` classes, L2-K's `lid.rs`, the engine VAD module.

### 8.3 Files and types

`engine/crates/ot-engine-live/src/asr/`:

- `agreement.rs` (pure, no I/O): `Hypothesis { words: Vec<TimedWord> }` on the session timeline;
  `Committer` with `fn update(&mut self, hyp: Hypothesis, now: SessionTime) -> CommitDelta
  { newly_final: Vec<TimedWord>, tail: Vec<TimedWord> }` and `fn flush(&mut self) -> Vec<TimedWord>`.
  - Words before the committed boundary are skipped by time, with the paper's 1 s / n-gram
    overlap rule for the seam.
  - Agreement compares case-folded words with edge punctuation stripped; emitted text and times
    come from the newer hypothesis.
  - Optional `min_word_age_ms` guard ([CR §7.3] step 3), value from S6b (0 if S6b did not use it).
  - `flush` commits the whole previous hypothesis (endpoint or stop).
  - Invariant enforced by the type: committed words are append-only.
- `endpoint.rs`: `Endpointer` over the VAD: `speech_since(t)`, `endpoint_at()` after
  `live.redecode.endpoint_silence_ms` (600 ms).
- `redecode.rs`: `RedecodeEngine<F: FamilyDecoder>` (implements `LiveAsr`; one instance for
  Parakeet, one for Whisper). Per session every `hop_ms`, only if speech arrived since the last
  hop:
  1. window = from `max(utterance_start, committed_boundary − context_s)` to now, at most
     `window_max_s`. Over the cap, force-commit the previous hypothesis up to `now − cap / 2`
     and count it (`ot_engine_live_forced_commits_total{engine}`).
  2. submit **one** window at `Class::Live` with deadline `now + hop_ms`.
  3. on the result, `Committer::update` → `final` for `newly_final`, `partial` for the tail.
  4. at an endpoint: one last decode if audio arrived since the previous hop, then `flush`,
     `eou: true`, and reset the window.
  5. a window whose deadline passed before dispatch is dropped and counted
     (`partials_skipped`), **unless** an endpoint is pending: finals are delayed, never dropped
     ([CR §7.8]).
- `oldest.rs`: `OldestFormer`: forms the live batch for a family with **at most one window per
  session**, oldest deadline first, `max_queue_delay_us = 0`, up to the family's
  `live_open_max_batch`. For Parakeet it hands the batch to L2-A's submission path (the one S6b
  used); for Whisper to L2-B's window scheduler, where the cap is applied before dispatch.
- `FamilyDecoder` impls: `ParakeetDecoder` (no prompt) and `WhisperDecoder` (`initial_prompt` =
  the last `prompt_words` committed words that precede the window; word times through
  `words.rs`). Both apply the batch family's bias constants: same weights, same calibration.
- `asr/mod.rs` `resolve_auto(lang, installed, accepted) -> (LiveEngineKind, reason)`:

  | Session language | Streaming installed, accepted, covers it | Result |
  |---|---|---|
  | explicit | yes | `nvidia_streaming` |
  | explicit, in Parakeet v3's set | no | `parakeet` |
  | explicit, other | no | `whisper` |
  | `auto` | any | `whisper`; LID runs once on the first ≥ 3 s of speech (L2-K) and the language is locked for the session (§19 DV-10) |
  | no engine installed covers it | — | none: `degraded{what:"no_engine_for_language"}`, diarization and speaker ID still run |

  An explicit engine choice that cannot serve the language is refused with
  `error{code:"engine_language"}`, never silently swapped.
- Capacity: `live.max_redecode_sessions.{parakeet,whisper}` slots in the L4-A `SlotTable`.

### 8.4 Tests (red first)

- **Property test (`proptest`) on `Committer`:** for any sequence of hypotheses (random
  insertions, deletions, substitutions and time jitter), the committed sequence after update
  n + 1 has the committed sequence after update n as a prefix, and no committed word's text or
  times change. Watch it fail on a deliberately naive "commit the newest hypothesis" version.
- Agreement fixtures taken from the paper's Figure 1 example ("…Mr. Brejc…" then "…Mr. Brake…"):
  only the common prefix is committed.
- Endpoint: 600 ms of silence commits the remainder once, with `eou`.
- Window cap: a 25 s utterance on Parakeet forces a commit and the window shrinks below the cap.
- `OldestFormer` (virtual clock): two windows of one session never share a batch; with 8
  sessions and cap 4, two batches form in deadline order; an expired non-endpoint window is
  dropped and counted, an endpoint window is not.
- `resolve_auto`: every row of the table; an explicit engine with an unsupported language errors.
- Whisper prompt: at most `prompt_words` words, taken only from committed text before the window.

**Pending wave run:** M4 rows T5–T7.

### 8.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-B2
(cd engine && cargo clippy -p ot-engine-live --all-targets -- -D warnings \
   && cargo test -p ot-engine-live --locked asr::agreement asr::endpoint asr::oldest asr::redecode)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): add the LocalAgreement-2 commit rule`
2. `feat(engine): batch live re-decode windows one per session`
3. `feat(engine): serve live sessions by re-decoding on Parakeet`
4. `feat(engine): serve live sessions by re-decoding on Whisper`
5. `feat(engine): resolve the automatic live engine`

### 8.6 Acceptance, and the metric it moves

- **Metrics moved:** `ot_engine_live_word_latency_seconds{engine="parakeet"|"whisper",kind}` at
  1, 4 and 8 sessions against the S6b values; `live.committed_word_changes = 0`.
- **Measured by:** M4 rows T5–T7. Indicative targets until S6b is in ([CR §7.4]): Parakeet first
  word p50 ≤ 400 ms / p95 ≤ 700 ms and finalization p50 ≤ 1.2 s / p95 ≤ 2.0 s; Whisper first
  word p50 ≤ 1.2 s / p95 ≤ 2.0 s and finalization p50 ≤ 3.5 s / p95 ≤ 5.0 s.

---

## 9. L4-C: online diarization with stable generic speaker numbers

**Agent:** opus / high. **Worktree:** `.claude/worktrees/L4-C`. **Branch:** `v080/L4-C-<slug>`.

### 9.1 Why

Live needs "who is speaking" within about a second and numbers that do not flicker (MP §6.4).
speakrs is file-based; its segmentation and embedding models are public, so the online loop is
ours, on the same weights and the same embedding space as batch and stored voiceprints.

### 9.2 Read first

- MP §6.4, §6.1 (rows c); CR §7.5; RC §2.7 (10 s window, consolidation, pins); R §9.3.
- Coria, Bredin, Ghannay and Rosset, "Overlap-aware low-latency online speaker diarization based
  on end-to-end local segmentation", ASRU 2021, and the `diart` repository (MIT): the algorithm
  (`tau_active`, `rho_update`, `delta_new`, cannot-link). Our code, their method.
- speakrs README, changelog and source for the pinned version: `SegmentationModel`
  (`window_samples()`, padding of short input), powerset decoding, `EmbeddingModel::embed_batch`,
  `MaskedEmbeddingInput`, the batch pipeline entry used for consolidation.
- `ot-engine-diar` (L1-E): the segmentation and embedding batchers; `ot-engine-assemble` (L2-D).
- An assignment-problem crate: read the docs of `pathfinding` (`kuhn_munkres`) and `lsap`, pick
  one, cite it. Do not hand-write the Hungarian algorithm.

### 9.3 Files and types

`engine/crates/ot-engine-live/src/diar/`:

- `online.rs`: `OnlineDiarizer` (implements `LiveDiarizer`). One OS thread, tick every
  `tick_ms`. For every session with new audio: take the trailing `window_s` (10 s; shorter input
  is padded by speakrs) from the ring; **one** segmentation batch across sessions at
  `Class::Live`; decode up to three local speakers with frame activity; for each local
  speaker with ≥ 0.5 s of non-overlapped speech, one masked embedding, **one** embedding batch
  across sessions.
- `cluster.rs` (pure): `SessionClusters { centroids, speech_s, pinned, first_heard }` and
  `fn step(&mut self, locals: &[LocalSpeaker]) -> Vec<Assignment>`:
  - cost = cosine distance local × global; constrained assignment (two locals of one window
    never map to the same global);
  - a local farther than `delta_new` from every centroid creates a **new** global speaker only
    once it has ≥ 1.0 s of speech;
  - a centroid is updated only from a local with enough clean speech (`rho_update`), as a
    running sum, so interjections cannot drag it.
- `labels.rs` (pure): numbers in order of first appearance, never reused; frame decisions
  aggregated over overlapping windows with a 1.0 s look-back → `turn` events (provisional, then
  confirmed); `speaker` on creation; words get their speaker by time overlap through
  `ot-engine-assemble` (no second assignment rule).
- `consolidate.rs`: every `consolidate_every_s` (60 s) per session, run the speakrs **batch**
  pipeline over the trailing `consolidate_window_s` (600 s) of the session's `PcmSpool`, as a
  normal engine unit at `interactive` priority with the session's `fk` (it is not
  deadline-bound, and it obeys the live-open cap like any batch work). Map new clusters to
  existing numbers by Hungarian assignment on centroid cosine. A number changes
  (`speaker_relabel`) only when the assignment flips with margin ≥ `relabel_margin` in **two
  consecutive** consolidations. A **pinned** speaker is never relabelled and never merged away.
  An unmatched new cluster becomes the next new number.
- `mod.rs`: `DiarSession` wiring, `pin(speaker)`, and the session-end export of turns for the
  draft (§13).
- Each session writes its audio to a file-backed `PcmSpool` (L1-D) for consolidation; the spool
  is deleted at session end.
- Metrics: `ot_engine_live_speaker_label_seconds`, `ot_engine_live_relabels_total`,
  `ot_engine_live_diar_tick_seconds`.

### 9.4 Tests (red first)

With fake segmentation and embedding backends fed by a seeded generator in test code: scripted
speaker turns, local-speaker activity per 10 s window, and embeddings drawn around fixed
centroids with controlled noise. No GPU and no corpus audio is needed in the lane. (A replay of
real AMI audio is M4's job, rows T8 and T9.)

- Numbering: replaying a fixture twice gives the same numbers; numbers follow first speech; no
  number is reused after a speaker falls silent.
- Cannot-link: two simultaneous local speakers never receive the same number.
- New speaker: 0.6 s of an unseen voice creates no speaker; 1.2 s does.
- Relabel rule: a single flipped consolidation changes nothing; two consecutive flips with
  margin ≥ 0.1 emit exactly one `speaker_relabel` (**red first** against a one-flip rule).
- Pin: with the same two flips, a pinned speaker is not relabelled.
- Batching: N sessions produce one segmentation call and one embedding call per tick.
- A tick that overruns (fake backend delayed) skips the next tick instead of queueing it.

**Pending wave run:** M4 rows T8, T9 and the threshold sweep (`tau_active`, `rho_update`,
`delta_new` tuned on AMI **dev**, never on test-16; values committed to the profile).

### 9.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-C
(cd engine && cargo clippy -p ot-engine-live --all-targets -- -D warnings \
   && cargo test -p ot-engine-live --locked diar::)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): cluster live speakers incrementally`
2. `feat(engine): number live speakers by first appearance`
3. `feat(engine): batch live segmentation and embeddings across sessions`
4. `feat(engine): consolidate live speakers every minute`

### 9.6 Acceptance, and the metric it moves

- **Metrics moved:** speaker label p50 ≤ 1.0 s / p95 ≤ 2.0 s; ≤ 1 relabel per speaker per 10
  minutes after the first 60 s; online DER on AMI test-16 ≤ 35% at 1 s latency.
- **Measured by:** the engine histograms, and `score_diar_parity.py` on the harness `turn`
  events against the reference RTTM (collar 0.25, overlap included), M4 rows T8 and T9.

---

## 10. L4-G: GPU-resident voiceprint index and matcher

**Agent:** opus / high. **Worktree:** `.claude/worktrees/L4-G`. **Branch:** `v080/L4-G-<slug>`.

### 10.1 Why

Live identification is one matrix product between the session's speaker centroids and the
profile centroids its owner may see (MP §6.5). Kept on the device next to the embeddings, the
lookup is far below one 10 ms segmentation frame and needs no host round trip per tick. The
index must never serve a stale or erased profile (R15, critical).

### 10.2 Read first

- MP §6.5, §6.1 (rows d), R15, §3.3 (eviction order); CR §7.6; RC §2.8, §2.9.
- cudakit guide and docs for the pinned version: `MatmulPlan` (cuBLAS GEMM), `DeviceTensor`
  upload and in-place row writes, stream and event ordering, the fp16 path.
- `ot-engine-gpu/src/topk.rs` (L1-G): the `cosine_topk` signature and its host reference.
- `docs/benchmark-results/v080/spikes/S10.md`: FP16 against FP32 storage, lookup latency at
  1k / 10k / 100k, the calibrated bands.
- L2-C governor: how a device allocation is leased and how eviction order is declared.
- `redis` crate pub/sub docs (subscription loss, reconnect, resubscribe).
- Root `CLAUDE.md`, "Cosine score conversion": the engine works in **raw cosine only**; no
  `(1 + cos) / 2` appears anywhere in `engine/`.

### 10.3 Files and types

`engine/crates/ot-engine-live/src/voiceprint/`:

- `index.rs`: `VoiceprintIndex { scope_key, scope_version, model_revision, rows: DeviceMatrix
  (fp16 or fp32 per S10, capacity grown by doubling), meta: Vec<RowMeta { profile_uuid, version,
  state: Live | Tombstone }>, by_uuid, free: Vec<u32> }`.
  - `load(chunks)`: refuses a chunk whose `embedding_model`, `model_revision` or `math` differs
    from the engine's own (`LiveError::ModelRevisionMismatch`); checks every vector is 256-d and
    L2-normalised within 1e-3.
  - `upsert(row)`: in place, reusing a free row.
  - `delete(uuid)`: sets the host state to `Tombstone` **first** (from that instant the row can
    never be returned), then zeroes the device row, then frees it. Compaction rebuilds the
    matrix when tombstones exceed 20%.
  - `lookup(queries: &[[f32; 256]]) -> Vec<Top2>`: one GEMM `Q · Pᵀ` plus `cosine_topk(k = 2)`;
    only k × 2 ids and scores return; any returned row whose host state is not `Live` is
    discarded on the host.
- `store.rs`: `IndexStore`: indexes keyed by `scope_key`, shared by sessions with the same key;
  device memory leased from the governor (`LeaseKind::Index`) and capped by
  `live.voiceprint.device_cap_mb`; LRU by
  last session use; **an index with an open session is never evicted**; a session that cannot
  get an index runs without identification (`voiceprints{state:"off"}`), it is not refused.
- `TopK` trait with two implementations: device (above) and host (L1-G's reference). The store
  picks the host one below `cpu_below_profiles`; that number is set from the M4 measurement, and
  is 0 (always device) until then.
- `sync.rs`: `IndexSync`: loads at session start (`GetProfileCentroids`, streamed) **in the
  background** (the session starts with `voiceprints:"loading"`); subscribes to
  `voiceprint_changes` and applies §3.6; re-validates each index at session start and every
  `revalidate_s`; on Redis subscription loss marks every index "unverified", pauses matching
  (`voiceprints{state:"paused"}`), re-validates on reconnect. A deleted profile that is on
  screen produces `speaker_identity_withdrawn{reason:"profile_deleted"}`.
- `matcher.rs` (pure): per session speaker, `IdState`. Input each tick: top-2 for that
  speaker's centroid, its clean speech seconds, the `LiveBands` Python sent, the token's `idp`.
  - Candidate when `s1 ≥ band` and `s1 − s2 ≥ margin` and evidence ≥ `min_evidence_s`.
  - Shown after `hold_ticks` (3) consecutive ticks with the same top profile.
  - Withdrawn when `s1 < band − hysteresis` for `hold_ticks` ticks, or the profile is deleted.
  - HIGH and `idp = name_unconfirmed` → `speaker_identity{unconfirmed:true}`; HIGH otherwise →
    `speaker_suggestion{band:"high"}`; MEDIUM → `speaker_suggestion{band:"medium"}`; below →
    nothing.
  - A pinned speaker gets no further events; a `pin` naming a profile outside the session's
    index is answered with a non-fatal `error{code:"pin_unknown_profile"}`.
- `mod.rs`: `VoiceprintMatcher` (implements `IdentityMatcher`): after each diarization tick,
  batches the changed centroids of all sessions per index into one `lookup`.
- Metrics: `ot_engine_live_voiceprint_lookup_seconds`, `_identity_seconds`, `_sync_seconds`,
  `_index_bytes`, `_profiles`.

### 10.4 Tests (red first)

On the host `TopK` and a fake device matrix (GPU parity is pending wave):

- Device path equals the host reference on random normalised data (ids equal, scores within
  1e-3 fp16 / 1e-5 fp32): written here, **run in the wave** on GPU 1.
- **A deleted row never matches (red first):** delete, then look up its own vector: it is not
  returned, including when the device write is delayed (fake device that applies writes late).
- Upsert reuses a freed row; compaction preserves every live row and its id.
- A set with another model revision is refused and the index is not created.
- Matcher: three consecutive ticks are needed to show; a dip below `band − hysteresis` for two
  ticks keeps the identity, three withdraws it; margin too small shows nothing.
- Band mapping honours `idp`: HIGH with `suggestion_only` is a suggestion, never an identity.
- LRU: with the cap reached, the least recently used index **without** a session is evicted;
  with every index in use the new session runs with `voiceprints:"off"`.
- Sync: a `delete` event is applied without any `LiveControl` call; an `upsert` answered
  `not_visible` removes the row; a lost subscription pauses matching until re-validation.

**Pending wave run:** M4 rows T10–T13 (lookup at 1k / 10k / 100k, who-is-talking, sync, erasure,
HIGH-band precision).

### 10.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-G
(cd engine && cargo clippy -p ot-engine-live --all-targets -- -D warnings \
   && cargo test -p ot-engine-live --locked voiceprint::)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): hold profile centroids in a device-resident index`
2. `feat(engine): match live speakers against the voiceprint index`
3. `feat(engine): keep voiceprint indexes in sync with profile changes`

### 10.6 Acceptance, and the metric it moves

- **Metrics moved:** lookup p50 ≤ 0.2 ms / p95 ≤ 1 ms at 100k profiles; who-is-talking
  p50 ≤ 1.5 s / p95 ≤ 3.0 s; profile sync p50 ≤ 1 s / p95 ≤ 2 s; erasure ≤ 1 s; precision
  ≥ 0.95 at HIGH on AMI cross-meeting enrolment (S10 protocol).
- **Measured by:** the engine histograms and the harness with `fake_control` (synthetic 100k
  set; AMI enrolment set; `--delete-at`), M4 rows T10–T13.

---

## 11. L4-H: profile sync and policy, Python side

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-H`. **Branch:** `v080/L4-H-<slug>`.

### 11.1 Why

Which profiles a user may be matched against is a privacy and tenancy decision. Python makes it
and the engine never does (MP §6.5, [RC §2.8]). The engine asks with the session token, and
Python derives the scope from the token, so a faulty engine cannot ask for another user's set.
Every profile change must reach every engine, and an erasure must purge within a second.

### 11.2 Read first

- MP §6.5, §4.1 (auth), R15; RC §2.8, §2.9; SEC §6.1, §6.2.
- gRPC Python docs: the server basics page (`grpc.server` with a bounded
  `futures.ThreadPoolExecutor` and `maximum_concurrent_rpcs`), server interceptors, response
  streaming, deadlines, graceful `stop(grace)`.
- OpenSearch docs: `search_after` paging with a sort tiebreaker, `_source` filtering.
- Redis docs: pub/sub delivery semantics (at most once).
- Code: `backend/app/services/permission_service.py:353` (`get_accessible_profile_ids`),
  `backend/app/services/privacy/{gates,policy,consent,purge_voiceprints}.py`,
  `backend/app/services/gdpr_voiceprint_erasure.py`,
  `backend/app/services/opensearch_service/profiles.py` (`store_profile_embedding`,
  `remove_profile_embedding`), `backend/app/services/profile_embedding_service.py`,
  `backend/app/services/speaker_matching/{thresholds,match_queries,match_handling}.py`,
  `backend/app/utils/cosine_space.py`, `backend/app/utils/websocket_notify.py` (the Redis
  publisher pattern), `backend/tests/unit/test_cosine_conversion_discipline.py` (the style of a
  discipline test), the Wave E migration writer (LE-B), the collection-share writers
  (`rg -n 'speaker_collection' backend/app/services`).

### 11.3 Files and types

- `backend/app/internal_rpc/` (new package):
  - `server.py`: builds the gRPC server on `0.0.0.0:8720` inside the container, bounded thread
    pool (default 8) and `maximum_concurrent_rpcs` (default 16), graceful stop;
    `python -m app.internal_rpc`.
  - `auth.py`: an interceptor for the internal secret (constant-time compare; the same secret
    file as the engine client), and `require_session(token, engine_id)` using
    `services/live/tokens.verify_live_token_for_control`.
  - `live_control.py`: the servicer. Thin handlers: authenticate, open one DB session per call,
    call a service, map errors. This lane implements `Heartbeat`, `GetProfileCentroids` and
    `ValidateIndexVersion`. `Checkpoint` and `SessionEnded` are added by L4-E.
- `docker-compose.yml` (+ the overlays that list backend-like services): service `internal-rpc`,
  the backend image, no published port, healthcheck through the gRPC health service;
  `opentr.sh` service lists and `test_opentr_fresh_aux_isolation.py` updated;
  `[live] control_url` default in the engine profile.
- `backend/app/services/live/profile_scope.py`:
  - `scope_for(db, claims) -> ProfileScope | None`: `None` when voiceprints are not allowed for
    the session's file (`voiceprints_allowed(file_id)`), else `{scope_key, profile_ids}` from
    `get_accessible_profile_ids` with the session owner's organisation, minus profiles whose
    `voice_state` is not `ok`. Declined-consent files contribute no vector (verify this against
    LE-B's scope rule, and pin it with the test below).
  - `scope_version(db, scope) -> bytes`: one aggregate query over the profile rows (count, max
    of the update stamp, and an order-independent hash of `(uuid, version)`); index and
    query-plan test.
  - `iter_centroids(scope, only=None)`: reads profile vectors from the `speakers` alias by
    `search_after`, `_source` limited to the vector and uuid, 1 000 ids per query, yields
    chunks of ≤ 2 000 rows as `f32` little-endian bytes. No `OFFSET`, no query per row.
- `backend/app/services/live/voiceprint_events.py`: `publish_voiceprint_change(op, profile, …)`
  and `publish_scope_changed(owner, org)`. Published **after** the DB commit and the OpenSearch
  write have succeeded.
  - `upsert` / `delete` are published from inside the two choke-point writers in
    `opensearch_service/profiles.py`, so every caller (create, update, centroid rebuild, delete,
    GDPR erasure, the Wave E migration) publishes by construction.
  - `scope_changed` is published by the collection share / unshare services, the consent and
    privacy-policy writers, and organisation membership removal.
- `backend/app/services/live/policy.py`:
  - `identity_display(db, user, org) -> "name_unconfirmed" | "suggestion_only"`:
    `name_unconfirmed` exactly when the batch matcher would auto-accept a HIGH match for this
    scope today (voiceprint matching allowed by `privacy/policy.py`, and no setting that turns
    auto-accept off), and `live.identity_display` is `follow_batch`. The setting can only
    weaken it (D17: never stronger than batch).
  - `live_bands() -> LiveBands`: from `speaker_matching/thresholds.py` plus the S10 offsets,
    which live in `core/constants.py` as `LIVE_SPEAKER_BAND_*`. One home for thresholds; the
    engine has none of its own.
  - `captions_mode(db, user, org) -> "live" | "after_session"` (§19 DV-9).
- `backend/app/core/constants.py`, `SystemSettings` registration for the keys of §3.9.

### 11.4 Tests (red first)

- `test_live_control_auth.py`: no secret → `UNAUTHENTICATED`; a valid secret with no token, a
  token of another engine, a token whose session is `ended`, and **a token of another user
  asking for the first user's scope** are each refused or return only the token owner's scope
  (**red first**: write the handler taking a scope parameter, watch the test fail, then derive
  the scope from the token).
- `test_live_profile_scope.py`: own profiles and profiles shared through a collection are in;
  another organisation's are out; a profile in `needs_sample` is out; a session whose file fails
  `voiceprints_allowed` gets no scope at all; a profile whose only member speakers come from
  declined-consent files is out.
- `test_voiceprint_change_publishers.py` (**the enumerating test**): an AST scan of
  `backend/app` finds every write to profile documents of the speakers index and fails unless it
  is inside one of the two choke-point writers; a second scan lists every function that mutates
  the share, consent, policy and membership models and fails when one is not in the reviewed
  list of `scope_changed` publishers. Watch it fail by adding a throwaway direct write.
- `test_voiceprint_erasure_event.py`: GDPR voiceprint erasure and profile delete each publish
  exactly one `delete`, after the store write, with a `published_unix_us`.
- `test_live_identity_policy.py`: `follow_batch` + matching allowed → `name_unconfirmed`;
  `suggestion_only` setting → `suggestion_only`; matching disabled at any policy layer →
  `vp = false` (no index at all).
- `test_live_bands.py`: the bands are raw cosine and equal the constants; no `(1 + cos) / 2`
  value leaves Python (`test_cosine_conversion_discipline.py` stays green).

**Pending wave run:** `scope_version` query plan; centroid streaming rate against real
`speakers_v5` (rows per second at 1k / 10k / 100k synthetic profiles, feeding §19 DV-8); the
e2e erasure test (delete a profile during a live session in the dev stack → withdrawn ≤ 1 s).

### 11.5 Commands and commits

```bash
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_live_control_auth.py \
  backend/tests/unit/test_live_profile_scope.py backend/tests/unit/test_voiceprint_change_publishers.py \
  backend/tests/unit/test_voiceprint_erasure_event.py backend/tests/unit/test_live_identity_policy.py \
  backend/tests/unit/test_live_bands.py backend/tests/unit/test_cosine_conversion_discipline.py \
  backend/tests/unit/test_opentr_fresh_aux_isolation.py
python3 scripts/audit-tests.py backend/tests
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(live): serve the internal live control service`
2. `feat(live): derive a session's voiceprint scope from its token`
3. `feat(speakers): publish every profile vector change`
4. `feat(live): decide how a live voice match is shown`

### 11.6 Acceptance, and the metric it moves

- **Metrics moved:** profile sync and erasure latency (the Python half: publish happens in the
  same request as the write); cold index load time (rows per second).
- **Measured by:** `ot_engine_live_voiceprint_sync_seconds` from `published_unix_us`, and the
  wave's streaming-rate test. M4 rows T12, T13 and T1b.

---

## 12. L4-D: priority control loop (live over batch on shared weights)

**Agent:** opus / high. **Worktree:** `.claude/worktrees/L4-D`. **Branch:** `v080/L4-D-<slug>`.

### 12.1 Why

Live and batch share one card and one copy of each model. Upstream crates run their own loops
and a CTranslate2 `generate` cannot be shortened once started (MP §3.5, R6, R20). Batch must
therefore be bounded **before** dispatch while a session is open, and shrunk further when live
latency slips.

### 12.2 Read first

- MP §3.5 (the three escalation steps), §3.11.3 (rate limiter and dynamic batcher rows),
  §3.11.4 (`live_open_max_batch`, `open_cap_launch_ms`); CR §5.3; RC §2.3.
- Triton `docs/user_guide/batcher.md` § "Dynamic Batcher" (priority levels, queue policy) and
  `rate_limiter.md`: the reference for priority by class and resource leases.
- `docs/benchmark-results/v080/spikes/S6.md` (the largest batch class that holds live p95 ≤
  150 ms, per engine) and `S5.md` (whether cudakit exposes stream priorities).
- L2-C: `ModelRunner`'s `gate.live_open()` (this lane supplies it), the `BatcherCore` knobs that
  can change at run time, the governor's lease API; L2-A (scriptrs `SchedulerConfig`,
  `decoder_rows`, batch class, slices); L2-B (Whisper batch class set before dispatch).
- `hdrhistogram` docs (a sliding-window p95 needs interval histograms; do not hand-roll
  quantiles).
- TCP congestion avoidance (RFC 5681 §3.1) for the additive-increase / multiplicative-decrease
  rule the loop borrows.

### 12.3 Files and types

`engine/crates/ot-engine-gpu/src/sched.rs`:

- `LiveOpenCap`: while `live_sessions > 0`, every batch model runs at its `live_open_max_batch`
  (and scriptrs at the matching `frames_per_batch`), so one launch group stays within
  `live.open_cap_launch_ms`. It is the implementation of L2-C's `gate.live_open()`: true while
  the live session count is above zero. The count arrives on a watch channel that
  `ot-engine-server` feeds from L4-A's `SlotTable`, so `ot-engine-gpu` never depends on
  `ot-engine-live` (the Wave 1 layering test). For the Whisper bridge the cap is applied when a
  batch is formed, before `generate`. It is removed when the last session ends.
- `Aimd` (pure): input is the p95 of `ot_engine_live_chunk_latency_seconds` (and of the
  re-decode word latency for those engines) over a sliding 2 s window; `budget_ms` per engine.
  On a breach: batch concurrency × 0.5 (scriptrs `decoder_rows` and batch class, the Whisper
  batch class, speakrs files in flight), floor 1. After `recover_windows` healthy windows: + 1
  step, up to the live-open cap. Every change is counted
  (`ot_engine_sched_adjust_total{model,direction}`) and exported
  (`ot_engine_sched_batch_cap{model}`).
- `ControlLoop`: a timer task that reads the histograms and applies `Aimd` output through the
  runners' and adapters' cap setters. It holds no GPU handle.
- Overload order, stated once and tested: (1) batch shrinks; (2) re-decode partial hops are
  skipped (L4-B2's deadline rule); (3) finals are delayed; live audio is never dropped from the
  archive.
- Optional: CUDA stream priority for the live runners, only if `S5.md` says cudakit exposes it.

### 12.4 Conditional scope (decided at G0 by S6, not here)

If the S6 row says the cap and loop cannot hold the budget with unmodified crates, this lane also
builds the gate of [CR §5.3] on the upstream step hook (L1-I items 3–4, carried in the L1-J fork
under D6a): every launch group passes one gate that live quanta pre-empt. Otherwise no gate is
built (MP §3.5).

### 12.5 Tests (red first)

Simulation with a virtual clock and fake batchers:

- With a session open, **no dispatched batch unit exceeds the cap** (property test over random
  arrival patterns); when the last session ends the cap is lifted.
- Injected live latency above budget halves the batch cap within one window; it recovers one
  step at a time and never above the live-open cap (**red first** against a loop with no floor
  and no ceiling).
- A Whisper batch already dispatched is not touched; the next one is formed at the new cap.
- The loop's own period is bounded: a slow histogram read does not stack timer ticks.

**Pending wave run:** M4 rows T14, T15: with 32 streams and saturated batch, live p95 holds and
`ot_engine_batch_slice_seconds` never exceeds the cap; batch throughput against solo is recorded
(G5 gates ≥ 50%).

### 12.6 Commands, commits, acceptance

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-D
(cd engine && cargo clippy -p ot-engine-gpu --all-targets -- -D warnings \
   && cargo test -p ot-engine-gpu --locked sched::)
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): cap batch launch groups while a live session is open`
2. `feat(engine): shrink batch concurrency when live latency slips`

- **Metric moved:** every live p95 **under batch load** (the difference between M4's idle and
  loaded columns), and `live.batch.slice_over_cap = 0`.
- **Measured by:** M4 rows T14, T15, with the harness's `batch_load` running.

---

## 13. L4-E: session persistence and the handoff to batch

**Agent:** sonnet / medium. **Worktree:** `.claude/worktrees/L4-E`. **Branch:** `v080/L4-E-<slug>`.

### 13.1 Why

A live session must end as a normal file with a normal transcript, and a crash on either side
must not lose the recording (MP §6.6, [A §11.2] items 3, 4 and 6).

### 13.2 Read first

- MP §6.6, §4.1 (erasure), §3.4 (least-privilege write prefix); CR §7.1 steps 6–8; SEC §6.2.
- Amazon S3 User Guide, "Multipart upload limits" (5 MiB minimum part size except the last,
  10 000 parts) and the `UploadPart` API reference (**uploading a part with a part number that
  was already used overwrites that part**); MinIO's S3 compatibility notes for multipart.
- The object-store crate L1-D chose: its multipart API (`object_store::MultipartUpload` /
  `WriteMultipart`, or `aws-sdk-s3` `create_multipart_upload`, `upload_part`,
  `complete_multipart_upload`, `abort_multipart_upload`).
- boto3 docs for `complete_multipart_upload`, `list_parts`, `abort_multipart_upload` (boto3 is
  already a backend dependency; minio-py keeps these private).
- Celery docs: periodic tasks (`beat_schedule`), idempotent task design.
- Code: `backend/app/tasks/transcription/finalize.py:163` and `storage.py:20` (the save path),
  `backend/app/tasks/transcription/dispatch.py:249`, `backend/app/core/celery_beat.py`,
  `backend/app/services/erasure_receipt/` (`stores_external.py`, its `CLAUDE.md`),
  `backend/app/services/minio_service.py`, `backend/app/api/endpoints/speakers.py:294`, the
  reprocess path (`rg -n 'reprocess' backend/app/tasks backend/app/services`) for how verified
  speakers survive a re-run.

### 13.3 Files and types

**Engine**, `engine/crates/ot-engine-live/src/persist.rs` (`LiveArchive`, implements `Archive`):

- Object `live/<file_uuid>/audio.wav`, 16 kHz mono PCM16, written by multipart.
  - Part 1 = a 44-byte WAV header with the data length set to `0xFFFFFFFF` + audio, uploaded as
    soon as 5 MiB is buffered (about 160 s). Later parts every 5 MiB.
  - At `stop`: upload the last part, then **re-upload part 1** with the true lengths in the
    header (its audio bytes are kept in memory for this; ≤ 5 MiB per session), then complete.
  - If the engine dies, the parts already uploaded can still be completed by Python; the
    header then keeps the placeholder length, which the engine's decoder reads to end of file.
- A bounded buffer per session (2 parts); if the object store is slow, the archive applies
  backpressure to itself only and raises `degraded` after 30 s; the socket reader is never
  blocked for more than one frame.
- Every 30 s: `LiveControl.Checkpoint{seq, new final segments, archive{upload_id, parts}}`.
  Every 10 s: `Heartbeat`.
- At the end: `SessionEnded` with `tail_segments`, `object_key`, `bytes`, `sha256`,
  `archive_complete`, `pins`, `provenance` (live engine, model, engine version). Retried with
  backoff for up to `shutdown.drain_s`; the sweeper covers a miss.
- On SIGTERM the engine ends every session `engine_shutdown` inside the drain window.

**Python.**

- `backend/app/internal_rpc/live_control.py`: `Checkpoint` (insert
  `live_session_checkpoint`, idempotent on `(session, seq)`; store `archive`; touch the
  heartbeat) and `SessionEnded` (idempotent on the session; calls `finalise_session`).
- `backend/app/services/live/draft.py`:
  - `build_draft(db, session, tail) -> RawInferenceResult`-shaped dict from the checkpoints in
    `seq` order plus the tail; generic speakers become `SPEAKER_XX` in number order.
  - `finalise_session(db, session, ended)`: set the file's `storage_path`, size, duration and
    content type; save the draft **through the existing save path** (the function
    `_process_and_save_critical` calls; no second writer); mark the file's transcript as a live
    draft; delete the checkpoint rows; call `dispatch_transcription_pipeline`; state `ended`.
  - `carry_confirmed_identities(db, file_id)`: identities the user confirmed on the draft
    survive the batch replacement. Reuse the reprocess path's rule if it has one; otherwise map
    draft speakers to batch speakers by maximum time overlap and re-apply only
    **user-verified** links through `utils/speaker_identity_history.py`. Nothing the engine
    suggested is applied.
- `backend/app/services/live/archive_recovery.py`: `complete_or_abort(session)` with boto3 from
  the recorded `upload_id` and parts; `abort_all_for_file(file)` for erasure.
- `backend/app/tasks/live_sweeper.py` + a `beat_schedule` entry (every 60 s) + its route in
  `core/celery_routing.py`: sessions `open` with no heartbeat for `live.abandon_after_s`, and
  sessions `minted` for more than 5 minutes; cursor-paged on `(last_heartbeat_at, id)`; for
  each: complete or abort the archive, `finalise_session` with what the checkpoints hold (or
  delete the empty file row when there is no audio), state `abandoned` → `ended`.
- `backend/app/api/endpoints/live.py`: `POST /api/live/sessions/{uuid}/recover` → stores the
  browser backup as the file's object (the normal upload storage path), aborts or deletes the
  engine archive, dispatches the pipeline, state `recovered`.
- `backend/app/services/erasure_receipt/stores_external.py` (+ inventory): a store for live
  archives: completed `live/<file_uuid>/` objects and **incomplete multipart uploads**, purged
  by `abort_all_for_file` and object delete; a failure is PARTIAL (SEC §6.2).
- The frontend "draft, being refined" banner string is L4-F's.

### 13.4 Tests (red first)

- Rust `persist` (fake object store): no part below 5 MiB except the last (**red first** against
  a time-based flush); part 1 is uploaded twice and the second header carries the true length;
  a failed `SessionEnded` is retried and then left to the sweeper; a slow store never blocks
  the reader.
- `test_live_draft.py`: checkpoints out of order build the same draft; a duplicate `seq` is
  ignored; `SessionEnded` twice dispatches the pipeline once.
- `test_live_sweeper.py`: a session without a heartbeat is finalised from its checkpoints
  (**red first**: before the sweeper exists the row stays `open`); a `minted` session older
  than 5 minutes is closed and its empty file removed; a live session with a fresh heartbeat is
  untouched; the query has no `OFFSET`.
- `test_live_identity_carry.py`: a user-verified identity on the draft is present after the
  batch result replaces it; an unconfirmed live suggestion is not (**this is G4's "nothing
  written as a final label from live"**, at unit level).
- `test_live_erasure_store.py`: erasing a file with an open multipart upload aborts it and
  lists the store in the receipt; an abort failure yields PARTIAL.
- `test_task_routes_complete.py` updated for the sweeper task.

**Pending wave run:** the real-MinIO test that part-1 overwrite works and the completed object
decodes to the exact sample count; the e2e "final pass = batch result" test; sweeper against the
dev stack with a killed harness client.

### 13.5 Commands and commits

```bash
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L4-E
(cd engine && cargo test -p ot-engine-live --locked persist::)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_live_draft.py \
  backend/tests/unit/test_live_sweeper.py backend/tests/unit/test_live_identity_carry.py \
  backend/tests/unit/test_live_erasure_store.py backend/tests/unit/test_task_routes_complete.py
scripts/safe-precommit.sh run --files <touched paths>
```

1. `feat(engine): archive live audio by multipart upload`
2. `feat(engine): checkpoint live sessions and report their end`
3. `feat(live): save the live draft and hand the recording to batch`
4. `feat(live): sweep abandoned live sessions`
5. `feat(live): recover a session from the browser backup`
6. `feat(privacy): list and purge live archives in erasure`

### 13.6 Acceptance, and the metric it moves

- **Metric:** no latency row. G4 rows "final pass = batch result" and "nothing written as a
  final label from live", plus zero lost sessions in M4 (every session started by the harness
  ends as a file with a transcript). Measured by M4 rows X1, X2 and the e2e tests.

---

## 14. L4-F: frontend live view (12 locales)

**Agent:** sonnet / high. **Worktree:** `.claude/worktrees/L4-F`. **Branch:** `v080/L4-F-<slug>`.

### 14.1 Why

The current recorder (`frontend/src/stores/recording.ts`) starts `MediaRecorder` with no
timeslice and uploads one Blob at stop ([A §11.1]). Live needs PCM frames while speaking, a
transcript that distinguishes unstable from committed text, speaker chips, and the engine choice
D15 gives the user.

### 14.2 Read first

- MP §6.2, §6.3, §6.5 (what the user sees); CR §7.9; `frontend/CLAUDE.md` (aliases, thin
  frontend, dev vs prod, bundle budget, theming, i18n), `frontend/src/components/upload/CLAUDE.md`.
- MDN: `AudioWorklet`, `AudioWorkletProcessor` (128-frame render quantum),
  `AudioContext()` (`sampleRate` option), `MediaDevices.getUserMedia` (audio constraints),
  `MediaRecorder`, `WebSocket` (`bufferedAmount`, subprotocols, `binaryType`), `performance.now`.
- Vite docs for the pinned version: how a worklet module is referenced so it is hashed and
  served from the same origin (the CSP is `script-src 'self'`, `worker-src 'self' blob:`).
- `json-schema-to-typescript` README; the existing `generate:api-types` / `check:api-types`
  scripts in `frontend/package.json`.
- Code: `frontend/src/stores/recording.ts` and its tests, `MediaRecordPanel.svelte`,
  `frontend/src/lib/settings/recordingSettings.ts`, `UploadStepSpeakers.svelte` (the voiceprint
  consent control), the speaker chip and transcript components under
  `frontend/src/components/fileDetail/`, `$lib/i18n/slots`, `frontend/src/components/ui/`.

### 14.3 Files and types

- `frontend/src/lib/audio/micStream.ts`: the `getUserMedia` call, constraints and hardware
  release moved out of `recording.ts` so both recorders share them (no second copy);
  `recording.ts` uses it.
- `frontend/src/lib/live/`:
  - `generated/protocol.d.ts` from `live.schema.json`; scripts `generate:live-types` and
    `check:live-types`; a pre-commit hook beside the OpenAPI ones.
  - `capture.ts`: `LiveCapture`: `AudioContext({ sampleRate: 16000 })` so the browser resamples
    (§19 DV-12) → `pcmFramer` worklet → 40 ms frames (640 samples; five render quanta); a level
    value for the meter; a `MediaRecorder` on the **same** stream as the local backup. If the
    browser refuses a 16 kHz context for the device, fall back to a resampler in the worklet
    (choose a maintained library from the docs, or a windowed-sinc polyphase filter with its
    aliasing test below).
  - `pcmFramer.worklet.ts`: float → int16 with clipping, frame assembly, `first_sample_index`.
  - `wsClient.ts`: opens `ws_url` with `["ot-live.v1", "ot-live.token." + token]`, sends
    `start`, `clock`, frames with the 20-byte header; watches `bufferedAmount`; over 2 s it
    stops sending and reports `recording_only`; parses events with exhaustive type guards.
  - `transcriptModel.ts` (pure reducer): events → view model. Committed words are append-only;
    a `partial` replaces only the tail of its utterance; `turn` assigns speakers by overlap;
    `speaker_relabel`, `speaker_identity`, `speaker_suggestion` and
    `speaker_identity_withdrawn` update chips.
- `frontend/src/lib/api/live.ts`: typed client for §3.2 from the generated OpenAPI types.
- `frontend/src/stores/liveSession.ts`: session state machine (idle, requesting, connecting,
  live, recording_only, ending, refining, ended, error).
- `frontend/src/routes/live/+page.svelte` (route-scoped; nothing added to the root closure) and
  `frontend/src/components/live/`:
  `LiveSessionView.svelte`, `LiveEngineSelect.svelte` (Auto / NVIDIA streaming / Parakeet /
  Whisper, each with its latency class, languages and licence note; an engine that is not
  installed or not accepted is shown disabled with the reason and a link to model settings),
  `LiveTranscript.svelte` (unstable tail greyed, committed text normal, words clickable once the
  file exists), `LiveSpeakerChip.svelte` (generic number; name marked "unconfirmed"; suggestion
  with Confirm / Dismiss), `LiveStatusBar.svelte` (level meter, elapsed time, connection state,
  "recording only", "captions after the session", "no live engine for this language").
- Confirming an identity: `PUT /api/speakers/{uuid}` once the draft exists (the normal
  endpoint), then `pin` on the socket. Before the draft exists the choice is held in the store
  and applied when the draft is saved. Names are fetched by `profile_uuid` from the API.
- End of session: "Refining…" state, a link to the file page; on a lost socket, an offer to
  upload the backup (`/recover`).
- Entry points: a "Live transcription" action next to the recorder in the upload flow and in
  the navbar, hidden when `live.enabled` is false or `GET /api/live/engines` is empty.
- A recording notice and the per-session voiceprint consent control (the same component the
  upload flow uses).
- i18n: every string in all 12 locales, translated, with `ar` checked in RTL; plural forms per
  locale; sentences with a link or badge use `$lib/i18n/slots`.
- Light and dark parity; no new colour literal; type and weight rules of `frontend/CLAUDE.md`.

### 14.4 Tests (red first)

vitest (no network; a fake `WebSocket` class in `$testMocks`):

- `transcriptModel`: a committed word never changes when later partials disagree (**red first**
  against a reducer that replaces the whole utterance); relabel renames chips everywhere; a
  withdrawn identity disappears; a suggestion at HIGH with `identity_display =
  suggestion_only` never renders as a name.
- `wsClient`: the token goes in the subprotocol list and never in the URL; `bufferedAmount`
  above the limit switches to `recording_only` and stops sending; `busy` surfaces
  `retry_after_ms`; an unknown event type is reported, not thrown.
- `pcmFramer`: 128-sample quanta produce exact 640-sample frames with continuous
  `first_sample_index`; clipping at ± 1.0. Fallback resampler: a 48 kHz sweep keeps aliasing
  below −60 dB above 8 kHz.
- `LiveEngineSelect`: NVIDIA streaming is disabled without an acceptance and enabled with one;
  Whisper shows the higher-latency note.
- `micStream`: the existing `recording.hardwareRelease.test.ts` stays green after the move.
- `npm run check`, `npm run check:i18n`, `npm run test:audit`, `npm run build` (bundle budget).

A worktree has no `node_modules`: run `npm ci` in its `frontend/` once.

**Pending wave run:** the e2e smoke `backend/tests/e2e/test_live_session.py` (written in this
lane, gated by `RUN_LIVE_E2E=1`, Chromium with its fake-audio-capture flags, creates and deletes
its own file; read `backend/tests/e2e/CLAUDE.md` first); the browser check on the active display
(§16), light and dark, `en` and `ar`.

### 14.5 Commands and commits

```bash
cd .claude/worktrees/L4-F/frontend
npm run check:live-types && npm run check && npm run check:i18n && npm run test:audit
npm test -- src/lib/live src/components/live src/stores/liveSession.test.ts src/lib/audio
npm run build
cd .. && scripts/safe-precommit.sh run --files <touched paths>
```

1. `refactor(frontend): share the microphone stream helper`
2. `feat(frontend): generate live protocol types from the schema`
3. `feat(frontend): capture 16 kHz PCM frames with a local backup`
4. `feat(frontend): add the live session client and transcript model`
5. `feat(frontend): add the live transcription view`
6. `feat(i18n): translate the live view in 12 locales`

### 14.6 Acceptance, and the metric it moves

- **Metric moved:** the end-to-end row "speech → partial on screen" (client batching is 40 ms
  frames; the 100 ms budget of [CR §7.4] holds), and the transport row (frames leave within one
  frame period).
- **Measured by:** the browser check in the wave, with the engine's ingress histogram for that
  session and a screen recording of the transcript against the spoken audio; and vitest for the
  framing arithmetic. G4 row X4.

---

## 15. Merge order and shared files

The coordinator reviews each lane, merges with `--no-ff` into `release/v0.8.0`, and removes the
lane's worktree and cargo target in the same step. No test run per lane.

| # | Lane | Why here | Shared files it touches (later lanes rebase) |
|---|---|---|---|
| 1 | L4-A | everything depends on the crate, proto and tables | `engine.proto`, `ot-engine-server/src/live.rs`, `asr/mod.rs`, Alembic (first), `opentr.sh` (key step), nginx files, `core/constants.py`, `openapi.json` |
| 2 | L4-I | L4-B1 and L4-F read the acceptance | Alembic (second, renumber `down_revision`), `scripts/download-models.sh` and `scripts/model_download/` (after SE-C, MP §14.1), locale files (first UI merge) |
| 3 | L4-J | lets the coordinator smoke-test each later merge with the fake engine | `opentr.sh` (`--with-live-bench`), `test_opentr_fresh_aux_isolation.py`, `parity_gate.py`, `parity_thresholds.json` |
| 4 | L4-H | L4-E and L4-G's wave tests need the servicer | `docker-compose.yml`, `opentr.sh` (service list), `opensearch_service/profiles.py`, `core/constants.py` |
| 5 | L4-C | L4-G consumes its centroids | `live.rs` (one line) |
| 6 | L4-G | | `live.rs` (one line) |
| 7 | L4-B1 | before B2 so the `auto` table gets the streaming languages first | `live.rs`, `asr/mod.rs` |
| 8 | L4-B2 | | `live.rs`, `asr/mod.rs` |
| 9 | L4-D | needs both ASR lanes' metrics | `ot-engine-gpu` |
| 10 | L4-E | adds two handlers to L4-H's servicer and one route to L4-A's router | `internal_rpc/live_control.py`, `api/endpoints/live.py`, `celery_beat.py`, `celery_routing.py`, `erasure_receipt/` |
| 11 | L4-F | last UI merge; rebases the 12 locale files once | locale files, `frontend/package.json`, `.pre-commit-config.yaml` (type-drift hook) |

Rules: one Alembic lane merges at a time and the head is re-derived at each (`backend/alembic/CLAUDE.md`);
one UI lane merges at a time with `npm run check:i18n` after each (MP §14.1); a lane that adds a
hook or CI step must say what it proves that no other step proves, and reuse the built images.

## 16. Wave 4 test sweep (coordinator, once, on the merged tree)

Order: static gates, then the stack-backed suites, then the browser check. One build of the
images; every check runs against those artifacts.

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/lane-check.sh
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
python3 scripts/audit-tests.py backend/tests
(cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/w4 \
  && cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings \
  && cargo doc --workspace --no-deps && cargo test --workspace --locked && cargo deny check \
  && cargo run -p ot-engine-live --bin live_schema -- --check proto/ot_engine/live/v1/live.schema.json)
(cd frontend && npm run check:live-types && npm run check:api-types)
```

Then, with the stack the earlier waves' sweeps use (started through `./opentr.sh`, never bare
compose):

1. `./scripts/run-integration-tests.sh` once: the unit/API suite, the FIPS re-run, the
   integration and gpu-marked tests, schema drift. It picks up every "pending wave run" test the
   lanes wrote: the two migrations up and down; the query-plan tests (sweeper, per-user cap,
   `scope_version`, licence lookup); the real socket through nginx (and the PKI route under
   `start prod --build --with-pki` only if the release matrix is due, not here); the MinIO
   part-1 overwrite test; the erasure store test against MinIO; the gpu-marked top-k parity test
   (device equals host reference).
2. The live e2e smoke (`backend/tests/e2e/test_live_session.py`, gated by `RUN_LIVE_E2E=1`,
   Chromium started with its fake-audio-capture flags so no microphone is needed): start a
   session, see committed text, see a speaker chip, stop, see the file refined. It creates a file
   and deletes it; it runs on a `--fresh` stack, never on dev data.
3. The browser check, by hand, on the active XRDP display (print it with the project helper;
   it was `:11` on 2026-11-21): capture → engine choice → transcript → speaker chips → confirm,
   in light and dark, in `en` and `ar`.

A red goes back to **one** fix lane as code work; only the failing tests are re-run. Green →
`git tag -a v0.8.0-w4`.

## 17. M4: the G4 measurement session, and the G4 exit gate

### 17.1 Preconditions (record each in `docs/benchmark-results/v080/live/README.md`)

- The sweep of §16 is green and tagged.
- `nvidia-smi`: GPU 1 has no other compute process. GPU 0 is not touched. The owner's dev stack
  is stopped with their approval (`./opentr.sh stop`), and restarted afterwards only if it was
  running.
- The streaming model is on the test host's model volume **with an acceptance record made by the
  owner** (accepting a licence is the owner's act, §19 DV-20). Without it, rows T0, T3 and T4
  are recorded as "not run" and G4 is not passed.
- `go-no-go.md` has the S6, S6b, S7 and S10 rows; `rtx3080ti-12g.toml` carries their values.
- Harness built once in release mode with `CARGO_TARGET_DIR=…/cargo-target/m4`.
- AMI audio and references from `/mnt/nas/datasets/speech` (CC BY 4.0; the citation from
  `/mnt/nas/datasets/speech/README.md` is quoted in the results README).

### 17.2 Two stack shapes, one at a time

- **Shape A (engine under the harness's control service):**
  `./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-live-bench`.
  The overlay (L4-J) runs `fake_control` in the fresh project, points the engine's
  `live.control_url` at it, mounts a test key directory, and publishes the engine's HTTP and gRPC
  ports on `127.0.0.1` with the fresh port offset. The flag is refused without `--fresh`.
- **Shape B (the real product path):** the same command without `--with-live-bench`. Tokens come
  from the API; profiles from `speakers_v5`; `live.max_sessions_per_user` is raised for the test
  user through the admin setting and restored.

### 17.3 Rows

Every row writes an `ot-live-run/v1` log, scored by `scripts/score_live_latency.py` and checked
by `scripts/parity_gate.py --live-report`. "Loaded" means `ot-live-sim … --batch-load ladder
--batch-concurrency 4` keeps the batch queues saturated for the whole row. Each timed row runs
≥ 20 minutes after a 2-minute warm-up.

| Row | Shape | Command (abridged) | Records | Gate key |
|---|---|---|---|---|
| T0 | A | `ot-live-sim run --engine nvidia_streaming --sessions 4`, then `score_asr_parity.py` bias estimate | the streaming model's `timing_offset_ms`, committed to the catalog and the regenerated manifest **before** T3/T4 | — |
| T1 | A | `--sessions 32 --connect-only --repeat 20` | session start phases, warm | `live.session.start_warm_ms` |
| T1b | A then B | `fake_control --profiles 1000\|10000\|100000`; then the real servicer with a synthetic `speakers_v5` set | cold index load time and rows per second | `live.session.start_cold_100k_ms` (§19 DV-8) |
| T2 | A | any 32-session row | ingress latency | `live.transport.ingress_ms` |
| T3 | A | `--engine nvidia_streaming --sessions 32`, idle then loaded | chunk latency, first word, end-of-utterance final | `live.streaming.*` |
| T4 | A | the T3 loaded log | final WER against the batch Parakeet reference; final word timing | `live.final.wer_delta_pp`, `live.final.word_start_median_ms` |
| T5 | A | `--engine parakeet --sessions 1`, `4`, `8`, loaded | first word and finalization per session count | `live.redecode.parakeet.*` |
| T6 | A | `--engine whisper --sessions 1`, `4` (and up to the profile cap), loaded | the same | `live.redecode.whisper.*` |
| T7 | A | the T5 and T6 logs | committed-word changes; `partials_skipped`; forced commits | `live.committed_word_changes` |
| T8 | A | the T3 loaded log | speaker label latency; relabels per speaker per 10 min | `live.diar.label_ms`, `.relabels_per_speaker_10min` |
| T9 | A | the T3 loaded log, `turn` events → RTTM → `score_diar_parity.py` | online DER on AMI test-16 at 1 s | `live.diar.online_der` |
| T10 | A | `fake_control --profiles 1000\|10000\|100000`, 32 sessions | lookup latency, device and host backends; sets `cpu_below_profiles` | `live.vp.lookup_ms@100k` |
| T11 | A | `fake_control --enrol <AMI cross-meeting enrolment set>` (S10 protocol) | who-is-talking latency; precision at HIGH | `live.vp.identity_ms`, `live.vp.high_precision` |
| T12 | A, B | `--upsert-at`, and a profile edit through the API | sync latency | `live.vp.sync_ms` |
| T13 | A, B | `--delete-at`, and a GDPR voiceprint erasure through the API | last event naming the profile − delete time | `live.vp.erasure_ms` |
| T14 | A | the T3 loaded log, engine metrics | max batch launch group while sessions are open | `live.batch.slice_over_cap` |
| T15 | A | T3 idle against T3 loaded; batch alone against batch loaded | live p95 delta; batch share of solo throughput (recorded; G5 gates ≥ 50%) | recorded |
| X1 | B | 4 sessions through the API, stopped, killed and abandoned variants | every session ends as a file; the final transcript equals a plain batch run of the same object | e2e assertion |
| X2 | B | a session with an enrolled speaker, never confirmed | no speaker row carries a name from live; the batch matcher's result stands | e2e assertion |
| X3 | B | a `--fresh` stack without an acceptance, then with one | streaming model not offered and not loadable, then both | boolean |
| X4 | B | the browser check of §16 | screenshots (light, dark, `ar`) | by hand |

### 17.4 Results layout (committed)

```
docs/benchmark-results/v080/live/
  README.md        protocol, commit, host state, profile hash, dataset citation
  g4.md            the table of 17.5 with measured values and pass/fail
  rows/T0..T15.json, X1..X4.md     ot-live-latency/v1 per row
benchmark/results/v080/live/       (main checkout, git-ignored) raw ot-live-run logs
docs/benchmark-results/v080/live/raw.sha256
```

Stop every stack started here (`./opentr.sh stop --fresh v080`), delete the `m4` cargo target,
and commit: `docs(bench): record the Wave 4 live measurements`,
`chore(parity): finalise live thresholds from M4` (only for values MP marks "from S6b" or
"measured"; a target from MP §6.1 is never loosened to pass).

### 17.5 G4 exit gate

G4 passes when every line holds on GPU 1 with the committed `rtx3080ti-12g` profile.

| # | Criterion (MP §8.2 G4) | Row | Threshold |
|---|---|---|---|
| 1 | Transport | T2 | p50 ≤ 20 ms, p95 ≤ 50 ms |
| 2 | Streaming ASR, 32 streams, batch running | T3 | chunk p50 ≤ 60 / p95 ≤ 150 ms |
| 3 | First word on screen (LAN) | T3 | p50 ≤ 400 / p95 ≤ 700 ms |
| 4 | Finalization | T3 | end of utterance → final p50 ≤ 600 ms / p95 ≤ 1.2 s |
| 5 | Final WER and word timing | T4 | WER ≤ batch Parakeet + 2 pp; median Δstart ≤ 80 ms and ≥ 90% within 200 ms |
| 6 | Re-decode engines | T5, T6 | S6b values at each measured session count |
| 7 | A committed word never changes | T7 | 0 changes |
| 8 | Generic speaker label | T8 | p50 ≤ 1.0 s / p95 ≤ 2.0 s |
| 9 | Label stability | T8 | ≤ 1 relabel per speaker per 10 min after 60 s |
| 10 | Online DER, AMI test-16, 1 s | T9 | ≤ 35% |
| 11 | Voiceprint match compute, 100k profiles | T10 | p50 ≤ 0.2 ms / p95 ≤ 1 ms |
| 12 | Who is talking | T11 | p50 ≤ 1.5 s / p95 ≤ 3.0 s |
| 13 | Identification precision at HIGH | T11 | ≥ 0.95 |
| 14 | Profile sync | T12 | p50 ≤ 1 s / p95 ≤ 2 s |
| 15 | Erasure | T13 | ≤ 1 s, in both shapes |
| 16 | Session start | T1, T1b | warm p50 ≤ 50 / p95 ≤ 200 ms; cold per §19 DV-8 |
| 17 | Live-open cap | T14 | no batch launch group above the cap while a session is open |
| 18 | End of session | X1 | final pass = batch result; no lost session |
| 19 | Nothing written as a final label from live | X2 | e2e green |
| 20 | Licence gate | X3 | not offered and not loadable without the record |
| 21 | Browser check | X4 | done on the active display, light and dark |
| 22 | Rust and Python gates, i18n parity in 12 locales | §16 | green |

A red row goes to one fix lane (sonnet / high; opus for L4-C, L4-D or L4-G reds); only that row
is re-measured.

## 18. Standards applied in Wave 4 and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Rust rules (fmt, clippy `-D warnings`, doc, `cargo test --locked`, deny; no `unwrap` outside tests; `forbid(unsafe_code)` in `ot-engine-live` and `ot-engine-bench`) | every Rust lane | hooks scoped to `engine/**`; the sweep |
| API rules: thin handlers, nothing blocking on async workers, every queue bounded, a timeout on every call | L4-A, L4-H, L4-E | the bounded-channel and stalled-reader tests; review question "does any handler wait on the GPU, the DB or the object store?" |
| Contract generated from code, types generated from the contract | L4-A, L4-F | `live_schema --check`, `check:live-types`, the proto drift hook, `generate-openapi.py --check` |
| Database: int keys inside, UUIDs outside; SQL only in `*_queries.py`; no query per row; cursor paging; an index and a query-plan test per query | L4-A, L4-I, L4-H, L4-E | query-plan tests in the wave; `orm_call_in_api` guard; review for `OFFSET` |
| Python rules (ruff, mypy, bandit; split by concern; files ≤ ~300 lines) | L4-A, L4-H, L4-E, L4-I, L4-J | `scripts/safe-precommit.sh` both tiers |
| Svelte, i18n in 12 locales, light and dark, bundle budget | L4-F, L4-I | `npm run check`, `check:i18n`, `test:audit`, `build`; browser check |
| Shell | L4-A (`live_keys.sh`), L4-I, L4-J (`opentr.sh`) | shellcheck hook; `--help`; `test_opentr_*` static tests |
| Docker: no new published port outside the bench overlay; non-root; `internal-rpc` reuses the backend image | L4-H, L4-J | `test_opentr_fresh_aux_isolation.py`; review |
| Configuration: infrastructure in engine TOML, user-facing in DB settings, unknown keys rejected | all | `ot-engine config check`; every shipped profile validates |
| Docs before hand-rolling | all | "Read first" lists cited in `Docs:` trailers; review question for the Hungarian solver, the quantile estimator, the resampler, JWT and multipart code |
| Tests that can fail, red first | all | the named red tests; `audit-tests`; the planted-regression gate test (L4-J) |
| Privacy: scope from the token, no vectors on pub/sub, erasure ≤ 1 s, nothing final from live, raw cosine only in the engine | L4-G, L4-H, L4-E | the enumerating publisher test, the deleted-row test, T13, X2, `test_cosine_conversion_discipline.py` |
| Secrets: the token key and the internal secret are never logged or echoed; tokens never in URLs | L4-A, L4-F | the `?token=` refusal test; the wsClient test; nginx log format test |
| GPU safety and where files live | all, M4 | §0 rules; M4 preconditions; lane cleanup pass |
| Model and dataset licences | L4-I, L4-B1, M4 | no weights in `git ls-files`; acceptance record; CC BY 4.0 citation in the results README |

## 19. Deviations from the master plan, and open decisions

Each item says what differs from MP (or from the brief for this plan), why, and who decides.
None changes an owner ruling.

| # | Deviation | Why | Needs |
|---|---|---|---|
| DV-1 | The token travels in `Sec-WebSocket-Protocol`, not `?token=` (MP §6 diagram) | A query string lands in nginx and ALB access logs; the subprotocol header is checked before the upgrade, so an unauthenticated client never holds a socket (RFC 6455 §1.9) | L4-A owns the token spec (MP §14); note only |
| DV-2 | New lane **L4-J** (the live half of L5-A) and a named coordinator session **M4**. Wave 4 has 11 lanes, not 10 | G4 needs the simulator a wave before L5-A is scheduled. L5-A keeps the batch mixes, the soak and the tuner, on the same crate | coordinator: update MP §9 lane count |
| DV-3 | Tables `live_session` and `live_session_checkpoint` in addition to `media_file.live` | Session state, the heartbeat, the archive parts and checkpoints need a home; a boolean cannot drive the sweeper | none |
| DV-4 | The Python servicer runs as its own service `internal-rpc` (backend image, port 8720, internal only) | MP names an "internal gRPC servicer" but not where it runs. A separate process keeps blocking DB and OpenSearch reads off the API's event loop and gives it its own bounded pool | coordinator: confirm, or fold it into an existing worker |
| DV-5 | `LiveControl` is declared by L4-A; `Checkpoint` and `SessionEnded` handlers are written by L4-E, not L4-H | So no lane ships a handler without its service, and the contract is fixed before the parallel lanes start | none |
| DV-6 | The index is **not** pushed by Python. The engine pulls a snapshot with the session token, and Python pushes only change notices | This is the reconciled design ([RC §2.8], MP §6.5): Python need not track which engine holds which index, and the scope is bound to the token. Vectors never go on pub/sub, which would widen the biometric exposure | none (already ruled "no owner decision") |
| DV-7 | One index per **session owner's visible set** (`scope_key`), not one per organisation with per-session row masks | Visibility differs per user (shared collections). Masks need a `cosine_topk` signature L1-G does not plan. Cost: duplicate rows when many users of one large organisation are live at once, bounded by the 200 MB cap | revisit in v0.8.x if M4 shows the cap binding |
| DV-8 | **Cold index load ≤ 500 ms at 100k profiles is at risk.** The index loads in the background and the session starts at once with generic labels | Reading 100k vectors out of OpenSearch and through Python is unlikely to take under a second; identification needs ≥ 1.5 s of speech anyway. T1b measures it. If it misses and the owner wants the number, the option is a compact snapshot cache on the Python side, which is one more biometric store and needs a privacy review | **owner**, after T1b |
| DV-9 | Token claim `txt`: when an admin lock forces redaction for this reader, live captions are withheld (`after_session`) and only speaker events are sent | SEC §6.3 assumed live text passes through Python's read-time masker. With D10 the engine sends text straight to the browser and cannot detect PII. Withholding is the fail-closed choice; the saved draft is masked on read as usual | **owner / security review**: accept, or allow unmasked live captions to the session owner |
| DV-10 | `language = auto` always resolves to Whisper re-decode, with one LID pass that locks the language | The faster engines need the language before the first chunk. Per-window switching is out of scope (MP §3.6) | none; stated in the UI |
| DV-11 | No mid-session resume ([CR §7.2] had one). A lost socket ends the session; the browser backup recovers it through `/recover` | MP has no resume, the token is single use, and the backup already covers the loss. The protocol is versioned so `resume` can be added | none |
| DV-12 | Resampling uses `AudioContext({sampleRate: 16000})` first; an in-worklet resampler only as the fallback (MP §6.2 says "resample in the worklet") | The browser's own resampler is the documented feature; hand-rolling one is a last resort | none |
| DV-13 | Streaming endpoint silence is 320 ms, not the 600 ms of the re-decode engines | MP's "end of utterance → final" p50 ≤ 600 ms cannot be met behind a 600 ms silence wait | value confirmed in T3 |
| DV-14 | The archive is a WAV whose first part is uploaded twice (placeholder header, then the true one) | Keeps the object a normal, self-describing file with at most 5 MiB held per session; relies on S3's documented part overwrite. If the wave's MinIO test shows it does not hold, the placeholder header stays and the decoder reads to end of file | wave test |
| DV-15 | Match thresholds are sent by Python per session (`LiveBands`); the engine has none | One home for the confidence bands (`thresholds.py` + the S10 offsets) | none |
| DV-16 | Protocol additions beyond MP §6.2's list: `ready`, `turn`, `voiceprints`, `degraded`, `clock`, `speaker_identity_withdrawn`, `pin`; the engine never sends a profile name | `turn` decouples speaker timing from ASR finals (labels arrive later than words); `withdrawn` is what makes erasure visible within a second; names stay behind Python's visibility rules | none |
| DV-17 | Consolidation runs at `interactive` priority, not `live` | It is a batch-pipeline run with no deadline; at live priority it would itself break the live-open cap | none |
| DV-18 | The streaming model's word-timing bias is calibrated in M4 (row T0), not in M0 | S6 measures latency only | coordinator |
| DV-19 | G4 says re-decode is measured at 1, 4 and 8 sessions for both engines; S6b measures Whisper at 1 and 4 | The gate uses the session counts S6b measured, up to the profile's `max_redecode_sessions`; beyond the cap the correct behaviour is `busy` | coordinator: align the G4 wording |
| DV-20 | M4 needs the NVIDIA model on the test host with a licence acceptance | Accepting a licence is a legal act. The owner does it (or authorises it in writing); no agent runs the accept step | **owner**, before M4 |
| DV-21 | D7 and D10 are still "open" in MP §11; this plan builds on their recommendations | The scope given for this plan treats them as settled | **owner**: confirm, so MP §11 can mark them ruled |
| DV-22 | Triton's Direct strategy queues a sequence in a backlog when no slot is free; ours answers `busy` | [RC] A13: live sessions are refused, never queued | none |
| DV-23 | Earlier-wave names and every spike number here are provisional | Waves 0–3 are not built. §2 was aligned with the Wave 1 and Wave 2 briefs written the same day; they may still move | each lane's step 0; the coordinator re-reads §2 when G3 passes |

**Risks carried into the wave** (MP §12): R6 and R20 (live priority without upstream hooks: S6
decides §12.4), R5 (VRAM with live on: S7), R9 (licence review: the open engines already carry
live), R15 (stale or erased profile: T13 blocks release on any failure).
