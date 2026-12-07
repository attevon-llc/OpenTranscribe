# v0.8.0: later-milestone pull-in review and processing-path bug hunt (2026-12-06)

Owner request (2026-12-06): review the later milestones. Find processing improvements that belong in
v0.8.0, so the code is changed once while it is being rewritten. Also find more bugs of the
same class as the frontend ffmpeg one. The example already pulled in is #1055, video playback as
on-demand transcoding on the engine's FFmpeg child.

This is a read-and-plan pass. No code and no GitHub state was changed. The coordinator applies
the move list in §6.

- **Scope:** every open issue in v0.9.0, v0.10.0, v0.11.0, v0.12.0, v0.13.0 and v1.0.0, plus the
  unmilestoned issues. That is 38 issues, read with `gh issue view --comments`.
- **Not in scope:** the 53 open v0.7.0 issues, and the 28 in v0.8.0, which were triaged in
  `v080_issue_triage.md` (2026-12-04).
- **Code:** findings were verified against `integration/v080-w9` @ `3ba558972` (worktree
  `ms-review`). Line numbers are for that commit.
- **Prior work:** this builds on Part B of `v080_rust_clustering_and_pull_in_plan.md`, which covered the same
  issue set. Where this review agrees, it says so and does not re-argue.

Verdicts:

- **(A) Pull in:** v0.8.0 already rewrites or deletes the code the issue concerns, or the work is
  cheap once the engine exists.
- **(B) Bug:** a real defect. CONFIRMED means the code path was read end to end. PLAUSIBLE means
  the code was read but the trigger was not reproduced.
- **(C) Obsoleted:** v0.8.0 deletes or replaces the code.
- **(D) Stays:** the issue keeps its current milestone.

Nothing here was executed. Every CONFIRMED bug still needs its red test in the lane that fixes it.

## 0. Summary

### 0.1 Headline

- **Issues:** 3 pull-ins (A), 1 obsoleted (C), 2 bug issues that stay blocked (B), 32 stay (D).
- **The bigger yield is defects, not issues.** There are 7 defects buried in feature issues and
  19 unfiled defects found in the code. 22 of these 26 are CONFIRMED.
- **Four defects also ship in v0.7.0 today:** U-1, U-2, U-8 and U-9.

### 0.2 Issues in the later milestones

