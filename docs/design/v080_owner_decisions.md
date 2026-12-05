# v0.8.0 decision register

Compiled 2026-12-05 from the v080 plans. Items that block an upcoming wave come first in each table.
"Rec" is the plan's recommendation; the briefs use it until the owner rules otherwise.

> **Status, 2026-12-05.** The owner was asked to approve the whole register and did not answer within the window.
> Under the owner's standing instruction (the coordinator runs the milestone and brings only real decisions),
> **every "Rec" below is adopted as a PROVISIONAL DEFAULT** so work continues.
> - The owner may override any item at any time. The coordinator then re-scopes the affected lanes and records the change here.
> - Owner *actions* are not defaults and still need the owner: DV-20 (accept the NVIDIA licence), the CLA gist and app for #468, and the AWS quota.
> - Three items were flagged to the owner as the widest-reaching: D23 (image consolidation), DV-9 (live captions under forced redaction) and DN-2 (the `ot-whisper` licence).
>
> **Precedence when plans disagree:** the "Owner rulings" blocks in `v080_optimization_plan.md` §11 win over every other document. The wave plans and the reconciliation doc are corrected to match.
Source tags: MP = optimization_plan, RC = engine_plan_reconciliation, W0..W6 = opt_wave plans,
WN = native_whisper, WE = waveE, SE = search_embeddings, SP2 = search_phase2, SEC = security_governance,
BYO = byo_asr_and_fixes, TS = test_suite_health.

## Already decided

- D1: engine lives at `engine/` in this repo; diar-native archived after L3-E (MP §11).
- D2: pinned download of avencera's community-1 weights (MP §11).
- D3: NVIDIA streaming model only for opt-in live; operator downloads; written licence review before GA.
- D4: licence-aware catalog. Self-hosted: any compatible model, licence shown. Hosted: commercial-use models only.
- D6a: scriptrs cache-budget fix goes upstream now; one-patch pinned fork if not merged by Wave 2.
- D8: Python/FastAPI and Celery stay; Celery tasks become thin clients of `ot-engine`; no Rust queue in v0.8.0.
- D14: Whisper target is native Rust; the CT2 bridge is a stepping stone (RC §6, MP §11).
- D15: live has several user-chosen engines; NVIDIA licence accepted at setup/model download and recorded.
- D16: device-side zero-copy is pursued in v0.8.0; patches move into pinned forks if not merged by Wave 3.
- D17: HIGH live match follows the batch auto-link policy; otherwise a suggestion chip.
- D18: Apache-2.0 for `engine/kernels/` and upstream patches; AGPL-3.0 for the rest.
- D19: CT2 int8 stays for CPU/lite through v0.8.x; revisit in v0.9.0 (recommended, not separately ruled).
- D20: native Whisper is built for v0.8.0 but does not gate GA; the bridge is the fallback if GN slips.
- D21: torch leaves every image; port search embeddings, GLiNER, toxicity to Rust/ONNX (ruling beats the stale table row).
- Earlier: Whisper and Parakeet both user-selectable; lightweight tier optional; embedding cutover with no rollback; #1196 phase 2 in v0.8.0; live diarization and voiceprint lookup in the engine.
- SP2 Q1: per-tenant model (no per-user axis). Adopted default.
- SP2 Q2: platform admin publishes allow-list; org admin picks from it. Adopted default.
- SP2 Q7: recent searches browser-only (localStorage); popular searches not built. Adopted default (also settles SE D9).
- SP2 Q8: instance-wide synonyms, off by default. Adopted default.
- SEC R2: audio masking is in v0.8.0, rendered by the engine; R3-R8 adopted unchanged by MP §7.
- TS Q2: Rust deletion list answered (L3-D1 and LE-E).

## Disagreements between plans (resolve when ruling)

