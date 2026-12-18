# services/speaker_matching/ — implementation of `SpeakerMatchingService`

`speaker_matching_service.SpeakerMatchingService` is the one public entry. It keeps `__init__`,
the privacy/tenant gate (`_scope_gate`, `_voiceprints_allowed`, `_media_file_org_id`) and
`get_confidence_level`, and binds every other method from here as a class attribute. Each
module holds plain functions taking the service as `self`; callers and `patch.object` on the
class are unchanged.

| Module | Concern |
|---|---|
| `thresholds.py` | `ConfidenceLevel`, `MATCHING_ORIGIN_TASK` |
| `match_queries.py` | voiceprint -> known speakers / profiles (read-only) |
| `profiles.py` | assigning a speaker to a profile, profile occurrences |
| `processing.py` | per-file entry point (`process_speaker_embeddings_native`) and the per-speaker match-or-store step |
| `match_handling.py` | applying a found / not-found match: user corrections that block it, the origin record it leaves, voiceprint store, profile centroid blend |
| `propagation.py` | spreading a profile assignment to similar speakers |
| `match_storage.py` | speaker-to-speaker match pairs: kNN query, stored rows |

Mock targets: `add_speaker_embedding` is imported into `match_handling`; `find_matching_speaker`
into `match_queries` AND `match_storage` (patch both when a flow crosses them);
`embedding_mode_service.voiceprint_model_id` is called through its module so one patch covers
all three callers. Tenant/privacy gating is verbatim: every public entry still goes through
`_scope_gate` / `_voiceprints_allowed`; OpenSearch scores convert via `app.utils.cosine_space`.

Detail lives in the notes directory `backend/app/services/speaker_matching/notes/`: speaker-cleanup, unassigning-blacklist, label-privacy-identity-source. Read the one for the area you touch.

## ⚠️ Removing a voice: `speaker_cleanup.py` is the only implementation (issue #1214)

A speaker's voice is copied into more than its own voiceprint document: each cluster stores a `cluster_<uuid>` centroid, its profile a `profile_<uuid>` embedding, and the transcript index planes carry its label. Deleting a speaker row, or moving it out of a cluster or profile, changes none of those by itself, and `ON DELETE CASCADE` on `speaker_cluster_member` erases the only record of which centroids averaged it. Split by concern: `speaker_cleanup.py` (capture + reconcile), `speaker_identity_rules.py` (blacklist / cannot-link checks), `speaker_identity_moves.py` (`unlink_from_profile`, `join_cluster_identity`, `detach_from_cluster`).

Every path that deletes a speaker or moves one in or out of a cluster or profile does the same two calls around its own write:

```python
impact = capture_speaker_impact(db, [speaker_id], removed=True, reindex=True)  # BEFORE
db.delete(speaker)
db.commit()
raise_if_incomplete(reconcile_speaker_impact(db, impact))  # AFTER commit
```