| # | Title (short) | Now in | Verdict | Size | Lane (§7) |
|---|---|---|---|---|---|
| 624 | Speaker kNN at scale + decision-parity fixture | v0.12.0 | **A**, and it carries CONFIRMED bug E-4 | M | SPK |
| 1384 | Record where the chunking settings come from | none | **A** | S | IDX |
| 1385 | Load framework follow-ups | none | **A (part)**: fault injection + k-NN stats | M | SH / W5 |
| 882 | Port assign/smooth/segments/words to Rust | v1.0.0 | **C**: done by `ot-engine-assemble`; close when the Python copies are deleted | S | RF-X |
| 546 | `Document.file_hash` written, never read | v0.11.0 | B, blocked: the code is not on master (#552) | S | stays |
| 547 | Watch-imported documents unrepresentable | v0.11.0 | B, blocked: the code is not on master (#552) | S | stays |
| 1132 | Voiceprint consent/retention/export | v0.9.0 | D, but carries CONFIRMED bug E-5 | — | (E-5 → SPK) |
| 46 | Transcript version control | v0.12.0 | D, but carries CONFIRMED bugs E-1 and E-2 | — | (E-1/E-2 → TXE) |
| 561 | Post-processing plugin hooks | v0.13.0 | D, but carries CONFIRMED bug E-3 | — | (E-3 → PIPE) |
| 795 | Image signing + SBOM | v0.9.0 | D, but carries CONFIRMED bug E-6 | — | (E-6 → REL) |
| 550 | Corpus speaker personas | v0.12.0 | D, but carries CONFIRMED bug E-7 | — | (E-7 → MP) |
| 775 | exiftool CVEs, accepted risk | v0.9.0 | D. U-6 (engine probe) is what would let exiftool go: 16 → 7 CRITICAL on the backend leg, per #775's own count | — | (MP) |
| 796, 574, 98 | GDPR export, FIPS validation, compliance re-derive | v0.9.0 | D | — | — |
| 797, 564, 562, 378, 379, 380, 382 | Import, Markdown export, templates, LLM providers | v0.10.0 | D | — | — |
| 1252, 552, 516 | Fused search, document re-land, unified gallery | v0.11.0 | D | — | — |
| 20 | Analytics dashboard | v0.12.0 | D | — | — |
| 1347, 1150, 565, 563, 560, 365 | Device sync, cloud watch sources, briefs, calendar, MCP, Recall.ai | v0.13.0 | D | — | — |
| 1136, 888, 879, 864, 283, 48 | Recorder system audio, desktop map, M2 bake-off, Helm, desktop, Apple Silicon | v1.0.0 | D | — | — |

### 0.3 Defects (E = embedded in a feature issue, U = unfiled)

| ID | Defect | Status | Size | Lane | Also in v0.7.0 |
|---|---|---|---|---|---|
| U-1 | Client audio extraction renames AAC/Opus-in-MP4 to `.mp3`; the server rejects it on complete | CONFIRMED | S | FX | yes |
| U-2 | Waveform GET never hits the pipeline's stored waveform and decodes the whole file in the API request | CONFIRMED | S | WF | yes |
| U-3 | Extraction offered above its 2 GB cap; on failure the original is dropped, not uploaded | CONFIRMED | S | FX | yes |
| U-4 | The status-detail GET runs a global stuck-file scan that writes to the DB | CONFIRMED | S | SH | — |
| U-5 | Stuck recovery promotes a file to COMPLETED on Celery SUCCESS without checking for a transcript | CONFIRMED path, PLAUSIBLE trigger | S | SH | — |
| U-6 | Preprocess downloads whole files to probe them; Python ffprobe/exiftool duplicate the engine child | CONFIRMED | M | MP (after L1D-M) | — |
| U-7 | yt-dlp result read whole into RAM (`BytesIO(source.read())`, up to 15 GB) | CONFIRMED | S | ING | — |
| U-8 | ffmpeg.wasm instance never terminated; no abort or timeout; whole video read into browser memory twice | CONFIRMED | S | FX | yes |
| U-9 | Download-stream cleanup leaves the store `processing`, so re-download is blocked until reload | CONFIRMED | S | FX | yes |
| U-10 | No byte or tenant cap on watch-source, MediaCMS and thumbnail fetches; yt-dlp cap hardcoded at 15 GB | CONFIRMED (agent read) | M | ING | — |
| U-11 | Extension tables disagree (recovery 14, watch sources, validation many more) | CONFIRMED (agent read) | S | ING | — |
| U-12 | Engine stream: a non-cancel exception leaves the engine job running on the GPU | PLAUSIBLE | S | SH | — |
| U-13 | Scratch WAV sent together with `audio_stream_index=N>0` | PLAUSIBLE | S | L2-F follow-up | — |
| U-14 | Subtitle burn-in and audio export are still Python FFmpeg with no v0.8.0 owner | CONFIRMED gap | M | PLAY | — |
| U-15 | Bulk extraction modal is dead code | CONFIRMED (agent read) | S | FX | — |
| U-16 | Backend stores client-forged `extracted_from_video` metadata, uncapped | CONFIRMED (agent read) | S | FX | — |
| U-17 | Selective-reprocess stage vocabulary: `speaker_clustering` unreachable from the API | CONFIRMED | S | PIPE | — |
| U-18 | yt-dlp output lookup misses audio-only and non-ASCII titles | PLAUSIBLE | S | ING | — |
| U-19 | Recorder hardcodes `audio/webm;codecs=opus` without `isTypeSupported`; no timeslice | PLAUSIBLE | S | FX (or L4 live) | — |
| E-1 | Editing a segment saves the **masked** text back into the DB | CONFIRMED | S | TXE | — |
| E-2 | Editing a segment leaves `words` (word timings) stale; media redaction and karaoke read them | CONFIRMED | M | TXE (RF-AL, L3-A) | — |
| E-3 | Stage vocabulary copied in several places that disagree | CONFIRMED | S | PIPE | — |
| E-4 | A profile centroid as top kNN hit hides a real speaker match | CONFIRMED | S | SPK | — |
| E-5 | GDPR voiceprint erasure reports success when the OpenSearch delete failed | CONFIRMED | S | SPK | — |
| E-6 | `security-scan.sh` can pass a leg the scanner never examined | CONFIRMED | S | REL | — |
| E-7 | No record of whether a file was translated; `translated_text` is a dead column | CONFIRMED | S | MP / STD | — |

---

## 1. (A) Pull into v0.8.0

### #624 Speaker kNN at scale, decision-parity fixture (v0.12.0 → v0.8.0)

- **Why now:**
  - Wave E re-matches every speaker of every library against `speakers_v5`.
  - Wave 4 adds a GPU voiceprint index (L4-G) that must decide exactly like the OpenSearch path.
  - The decision-parity fixture the issue asks for is the gate both need. Building it after v0.8.0
    means validating both re-implementations twice.
  - Prior Part B §B.1 reached the same verdict.
- **What it carries:**
  - Bug E-4 (§3), CONFIRMED.
  - Propagation hard-capped at 20 with no continuation (`speaker_matching_service.py`, issue
    comment: `:1158`). PLAUSIBLE; not re-read.
- **Size:** M.
- **Depends on:** RC-0 speaker bank (merged); Wave E LE-* (v5 repository merged).
- **Lane:** SPK. The parity fixture is RC-6's third commit; E-4 and E-5 are fixed in the same lane.

### #1384 Record where the chunking settings come from (none → v0.8.0)

- **Why now:**
  - RF-NM (engine sentence splitting) merged at `3ba558972`.
  - RF-R4 changes the embedding provider, so every transcript index is rebuilt or re-validated in
    v0.8.0.
  - The durable versioned-index run record from #1232 A (v475) is where chunk size, overlap,
    splitter and the source of each value belong. Adding this later is a second pass over the
    same record.
- **Size:** S. Fields on the run record, one settings-page line, and a warning when the current
  values differ from the index's values.
- **Depends on:** RF-NM (done). No migration beyond the run record's JSON.
- **Lane:** IDX.

### #1385 Load framework follow-ups, in part (none → v0.8.0)

- **Pull in two of the five items:**
  - Fault injection during load: engine restart, worker loss, Redis and OpenSearch restarts. This
    is the acceptance test for product self-healing (SH), not only for W5.
  - OpenSearch k-NN stats in the load overlay. #624's latency table reads the same counters.
- **Leave the other three:** the dataset builder, the Grafana dashboard and the multi-GPU overlay.
- **Size:** M.
- **Depends on:** the SH lane's recovery paths (U-4, U-5, U-12 are its inputs) and W5. No soak runs
  happen before the engine works end to end (owner rule).
- **Lane:** SH (fault injection), W5 (stats). Either split the issue or file a sub-issue; the move
  list below moves the whole issue and asks for a scope comment.

## 2. (C) Obsoleted by v0.8.0

### #882 Port assign/smooth/segments/words to Rust behind a golden-fixture gate (v1.0.0)

- **The target is gone.** The issue asks for a port into the diar-native workspace, with a gate
  across two repositories' CI. diar-native is archived (D1).
- **The port is done.** `engine/crates/ot-engine-assemble` exists with `tests/goldens.rs`, `properties.rs` and
  `splitting.rs` (L2-D). RF-NM added engine sentence splitting in every NLTK language, which
  answers the issue's Punkt question.
- **What is left:** the Python copy, `backend/app/transcription/speaker_assigner.py` and its
  callers. W3 / RF-X delete it.
- **Recommendation:** move to v0.8.0 so it closes against the release that did the work. Then
  close it when the Python copies are deleted, with this reason: *"Done by ot-engine-assemble
  (L2-D) and RF-NM; the Python copies were deleted by W3/RF-X; the cross-repo gate is void
  because diar-native is archived."*

No other issue in scope is obsoleted. #879 and #48 concern the macOS runtime, which the CUDA engine
does not serve. #775's accepted-risk record stays until the exiftool question in U-6 is decided.

## 3. (B) Bugs

### 3.1 Bug issues in the later milestones

- **#546 and #547** (v0.11.0) are real. The code they describe lives only on `feat/doc-ingestion`,
  which is not on master. They stay with #552.
- **Cost to flag:** every v0.8.0 rewrite of search indexing (RF-R4, #1232, #1076) grows #552's
  re-land conflict set. #552's plan measured 20 conflicting files three months ago. Re-measure it
  after v0.8.0 merges; do not try to re-land now.

### 3.2 Defects embedded in feature issues

Each should be filed as its own `type: bug` issue on v0.8.0. Suggested titles are in §6.2.

**E-1. Editing a segment saves the masked text back into the DB.** CONFIRMED. Found in #46 (its D2),
never filed. Not a processing-path bug, but irreversible data loss on a path v0.8.0 touches through
L3-A, so it belongs here.

- **The path:**
  - `formatting_service.py:351-358` replaces `segment_dict["text"]` with the masked text. On a
    masking failure it uses `"[redacted — masking unavailable]"` (`:376`).
  - `frontend/src/lib/fileDetail/segmentEdit.ts:82-84` opens the editor with `segment.text`.
  - `TranscriptSegmentList.svelte:404-412` shows the edit button whenever `editable`, whatever the
    segment's `redactions`.
  - `save` PUTs the textarea verbatim.
  - The backend, `api/endpoints/files/crud.py:419-426`, writes `text` with no check for mask
    markers.
- **Failure:**
  - A redacting user fixes a typo, and `[NAME]`, or with the blur style HTML-escaped
    `<span class="redacted">` markup, replaces the original text for good.
  - With the masking-unavailable placeholder, the whole segment is lost.
- **Fix:**
  - Server: an edit-source endpoint returns raw text to editors who may reveal it.
  - Frontend: the editor is disabled for segments with `redactions` unless revealed.
  - Server: refuse a PUT whose text contains a mask token for that segment's spans (422).
  - Red test: a PUT of the masked rendering must not change the stored text.
- **Size:** S.

**E-2. Editing a segment leaves `words` stale.** CONFIRMED. Found in #46 (its D3).

- **The path:**
  - `crud.py:419-426` updates `text` (and times), never `words`.
  - Follow-ups (`crud.py:331-360`) re-run redaction detection, reindex and analytics.
  - Redaction maps spans onto `segment.words` (`redaction/service.py:528-532`,
    `spans.py:189-213`). `build_word_offsets` falls back to searching from the start of the text,
    so a span can map to the wrong word.
- **Why v0.8.0:** #1196 phase 2 (L3-A, engine `Media.Redact`) mutes audio using word timings. After an
  edit that adds or moves a name, the mute lands on the wrong interval or on none. That is a
  privacy failure in a feature v0.8.0 ships.
- **Fix:**
  - Short term: on a text change, mark the segment's `words` stale (null them, or add a
    `words_stale` flag). L3-A then refuses or widens to whole-segment muting for stale segments.
  - Real fix: re-align the edited segment's words through the engine. RF-AL is building wav2vec2
    CTC forced alignment, and an `Align(audio range, text)` call is cheap once it exists. The same
    call later serves #797 (import with audio) and #46.
- **Size:** M.
- **Depends on:** RF-AL, L3-A.

**E-3. The stage vocabulary is copied in several places that disagree.** CONFIRMED. Found in #561 (its
corrected premise 2 and J6).

- **The drift:** `schemas/processing_request.py:32-41` has a closed `Literal` without
  `"speaker_clustering"`. Yet:
  - `api/endpoints/files/reprocess_dispatch.py:113` has a `speaker_clustering` branch that the API
    can never reach (a 422 first);
  - `tasks/transcription/downstream.py:212-226` handles it;
  - `tasks/transcription/enrich.py:197` handles it.
- **Related:** `enrich._dispatch_speaker_attributes` (`enrich.py:164-186`) reads `downstream_tasks` only for
  `"speaker_llm"`. Attribute detection, which needs audio, is dispatched on every enrich whatever
  the selective stage list says. That part is PLAUSIBLE as a defect: whether a selective
  reprocess passes through `enrich` with a restricted list was not traced.
- **Fix:**
  - One stage registry (an enum plus a declared per-stage dispatcher).
  - Derive the `Literal`, the reprocess branches and the enrichment chip list from it.
  - A completeness test that is red today.
- **Size:** S.
- **Lane:** PIPE. RF-R3 moves attribute detection into the engine, so do this before or with it.

**E-4. A profile centroid as top kNN hit hides a real speaker match.** CONFIRMED. Found in #624.

- **The path:**
  - `opensearch_service/matching.py:133-147` asks for `k=5` with no `document_type` exclusion.
    The filters are built at `:109-129`.
  - `_top_hit_match` (`:51-54`) reads only `hits[0]`.
  - `_extract_speaker_match` returns None for a profile document (no `speaker_id`).
  - Profile documents live in the same index with `document_type: "profile"`
    (`profiles.py:66`).
- **Failure:** a centroid is the mean of its members, so it often ranks first. The function then
  reports "no match" when `hits[1..4]` hold a matching speaker.
- **Fix:** add a `must_not exists document_type` clause, as `_build_speaker_match_query` already
  does, and scan past non-speaker hits.
- **Size:** S.
- **Lane:** SPK. Callers are `speaker_matching/match_queries.py:69` and `match_storage.py:272`. L4-G's
  GPU index must reproduce the fixed rule, not the bug.

**E-5. GDPR voiceprint erasure reports success when the OpenSearch delete failed.** CONFIRMED. Found
in #1132's code check, which observed it "only logs a warning".

- **The path:**
  - `remove_profile_embedding` (`opensearch_service/profiles.py:332-357`) catches
    `CLUSTER_UNAVAILABLE_ERRORS` and returns `False`.
  - `_erase_profile_embedding` (`services/gdpr_voiceprint_erasure.py:315-330`) records an error
    only when an exception is raised. It ignores the return value.
- **Failure:** OpenSearch is down or not initialized. The erasure report says the biometric document
  is gone, and it is not.
- **Same shape elsewhere:**
  - `profile_embedding_service.py:61`;
  - the `remove_speaker_embedding` callers in `speakers_merge.py:222,252` and
    `speaker_embedding_consistency.py:544`.
- **Fix:** check the bool and record a failure, or make the function raise (preferred: fail loud,
  as the docstring at `gdpr_voiceprint_erasure.py:318-322` intends).
- **Size:** S.
- **Lane:** SPK. The `speakers_v5` cleanup (LE-E) touches the same function.

**E-6. `scripts/security-scan.sh` can pass a leg the scanner never examined.** CONFIRMED. Found in #795
(addendum A).

- **The path:**
  - The script runs `set -e` with no `pipefail` (`:2`).
  - `scan_trivy` is called as the left operand of `|| rc=$?` (`:669`), so `set -e` is inert
    inside it.
  - The `trivy image` call (`:362-369`) is unguarded. `critical_count=$(jq … "${json_output}")`
    (`:383`) then reads a stale or missing report.
  - `[ "" -gt 0 ]` reads as false, and the function returns 0.
  - `scan_grype` and `generate_sbom` have the same shape.
- **Why v0.8.0:** the release publishes a new engine image (RF-X fixes the image set). Its first
  scan must be real.
- **Fix:**
  - Check each scanner's exit code.
  - Delete stale outputs before a scan.
  - An empty or non-numeric count returns `EXIT_COULD_NOT_SCAN`.
  - Red test: a stub `trivy` that exits 1 must make the stage exit 2.
- **Size:** S.
- **Lane:** REL. It does not depend on any engine lane.

**E-7. No record of whether a file was translated.** CONFIRMED. Found in #550.

- **The path:**
  - `MediaFile.translated_text` (`models/media.py:131`) is written only as `None`
    (`files/upload.py:170`, `files/reprocess_clear.py:45`).
  - Cloud ASR drops translation with a log warning only (`tasks/transcription/cloud_asr.py:274-281`).
  - Under v0.8.0, "Auto (speed)" routes to Parakeet only for transcription. The engine request
    carries `ASR_TASK_TRANSLATE` (`engine.proto:214-234`), but nothing persists which task ran.
- **Fix:** the engine result echoes the task it performed, and Python stores it on `media_file`.
  Delete the dead `translated_text` column, or use it.
- **Size:** S.
- **Lane:** MP or STD, whichever owns the result-schema change that day.

## 4. Unfiled findings: work in the wrong layer, unbounded work, fail-open paths

Two read-only sweeps produced these, one over the frontend and one over the backend processing
paths v0.8.0 keeps. I re-read U-1, U-2, U-4, U-5, U-6, U-7, U-9 and the U-12 code myself. The
others are marked "agent read". The sweep found no `decodeAudioData`, `OfflineAudioContext` or
`<video>`→canvas thumbnailing anywhere in the frontend, and the frontend waveform comes from the
server.

### Frontend: the ffmpeg.wasm extraction path

The only ffmpeg.wasm user is `frontend/src/lib/services/audioExtractionService.ts`, reached through
`lib/upload/bulkExtraction.ts` and `components/FileUploader.svelte`.

**Owner decision (FX-0).** v0.8.0's engine demuxes only the audio, by range reads, from the
original (§2 of the optimization plan), and playback needs the original anyway (#1055). So the one
thing client extraction still buys is upload bandwidth, for users who do not want the video. Either:

- (a) delete client extraction and always upload the original (deletes U-1, U-3, U-8, U-15 and
  U-16 outright); or
- (b) keep it as an explicit "audio only, no video" choice and fix the bugs below.

Recommendation: (a). It is the same layering rule as #1055. The browser is the wrong place to run
FFmpeg, and the engine already sandboxes it. If (b), the fixes are all S.

**U-1. Extracted audio is renamed `.mp3` but is AAC or Opus in an MP4 or Ogg container, and the server
rejects it.** CONFIRMED.

- **The path:**
  - `audioExtractionService.ts:532` sets
    `extractedFileName = file.name.replace(/\.[^.]+$/, '.' + outputFormat)`.
  - `DEFAULT_EXTRACTION_CONFIG.outputFormat = 'mp3'` (`lib/types/audioExtraction.ts:148`).
  - The command is `-c:a copy` into `output.<codec ext>` (`:466-492`), and the result's
    `filename` is that `.mp3` name (`:544`).
  - Server: `complete_upload.py:366-371` → `validate_uploaded_file(header, content_type, filename)`.
    The extension check `file_validation.py:252-254` allows only `mpeg_audio`/`id3` for `.mp3`
    (`:108`). It returns 400, and the object and row are deleted.
- **Failure:** every MP4 (H.264 + AAC) over the extraction threshold, when the user picks "extract
  audio", fails at upload completion.
- **Also in v0.7.0:** same line in `release/v0.7.0`.
- **Fix (b):** name the file from `getAudioExtension(codec)`. The test at
  `audioExtractionService.test.ts:244` currently pins the bug.

**U-3. The 2 GB cap contradicts the offer, and a failure drops the file.** CONFIRMED (agent read; the
cap is confirmed at `audioExtraction.ts:152`).

- **The path:**
  - `wizardSteps.ts:65-73` offers extraction for any video over the threshold, with no upper bound.
  - `assertExtractable` throws `FILE_TOO_LARGE`.
  - `bulkExtraction.ts:50-53` shows a toast and returns false. The original is never queued, and
    the wizard has already closed.
- **Also failing the same way:** unsupported demuxers in the wasm core. There is no MPEG-PS, so
  `.mpg`/`.vob` fail, which the backend and `mediaFormats.ts` accept.
- **Fix (b):** gate the offer on the cap and the core's demuxer list, and fall back to uploading the
  original on any extraction failure.

**U-8. ffmpeg.wasm is never terminated, and a whole video is held in browser memory twice.**
CONFIRMED.

- `cleanup()` (`audioExtractionService.ts:634`) never calls `ffmpeg.terminate()`. There is no
  `terminate` call in the file at all.
- `_doLoad` builds a new `FFmpeg` on each retry and orphans the previous worker.
- `fetchFile(file)` reads the entire file twice, once for the metadata pass (`:247`) and once for
  extraction (`:474`), into wasm MEMFS.
- There is no abort or timeout on `exec`.
- **Failure:** tab OOM on mobile and low-RAM machines near the 2 GB cap.

**U-9. Download-stream cleanup leaves the store stuck.** CONFIRMED.

- `lib/fileDetail/downloadStream.ts:185-190` closes EventSources and timers, but never resets
  `downloadStore`.
- `stores/downloads.ts:33` then refuses a re-download ("already processing") until the page
  reloads.
- **Fix:** reset or abort the store entry in `cleanup`.
- **Owner:** the playback/rendition work (PLAY). It owns this flow once the server-side transcode
  moves to the engine.

**U-15.** `BulkAudioExtractionModal` and `startBulkExtraction` never run. `bulkVideosToExtract` is
only ever reset (`FileUploader.svelte:122,419`). This is dead code (agent read).

**U-16.** `prepare_upload.py:123-124` stores the client's `extracted_from_video`
(`dict[str, Any]`, `schemas/processing_request.py:198`) into `metadata_important`, with no shape
or size cap. The data is log-scraped in the browser and can be forged (agent read). With U-6 the
engine probe replaces it; delete the field.

**U-19.** PLAUSIBLE (agent read). `stores/recording.ts:70-72` hardcodes `audio/webm;codecs=opus` with
no `MediaRecorder.isTypeSupported`, and Safari before roughly 18.4 throws. `start()` has no
timeslice, so the whole recording stays in memory. L4's live capture should not copy this pattern.

### Backend processing paths v0.8.0 keeps

**U-2. The waveform GET never hits the stored waveform and decodes the whole file inside the API
request.** CONFIRMED.

- **The shape mismatch:**
  - The pipeline and the engine store `waveform_data["waveform_<N>"] = {"data", "samples",
    "duration", "sample_rate"}` (`waveform_generator.py:28-49`; engine path via
    `stored_waveform_from_peaks`).
  - The endpoint's cache check (`api/endpoints/files/waveform.py:74-101`) requires `"waveform"`,
    `"extracted_samples"` and `"expected_duration"`. It always misses.
  - `WaveformPlayer.svelte:70-75` calls `GET /files/{id}/waveform?samples=1000`.
- **What happens on the miss:** the sync handler downloads the object
  (`_download_media_to_temp_file`, `minio_service.download_file`, a whole-object read) and runs
  ffprobe and ffmpeg (`waveform.py:129-166`).
- **Persistence:** the result is written by in-place mutation of a plain `JSONB` column
  (`models/media.py:175`, no `MutableDict`, no `flag_modified`) on a dict that already exists, so
  it is very likely never persisted.
- **Failure:** every waveform view of every file costs a full download plus ffmpeg in an API worker.
- **Also in v0.7.0:** same check in `release/v0.7.0` (`waveform.py:89`).
- **Fix:**
  - The endpoint returns the stored entry, mapped to the response shape.
  - On a missing entry it returns 404 and enqueues engine waveform generation. It never decodes in
    the request.
  - Delete `engine_save.py`'s Python-waveform fallback when the engine waveform is mandatory.
  - Red test: a file with the stored shape must be served with no storage read.
- **Size:** S.
- **Lane:** WF.

**U-4. The status-detail GET runs a global stuck-file scan that writes to the DB.** CONFIRMED.

- `GET /files/{uuid}/status-detail` (`api/endpoints/files/management.py:65`) calls
  `check_for_stuck_files(db, stuck_threshold_hours=1)` at `:89`.
- That function (`utils/stuck_file_recovery.py:30-110`) queries every user's
  processing/pending/error/orphaned files, does a Celery `AsyncResult` per candidate, and commits
  (U-5).
- **Fix:** compute stuck state for the one requested file, read-only. The sweep belongs to the
  recovery beat.
- **Lane:** SH.

**U-5. Stuck recovery promotes a file to COMPLETED on Celery SUCCESS without checking for a
transcript.** CONFIRMED path, PLAUSIBLE trigger.

- `stuck_file_recovery.py:93-98` sets `status = COMPLETED` when
  `AsyncResult(active_task_id).state == "SUCCESS"`.
- `active_task_id` is set for any task that creates a task record (`utils/task_utils.py:131-135`),
  not only the chain's last link. Engine and watch tasks return plain dicts on cancel, supersede and
  error (agent read: `engine_task.py:254-267`, `watch_source_tasks.py:~585`).
- It also bypasses the takedown-aware `apply_processing_status`.
- **Fix:** require the transcript-complete check and route through the status helper.
- **Lane:** SH. Self-healing must not heal into a false COMPLETED.

**U-6. Preprocess still downloads whole files to probe them, and Python ffprobe and exiftool duplicate the
engine's sandboxed probe.** CONFIRMED.

- **The path:**
  - `_preprocess_audio` (`tasks/transcription/preprocess.py:456-480`) downloads the full object
    even on the engine path. Only video has a presigned-URL path (`:383-445`).
  - `_extract_metadata_best_effort` (`:508-548`) falls back to a full download as well.
  - The W2 plan keeps "metadata extraction and the playback rendition" in Python
    (`v080_opt_wave2_plan.md:1035-1037`; W3 table row, `v080_opt_wave3_plan.md:104`).
  - So v0.8.0 as planned ends with Python ffprobe, exiftool (`metadata_extractor.py`, no timeout)
    and the engine's decoder child all parsing the same untrusted file. Only the last one is
    sandboxed.
- **Cheap now:** the child already computes a `StreamProbe` (container, audio stream count, selected
  stream, duration, decoders; `engine/crates/ot-engine-audio/src/decoder.rs:121-132`,
  `protocol.rs:117`).
- **Pull-in:**
  - Extend the probe with tags (`creation_time`, codec names, resolution, per-track
    language/title) and expose it, as a `Probe` RPC or as the first `JobEvent`.
  - Python writes `media_file` fields from it.
  - Delete the Python ffprobe calls and the whole-file downloads.
- **Also:** agent read that `preprocess.py:567-568` can write `duration = None` over a stored
  duration when no stream is found.
- **exiftool:**
  - `metadata_raw` (ExifTool output) feeds the metadata panel. Removing exiftool needs a field
    coverage check, which is UNVERIFIED here.
  - If FFmpeg's container tags cover what the UI shows, `libimage-exiftool-perl` goes. Per #775
    that takes the backend leg from 16 to 7 CRITICAL, because `perl-base` stays in the base image.
- **Size:** M.
- **Depends on:** L1D-M (engine media child) merged; RF-X (package removal).
- **Lane:** MP.

**U-7. A yt-dlp result is read whole into RAM.** CONFIRMED.

- `services/media_download_staging.py:165-168`:
  `upload_file_tuned(file_content=io.BytesIO(source.read()), …)`.
- yt-dlp `max_filesize` is 15 GB (agent read, `media_download_ytdlp.py:33`).
- **Fix:** pass the open file object, as watch import already does.
- **Lane:** ING.

**U-10. No byte or tenant caps on several ingest paths.** CONFIRMED (agent read).

- Watch-source `import_single_file` (`watch_sources/processing.py:~471`): no tenant size check.
- Multipart stitch (`watch_source_tasks.py:~516-535`, `multipart.py:202`): unbounded parts. It also
  runs a 3600 s libx264 re-encode in a Celery worker, which is Python FFmpeg that v0.8.0 does not
  list for removal.
- `put_object` is given the listing size, not the downloaded size.
- MediaCMS `_write_stream` (`protected_media_plugins/mediacms.py:~318-335`): no byte cap.
- Thumbnail fetch (`media_download_thumbnails.py:~110-115`): `requests.get` without `stream=True`
  on a URL from remote metadata.
- yt-dlp: a hardcoded 15 GB, not the tenant limit.
- **Fix:** one shared byte-counting stream wrapper with the tenant maximum and a wall-clock
  deadline.
- **Lane:** ING.

**U-11. The extension tables disagree.** CONFIRMED (agent read).

- `storage_recovery_service.py:72-85` (14 extensions), `watch_sources/processing.py:62-73` (adds
  `.m4v`, `.ts`, `.oga`) and `utils/file_validation.py:100-118` (adds `.aif`, `.wma`, `.mpg`,
  `.ac3`, `.amr`, `.3gp` and more).
- Recovery never re-ingests a `.m4v`, `.ts` or `.wma` that upload accepted.
- The engine sniffs the container and keeps no list (`decoder.rs:27-60`).
- **Fix:** one table, owned by `file_validation`.
- **Lane:** ING.

**U-12. The engine stream leaves the job running after a non-cancel exception.** PLAUSIBLE.

- `engine_client/stream.py:123-143` handles only `EngineCancelledError`.
- If `throttle.on_progress` raises (DB or WebSocket), `finally` stops the watcher but never sends
  `Jobs.Cancel`. The task marks the file failed while the engine job keeps its GPU lease.
- Related (agent read): `file_cleanup_cycle.py:259-260` suppresses a failed `cancel_active_task`
  and purges anyway.
- **Fix:** cancel on every exit except shutdown-detach, and do not purge when the cancel failed.
- **Lane:** SH, or the L2-F owner.

**U-13. A scratch WAV is sent with a stream index.** PLAUSIBLE (agent read).

- `engine_client/request_builder.py:75-101` sends a `scratch_path` already reduced to track N
  (`-map 0:a:N`) and also `audio_stream_index=N`.
- The engine (`ingest.rs:340`) then asks for `0:a:N` on a one-stream WAV, so a non-first track
  fails.
- Reachable only while the scratch-WAV handoff exists. L3-D2 deletes it.
- **Fix:** send 0 for a scratch source.

**U-14. Subtitle burn-in and audio export have no v0.8.0 owner.** CONFIRMED gap.

- `services/video_subtitle_burn.py` and `services/audio_extraction.py`, mixed into
  `VideoProcessingService`, re-encode video and extract audio with Python FFmpeg in Celery.
- `rg` finds neither in any `docs/design/v080_*.md`.
- After L3-A, a redacted download with burned subtitles would be the engine's `Media.Redact` plus a
  second, unsandboxed Python FFmpeg pass.
- **Pull-in:** express both as engine renditions (`Media.Rendition` with a subtitle filter, and an
  audio-only profile) in the playback plan (#1055) and RF-M. That plan is being written in
  `plan-playback` and has nothing committed yet.
- **Size:** M.
- **Lane:** PLAY.

**U-17.** This is the same defect as E-3, found independently. Filed once.

**U-18.** PLAUSIBLE (agent read). `media_download_ytdlp.py:36` falls back to `_VIDEO_SUFFIXES`
(`.mp4 .webm .mkv .avi`). The expected name uses a regex that differs from yt-dlp's
`restrictfilenames`, so audio-only (`.m4a`) and non-ASCII titles can hit `FileNotFoundError`.
**Fix:** glob the work directory, excluding `.part` and temp files.
**Lane:** ING.

**Fail-open routing (agent read).** `engine_routing.py:39-52` treats a `capacity()` error as "the
engine cannot decode" and runs the Python extraction. `:95-111` routes a disabled family to Python
silently. Both go away when W3/RF-X makes the engine the only path. RF-X should delete the
fallbacks, not keep them as a safety net.

**Checked and found consistent.** The waveform rate is 22050 and the resolutions are 500/1000/2000
in both Python and `waveform.rs`. `-map 0:a:N` numbering is the same in `audio_stream.py:43` and
`decoder.rs`.

## 5. What stays (D), one line each

- **v0.9.0:**
  - **1132:** policy and UI; Wave E keeps the privacy invariants. Its erasure bug moves as E-5.
  - **796:** account export; no engine surface.
  - **795:** sign once, after RF-X fixes the final image set. Its scan bug moves as E-6.
  - **775:** an accepted-risk record. It is re-measured once U-6 decides exiftool's fate.
  - **574:** no-go on validation per its own plan.
  - **98:** a compliance re-derive.
- **v0.10.0:**
  - **797:** the import path is `corpus_injection` with no audio. A future "import with audio"
    reuses E-2's `Align` call.
  - **564, 562:** export and LLM templates.
  - **378–382:** LLM providers.
- **v0.11.0:**
  - **1252, 516:** wait on #552.
  - **552:** re-land after v0.8.0, then re-measure the conflict set (§3.1).
- **v0.12.0:**
  - **550:** personas on top of profiles. Its translation finding moves as E-7.
  - **46:** greenfield versioning. Its D2/D3 defects move as E-1/E-2.
  - **20:** analytics UI.
- **v0.13.0:**
  - **561:** design the hook registry on the finished stage graph. Its vocabulary bug moves as E-3.
  - **1347, 1150, 565, 563, 560, 365:** integrations with no engine surface.
- **v1.0.0:**
  - **1136:** owner moved it to the desktop app.
  - **888, 283:** desktop.
  - **879, 48:** macOS runtime; the engine is CUDA.
  - **864:** Helm. Wait for the engine role set (RF-T1). Note on the issue that the chart models
    engine roles.

## 6. Move list (for the coordinator)

### 6.1 Milestone moves

```bash
gh issue edit 624  --milestone v0.8.0   # A: parity fixture gates Wave E re-match and L4-G; fixes E-4
gh issue edit 1384 --milestone v0.8.0   # A: run record is rebuilt in v0.8.0 (RF-NM merged, RF-R4)
gh issue edit 1385 --milestone v0.8.0   # A (part): fault injection for SH + k-NN stats for W5; comment the scope split
gh issue edit 882  --milestone v0.8.0   # C: move, then close when W3/RF-X deletes speaker_assigner.py (reason in §2)
```

Close candidate, at the merge that deletes the Python copies: **#882**, with *"Done by
ot-engine-assemble (L2-D) and RF-NM; the Python copies were deleted by W3/RF-X; the cross-repo
gate is void because diar-native is archived."*

There are no other close candidates in scope.

### 6.2 New bug issues to file

File each on milestone v0.8.0 with the `bug` label plus area labels, following the procedure in
`.github/CLAUDE.md`. Each body cites §3 or §4 of this file.

| Ref | Suggested title |
|---|---|
| E-1 | `fix(transcript): editing a redacted segment saves the masked text over the original` |
| E-2 | `fix(transcript): a segment text edit leaves word timings stale (media redaction mutes the wrong words)` |
| E-3/U-17 | `fix(pipeline): one stage registry; speaker_clustering is unreachable from the reprocess API` |
| E-4 | `fix(speakers): a profile centroid as top kNN hit hides a real speaker match` |
| E-5 | `fix(gdpr): voiceprint erasure reports success when the OpenSearch delete failed` |
| E-6 | `fix(release): security-scan passes a leg the scanner never examined` |
| E-7 | `fix(asr): record which ASR task ran; translated_text is dead` |
| U-1/U-3/U-8/U-15/U-16 | `fix(upload): client audio extraction mislabels AAC as .mp3, drops files over 2 GB, never frees ffmpeg.wasm` (or `refactor(upload): remove client-side ffmpeg.wasm extraction`, per FX-0) |
| U-2 | `fix(waveform): GET never hits the stored waveform and decodes the whole file in the API` |
| U-4/U-5 | `fix(recovery): status GET runs a global stuck scan, and SUCCESS promotes to COMPLETED without a transcript` |
| U-6 | `feat(engine): media probe from the sandboxed child; drop Python ffprobe/exiftool and whole-file downloads` |
| U-7/U-10/U-11/U-18 | `fix(ingest): bound every ingest download by the tenant cap; stream yt-dlp output; one extension table` |
| U-9 | `fix(frontend): download-stream cleanup leaves the download store stuck` |
| U-12 | `fix(engine-client): cancel the engine job on any non-shutdown exit` |
| U-14 | `feat(engine): subtitle burn-in and audio export as engine renditions` |

Backport candidates for v0.7.x, defects that ship today: U-1, U-2, U-3, U-8, U-9.

## 7. Recommended lanes for today

All lanes are cut from `release/v0.8.0`, and every lane writes the red test first.

| Lane | Contents | Size | Depends on | Model / effort | Can start now? |
|---|---|---|---|---|---|
| **WF** | U-2 | S | none (Python + Svelte) | sonnet / medium | yes |
| **FX** | FX-0 decision, then U-1, U-3, U-8, U-15, U-16 (or the deletion); U-9 | S–M | owner FX-0 (default: fix in place if no answer) | sonnet / medium | yes |
| **REL** | E-6 | S | none | sonnet / medium | yes |
| **TXE** | E-1 now; E-2 part 1 (mark words stale, L3-A refuses stale) now; part 2 (`Align`) after RF-AL | S + M | RF-AL for part 2; coordinate with L3-A | sonnet / high | yes (part 1) |
| **SPK** | #624 (fixture via RC-6), E-4, E-5 | M | RC-0 bank, LE-A; ahead of L4-G | sonnet / high | yes |
| **PIPE** | E-3/U-17 stage registry; attribute-dispatch gating | S | before RF-R3 | sonnet / medium | yes |
| **ING** | U-7, U-10, U-11, U-18 | M | none | sonnet / medium | yes |
| **SH** (existing lane) | add U-4, U-5, U-12; #1385 fault-injection item | M | SH lane scope; W5 for load runs | opus / medium | fold into the running SH worktree |
| **MP** | U-6 probe, E-7 task echo | M | L1D-M merged (media child); OW proto rename (touches `engine.proto`) | sonnet / high | after L1D-M |
| **IDX** | #1384 | S | RF-NM (merged) | sonnet / medium | yes |
| **PLAY** (existing plan) | U-14 into the playback plan; U-9 if FX does not take it | M | playback plan, RF-M | — | plan text now |
| **RF-X** (existing) | #882 close-out; delete the `engine_routing` Python fallbacks; exiftool package removal once MP decides | S | W3 deletions | — | — |

**Merge-order notes:**

- **Proto:** MP and E-7 edit `engine.proto`, and so does OW (proto rename). Merge OW first, or put
  E-7 in MP after OW.
- **Recovery paths:** SH and WF both touch recovery and engine_save paths. SH owns `stuck_file_recovery.py`;
  WF only `api/endpoints/files/waveform.py` and the fallback in `engine_save.py`.
- **Media redaction:** TXE part 1 changes what L3-A can trust. Tell the L3-A owner before merging.

## 8. Limits of this review

- None of the CONFIRMED findings was executed. Each lane's first commit is the red test that proves
  it.
- **"Agent read" findings:** U-3 (except the cap), U-10, U-11, U-13, U-15, U-16, U-18 and U-19 were read by a
  sub-review and not re-opened by me. Their line numbers marked `~` are approximate.
- **Not verified:**
  - Whether FFmpeg container tags cover the ExifTool fields the UI shows (U-6).
  - Whether a selective reprocess reaches `enrich` with a restricted list (E-3, second half).
  - The #624 propagation cap at `speaker_matching_service.py:1158`.
- The v0.7.0 milestone (53 open) was not reviewed. Part B.3 of
  `v080_rust_clustering_and_pull_in_plan.md` already lists the four v0.7.0 issues the engine
  touches: #1263, #1206, #1328/#1337 and #1378.