1. D21: the MP §11 table row says "keep torch+cpu"; the ruling says no torch anywhere. W2 §22 #24 and W3 V-1 flag it; the table row is stale.
2. D16/D18: RC §6 and W0 §0 still list them open; MP §11 rules them.
3. D7/D10: MP §11 lists them open; W4 (DV-21) builds on the recommendations as settled.
4. D14: RC says a non-gating track decided after S11; MP rules native Whisper a committed track (W0 and tracker assume the MP version).
5. D15: RC frames re-decode as a fallback tier; the ruling makes it a first-class engine.
6. D18 vs DN-2: D18 covers only kernels and patches; WN proposes Apache-2.0 for the `ot-whisper` runtime too.
7. SEC #1213 "move to v0.9.0" vs tracker, which has #1213 merged in v0.8.0. SEC R2 "v0.9.0" is superseded by the cross-plan note.
8. SE D2 moves most search work out of v0.8.0; tracker keeps phase 2 (14 lanes) in v0.8.0. SE D5/D3 TEI-vs-local vs D21 (local adapter deleted) is consistent only after V-3 (fastembed).
9. SE D9 (recent searches only if opted in) vs SP2 Q7 (localStorage, opt-out). SP2 wins.
10. D27 vs DN-3: T4 native Whisper depends on LN-K landing before LN-E; WN and W5/6 agree but MP §3.11.4 still says otherwise.
11. W4 DV-9 (live captions withheld under an admin redaction lock) contradicts SEC §6.3's assumption that live text passes Python's masker.

## 1. Engine / ASR

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| DN-1 | **blocks W0 M0-N.** Keep "lanes never touch a GPU" with a coordinator cadence, or allow one leg-runner agent on idle GPU 2? | Keep the rule; coordinator runs three short legs a week | Slower loop; no second GPU user | WN §10 |
| DN-6 | **blocks W0 M0-N.** Measure S11 in three short checkpoints, or one M0-N window? | Three checkpoints | Three small GPU windows | WN §10 |
| D5 | **blocks W1.** Thin diar-native 0.4 wrapper first, or engine skeleton first? | Engine skeleton first, serving diar-native-compatible routes | No throwaway wrapper; no separate early win | MP §11 |
| D9 | **blocks W1** (last L1 commit). Keep the gender model in the engine (ORT-CPU, `gender` feature), move to Python, or drop? | Keep in engine behind a feature, off for lite | One CPU ORT dependency; feature kept | MP §11, W1 §3 |
| DN-2 | **blocks W1** (L1-A creates the `ot-whisper` crates). Licence of the `ot-whisper` runtime crate? | Apache-2.0 (adapter and `words.rs` stay AGPL) | Runtime can go upstream; only kernels useful otherwise | WN §10 |
| Q-W2-1 | **blocks W2.** May the scriptrs fork carry more than the ruled patches (public Silero scan, per-request config)? | No; offer upstream, run Silero via `ort` on CPU | Silero stays in our code until upstream merges | W2 §23 Q1 |
| Q-W2-2 | **blocks W2.** If upstream declines the 110M layout change, may the fork carry it? | No; drop L2-J for v0.8.0 | Lose that optimisation | W2 §23 Q2 |
| Q-W2-3 | **blocks W2.** May a self-hosted admin switch the catalog to the hosted (commercial-only) profile? | Yes, tighten-only | One extra admin setting | W2 §23 Q3 |
| Q-W2-4 | **blocks W2.** Which "Recommended" model if Parakeet word timing fails on a language? | Whisper large-v3-turbo for that language set | Catalog note explains | W2 §23 Q4 |
| DN-7 | Where do native Whisper weights come from? | Export on operator's machine from pinned HF safetensors | One path, nothing redistributed; ~1 min CPU once | WN §10 |
| DN-4 | Temperature fallback default? | Off for parity; on only if GN row shows WER no worse, fewer hallucinations, under 5% cost | Output matches v0.7.0 by default | WN §10 |
| DN-5 | Confirm the GA cut line: if GN is not green two weeks before G5, ship the bridge on GPU? | Yes (restates D20) | Native Whisper may slip to v0.8.x | WN §10, MP D20 |
| BYO-Q1 | Separate `openai_compatible` provider or extend `openai`? | Separate | New catalog entry | BYO Q1 |
| BYO-Q2 | Share code with the OpenAI provider? | New module plus shared response parser | One parser | BYO Q2 |
| BYO-Q3 | API key required? | Optional; placeholder sent to SDK | Works with keyless servers | BYO Q3 |
| BYO-Q4 | Default for `ASR_ALLOW_PRIVATE_ENDPOINTS`? | Keep false; admin sets it; error names the flag | LAN endpoints need an operator step | BYO Q4 |
| BYO-Q5 | Audio-egress notice for the user-chosen host? | Same consent/policy gating as cloud providers | Provider registered in policy tests and data-flows annex | BYO Q5 |
| BYO-Q6 | Large files on compatible servers? | No client cap; long bounded timeout; clear 413 error; chunking filed, not built | Big files may fail on strict servers | BYO Q6 |
| BYO-Q7 | Diarization for compatible servers? | Provider reports none; engine diarization fills in; parse speakers if returned | No per-config toggle in 0.8.0 | BYO Q7 |