- **Capture BEFORE the write, reconcile AFTER the commit** (after the delete Postgres can no longer say which clusters held the speaker; before the commit a rollback would leave aggregates rebuilt for a change that never happened). Commit right after the writes: a flushed link holds the speaker's row lock and blocks a merge's `DELETE`.
- **Failures are returned, never swallowed.** `reconcile_speaker_impact` never raises and logs residuals at ERROR; request paths call `raise_if_incomplete` (`SpeakerCleanupIncompleteError`, answered 503 with a fixed message); background paths report `status: partial`.
- Assignment bookkeeping (#1233) uses the same `SpeakerImpact` hand-off. A centroid or profile embedding that cannot be rebuilt is **erased** (absent is rebuilt later; stale is a copy of the removed voice). Empty cluster: deleted, promoted or not; one member: kept.
- A merge is split in two on purpose (the endpoint rebuilds the source's side; `process_speaker_merge_background` averages into the target, then verifies the source document is gone). Deleting a profile clears labels that were its name.
- A reindex that could not be queued (`FAILED`) is a residual; a failed publish releases its debounce claim.
- Autoflush is off: flush before a rebuild that must see a new `profile_id`.

Rules table, caller list and mock-target detail: note speaker-cleanup.

## ⚠️ Unassigning: the section is no longer that person (issue #1233)

`speaker_identity_moves.detach_from_cluster` removes both membership representations, unlinks the cluster's promoted profile, and (default `blacklist=True`) records cannot-link against every remaining member plus a profile blacklist row; the cluster and profile remain for everyone else. **Every assignment path honours the blacklist** via `speaker_blocked_from_cluster` / `speaker_blocked_from_profile` (or `blocked_profile_names` for name-based paths): upload clustering, re-cluster phases, retroactive matching, batch verify, merge, propagation, LLM speaker ID, `app/scripts/batch_speaker_matching.py`. Only a single-speaker explicit action (`lift_profile_blacklist`; `override_unassignment` with more than one speaker is a `ValueError`) lifts it. Bulk actions REPORT what was skipped (`blocked_speaker_uuids`). **An automatic path never overwrites an identity a speaker already has** (`has_other_identity`). A correction survives a re-run of the file (`speaker_correction_carryover`). Deleting a cluster and `blacklist: false` record nothing. Full path-by-path table: note unassigning-blacklist.

## ⚠️ A speaker's label comes from a human or a voiceprint, never from an LLM (owner decision 2026-10-12)

The canonical label (`utils/speaker_labels.canonical_speaker_label`) is **(a)** `display_name` (typed or verified by a human) or **(b)** a `suggested_name` whose `suggestion_source` is in `EMBEDDING_SUGGESTION_SOURCES` (`voice_match`, `profile_match`) at `confidence >= 0.75`, else the diarizer label. An LLM suggestion (`llm_analysis`) is shown with its confidence and nothing more; accepting it writes `display_name`.

- **Allow-list on provenance, fail closed.** An unlisted source (`llm_analysis`, `metadata_hint`, `user_skipped`, a new producer, or none) never reaches the label; `test_speaker_label_provenance.py::test_every_source_the_app_writes_is_classified` fails on an unclassified literal.
- **Pass the source at every call site**, or use `canonical_speaker_label_for_row`; a raw-column query must select `Speaker.suggestion_source` too.
- The chat roster finds a speaker through `suggested_name` only when a voiceprint wrote it. The LLM task never overwrites a voiceprint suggestion.
- **A voiceprint-derived name obeys the privacy switch (#1280):** `canonical_speaker_label_for_row(row, db=None)` leaves it out while the file's voiceprints are off. Every printer of a label goes through it; in a response, redact first, decorate second.
- **Every writer of `Speaker.display_name` / `profile_id` records who wrote it (`speaker.identity_source`)** ONLY through `utils/speaker_identity_source.py`, and before a rename tracker computes its "after" label. Voiceprint paths record machine, a person's action records human; `tests/unit/speakers/test_speaker_identity_source_discipline.py` is an AST gate and `test_speaker_provenance_never_indexed.py` fails if an index or prompt builder names the provenance columns. A purge reverts machine identities and never touches human/NULL ones.
- Existing indexes were corrected by `services/speakers/speaker_label_backfill.py` (an arm of `search_index_maintenance`); legacy rows with no source were stamped by migration `v439` only where Postgres proves a voiceprint, everything else falls to the diarizer label.

Provenance record (`identity_source_at/_user_id/_detail`, `suggestion_detail`, `speaker_identity_event`), label resync (`services/privacy/label_reindex.py` + `tasks/privacy/privacy_label_resync_task.py`) and backfill detail: note label-privacy-identity-source.

## Speaker embeddings: `ot-engine` is the only extractor (v0.8.0)

No Python process loads an embedding model. Voiceprints come from `ot-engine` `Embed` (`tasks/speakers/speaker_embedding_task.py`, `services/speakers/voiceprint_extractor.py`); an upgrading v3/v4 install reaches v5 through `services/voiceprint_upgrade/` and `tasks/voiceprint_upgrade/`. The 10 s window rule (repeat-fill short clips, evenly spaced tiles for long ones, at most 60) is the engine's (`engine/crates/ot-engine-diar/src/embed.rs`); `scripts/bench/speaker_bank/windows.py` restates it and `test_speaker_bank_windows.py` pins the constants.