## 2. Live

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| D7 | Live transport: WebSocket or WebRTC? (W4 already builds on WebSocket, DV-21) | WebSocket, PCM16 | Simple; weaker on lossy mobile networks | MP §11, W4 DV-21 |
| D10 | Live audio: browser direct to engine with minted token, or via FastAPI? (W4 assumes direct) | Direct | Python stays out of the audio path | MP §11, W4 DV-21 |
| DV-9 | When an admin lock forces redaction, withhold live captions (speaker events only)? | Yes, fail closed | Locked users see no live text | W4 DV-9 |
| DV-8 | Cold voiceprint index load is unlikely to hit 500 ms at 100k profiles. Accept background load with generic labels, or add a Python-side snapshot cache? | Accept; revisit if M4 shows need | Cache would add one more biometric store | W4 DV-8 |
| DV-4 | Run the Python servicer as its own `internal-rpc` service, or fold into an existing worker? | Separate service, port 8720 | One more container | W4 DV-4 |
| DV-20 | **Owner action before M4.** Accept the NVIDIA streaming licence on the test host. | Owner does it or authorises in writing | Enables the M4 measurements | W4 DV-20, tracker |

## 3. Embeddings cutover (speaker voiceprints, Wave E) and model repair

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| D13 | Edit the roadmap: replace "rollback of speaker-index migration" with "voiceprint upgrade rehearsal (GE)"? | Yes | Matches the no-rollback ruling | MP §11 |
| O-1 | Default throttle for the voiceprint upgrade? | 25% duty, backfill priority | 1,000 h library about 40 h; admins can raise it | WE §16 |
| O-2 | Legal holds: are legacy voiceprint vectors derived data, deleted after v5 exists? | Yes, derived data; keep the pre-upgrade snapshot | No legacy hold index | WE §16 |
| O-3 | Show the upgrade banner to all users? | Yes, review sentence only when count is non-zero | Explains paused suggestions | WE §16 |
| BYO-R1 | Embedding repair with missing weights while online: download or skip? | Skip only when `HF_HUB_OFFLINE=1`; else bounded download | Typed outcome, no traceback per batch | BYO (repair) Q1 |
| BYO-R2 | Run status for a skipped repair? | Distinct `skipped_model_unavailable` | Admin UI reads clearly | BYO (repair) Q2 |

## 4. Torch removal and images

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| D22 | **blocks W3.** Where do our ONNX exports live? | Project HF org, one repo per model, pinned by revision and sha256 (use upstream exports where they pass parity) | Needs an org and licence notices | W3 §17.2 |
| D23 | **blocks W3.** Consolidate `Dockerfile.blackwell` and `Dockerfile.lite`? | Delete blackwell; one backend image; `-lite` is the same image with a deprecation note; GPU lives in the engine image | Changes published repo semantics (#680) | W3 §17.2 |
| D24 | **blocks W3.** Redaction text detectors run in the engine, so redaction depends on it? | Accept; fail-closed on outage | Redaction down when engine is down | W3 §17.2 |
| X-1 | **blocks W3.** Allow dev-only `requirements-eval*.txt` to keep sentence-transformers? | Allow; the gate checks images only | Documented exception | W3 §17.2 |

## 5. Release / AWS

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| D11 | Does AWS scale-out (Wave 6) gate v0.8.0 GA? | No; G5 (local) gates; Wave 6 ships as v0.8.x | Local users not held for cloud work | MP §11, W5/6 |
| D12 | #511 proof: 4 GB cap simulation plus T4 run, or a real 4 GB card? | Cap plus T4 (g4dn) in Wave 6 | A cap cannot reproduce bandwidth or SM count | MP §11, W5/6 |
| D25 | Deployment repo name and IaC tool? | `opentranscribe-deploy-aws` (private); CDK in Python | New private repo | W5/6 §26.2 |
| D26 | AWS account, region, M6 budget? | us-east-1, about $150 with a Budgets alarm, request G/VT vCPU quota 32 | Quota request lead time | W5/6 §26.2 |
| D27 / DN-3 | T4 (sm_75) after LN-E: native Whisper via LN-K, or keep a `-ct2` flavour? | LN-K before LN-E; no `-ct2` sm_75 image | Without LN-K, T4 serves Parakeet and diarization only | W5/6 §26.2, WN §10 |
| D28 | Live routing behind the ALB? | Reserve at connect plus duration stickiness (option A) | Verified in L6-B | W5/6 §26.2 |
| D29 | Gate cold-kernel-cache start at 30 s? | Report-only in G5; gated in G6 | Cache mirror needed for G6 | W5/6 §26.2 |
| D30 | Extra memory-cap proofs? | Optional g6f.2xlarge row; not the Windows laptop | Small extra cost | W5/6 §26.2 |
| D31 | A Wave 6 change needing a migration? | Stop; v0.9.0 or a recorded exception | Patch-rule discipline | W5/6 §26.2 |

## 6. Search

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| SE-D1 | Merge #1232 into #978? | Keep #1232 as phase 1; #978 becomes phase 2 only | Cleaner tracking | SE §6 |
| SE-D2 | What stays in v0.8.0 from the search group? | #1232, Lane A, #1076 S1/S2; move the rest out if engine work eats capacity | Phase 2 may slip (tracker still schedules it) | SE §6 |
| SE-D3 / SP2-Q4 | Embedding engine for `remote`; multi-model only with `remote`? | TEI; multi-model only on `remote`; in-process adapter removed (D21) | `opensearch` provider stays single-space | SE §6, SP2 Q4 |
| SE-D4 | Latency and quality budgets? | Hybrid p95 at most +15 ms; fail at >15% p95 or a significant nDCG drop | Gate can block merge | SE §6 |
| SE-D5 | Default provider? | Stay `opensearch` in v0.8.0; revisit TEI default in v0.9 | OpenSearch heap stays 4 GB+ | SE §6 |
| SE-D6 | Remote embedding to a third-party endpoint? | Refused unless operator flag; recorded in provenance | Unredacted text never leaves silently | SE §6 |
| SE-D7 / SP2-Q13 | Rebuild and tenant-move policy? | 168 h rollback, refuse below disk watermark, auto-swap after verify, Postgres run table | One Alembic revision | SE §6, SP2 Q13 |
| SE-D8 | Window 128 now, 256 later? | Parity first; 256 only after S8 | No quality change now | SE §6 |
| SE-D10 / SP2-Q10 | Facet counts under hybrid? | Keyword matches only, labelled | Counts are not fused-set counts | SE §6, SP2 Q10 |
| SE-D11 / SP2-Q14 | GPU for embedding serving? | CPU TEI; idle GPU 1 or 2 for bulk moves; never GPU 0 | Slower bulk rebuilds | SE §6, SP2 Q14 |
| SP2-Q3 | Build per-language fan-out (Tier 3)? | No; record the gate | Multilingual stays single-model | SP2 §15 |
| SP2-Q5 | Change default model after M-SM0? | Only if English nDCG delta CI contains 0 and CPU indexing keeps up | Default stays MiniLM otherwise | SP2 §15 |
| SP2-Q6 | Absolute SLOs? | Adopt §9.3 after P-W0; report-only until P-W3 | Late gating | SP2 §15 |
| SP2-Q9 | Syntax operator default? | AND; only uppercase OR | Behaviour change for lowercase `or` | SP2 §15 |
| SP2-Q11 | Recency boost? | Built, off by default | Turn on only with measured win | SP2 §15 |
| SP2-Q12 | Reachable-files cap? | Raise overfetch to the SLO limit and show the cap in the UI | Visible limit | SP2 §15 |
| SP2-Q15 | Add `/v1/models` extensions, `X-OT-Priority`, `reserved_external_mb` to the engine contract now? | Yes, cheap | Contract fields before use | SP2 §15 |

## 7. Security / governance

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| SEC-L1 | **Blocks #468.** CLA text: ICLA+CCLA or assignment? | Owner and counsel | Blocks all repo-side CLA work | SEC §4.3 |
| SEC-L2 | CLA bot? | cla-assistant.io, metadata form for employers | Owner installs the app | SEC §4.3 |
| SEC-L3 | Holder line in NOTICE? | `Attevon LLC and the OpenTranscribe contributors` | Test pins the string | SEC §4.3 |
| SEC-L4 | Six pre-CLA contributors? | Invite to sign; history stays AGPL-only for non-signers | Separate issue | SEC §4.3 |
| SEC-L5 | Same CLA on other repos? | Reduces to this repo (diar-native archived) | One repo | SEC §4.3 |
| SEC-L6 | `enforce_admins`? | On | No admin exemptions | SEC §4.3 |
| SEC-G0 | Milestone fit of #1393, #1213, #468 (triage says move out)? | Keep #1393 and #1196 p1; #1213 to v0.9.0; #468 milestone-free | Tracker already merged #1213, so this is effectively overtaken | SEC §0 |
| SEC-T1 | Service tokens target release? | v0.8.0 | CHANGELOG and downstream note | SEC §1.2 |
| SEC-T2 | Service account and legal-document gate? | No bypass; follow-up for attestation | Accounts may be refused uploads | SEC §1.2 |
| SEC-T3 | Who administers tokens? | super_admin only | Narrow control | SEC §1.2 |
| SEC-T4 | Rust media service uses service tokens internally? | No; network isolation plus internal credential | Two credential types | SEC §1.2 |
| SEC-T5 | Reserve scope names for STT API and live? | Names in docs only | Cheap later addition | SEC §1.2 |
| SEC-C1 | Assistant messages after an ordinary file delete? | Keep prose, mark source deleted | Derived text persists | SEC §2.2 |
| SEC-C2 | After GDPR erasure? | Withdraw prose, tombstone, count in receipt | Answers lost for erased files | SEC §2.2 |
| SEC-C3 | Quarantine or takedown? | Hide at read time, do not rewrite | Reversible | SEC §2.2 |
| SEC-C4 | Admin choice to withdraw on ordinary delete? | `chat.deleted_source_policy` mark/withdraw; erasure always withdraws | One DB setting | SEC §2.2 |
| SEC-C5 | Scope with all picks destroyed? | Keep UUIDs; refuse next turn with 409 and a banner | No auto-archive | SEC §2.2 |
| SEC-C6 | Backfill pre-release messages? | Only from persisted citations | Provenance partial | SEC §2.2 |
| SEC-C7 | Leftover deleted UUIDs count as personal data? | No | Kept; policy text says so | SEC §2.2 |
| SEC-R1 | Ship honest redaction labelling in v0.8.0? | Yes | Small frontend/docs lane | SEC §3.2 |

## 8. Tests

| ID | Question | Recommendation | Consequence if taken | Source |
|---|---|---|---|---|
| TS-1 | Keep the three surviving failure-masking exemptions as permanent ACCEPTED? | Yes | Allowlist keeps them with reasons | TS §3.1, §7 Q1 |
| TS-3 | Is the PKI e2e overlay in scope for v0.8.0 waves? | Not stated; if no, leave the 3 `test_pki` lines as BACKLOG | PKI e2e stays unverified | TS §7 Q3 |
