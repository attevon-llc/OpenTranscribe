# services/voiceprint_upgrade — the v3/v4 → community-1 voiceprint upgrade

The executable design is the v0.8.0 speaker-embedding cutover design notes (sections 1 and 4); this file is
what you must know before changing the package. Admin guide (no rollback):
`docs-site/docs/operations/upgrading-to-0-7-0.md`.

## The alias timeline

| Moment | `speakers` alias | legacy `speakers_v3` / `_v4` / `_v3_backup` |
|---|---|---|
| fresh install | `speakers_v5` | never created |
| first 0.8.0 boot on 0.7.x | moved to `speakers_v5` in one `_aliases` request | untouched; read by the run by CONCRETE name |
| run open | `speakers_v5` (profiles appear as they migrate) | read only |
| run `complete` | `speakers_v5` | deleted by `finish.py` |

`speakers_v5` `_meta.migrated_from` (written before the alias moves) is the only record of the
source index once the alias has moved. No matching gate exists: an unmigrated profile simply has
no document in v5.

**A new voiceprint recipe reuses the same run** (FU-25, `retire.py`). The pin
`SPEAKER_EMBEDDING_MODEL.model_revision` is `<repository>@<revision>+<recipe>` (the engine's
`ot-engine-diar` `recipe.rs`). When v5 `_meta.model_revision` is another identity, boot detection
clones v5 to `speakers_v5_retired` (write block, clone, unblock), empties v5 in place (the alias
never moves) and re-pins its `_meta` with `migrated_from = speakers_v5_retired`. The run reads the
retired copy as a `v4`-kind source (same 256-d layout) and `finish.py` deletes it with the legacy
indexes; erasure covers it (`speaker_embedding_indices`). A complete run from v3/v4 does not
block a retired copy that exists. Never add a second re-embed path for a recipe change.

## Start, phases, single flight

- **Start:** `detect.detect_and_start`, called once per boot window by
  `app/startup/maintenance._run_voiceprint_upgrade_detect`. Something to migrate = v5's
  `migrated_from` or any legacy index present; never `media_file.embedding_mode` (DV-3). A
  `complete` run means done. `create_run_if_absent`'s one-open-run partial unique index makes a
  second replica read the first run; only a NEW run gets a step (an open one has its chain, or the
  watchdog requeues it). Services send the step by name (`control.STEP_TASK`), never import tasks.
- **Phases:** `prepare → embed_1 → rebuild_profiles_1 → embed_2 → rebuild_profiles_2 → embed_3 →
  rebuild_clusters → rematch → catchup → verify → finish → complete` (`vocab.Phase`). Each
  `voiceprint_upgrade.step` does one unit and re-enqueues itself with a countdown from the throttle;
  a run-scoped Redis lease keeps one chain per run.
- **Engine:** every vector comes from `engine_client.embed.embed_items` over the one
  `EngineClient`; errors are `engine_client.errors.EngineError` and the §1.3 table maps their
  `status`. A fingerprint that is not v5's `_meta.model_revision` pauses the run
  (`engine_model_changed`); vectors of two models never share v5 (`opensearch_service/speaker_space`
  refuses them at every writer too).

## Privacy invariants (red-first tests in `tests/unit/test_vpu_*`)

- **P1** scope = speakers with a document in the source index, policy allowing voiceprints, consent
  not declined (composite aggregation, one `INSERT … SELECT unnest` per page).
- **P2** re-checked per file in each step's read phase; **P3** re-checked after the v5 write, and a
  speaker that now fails has its new document deleted.
- **P4** averages go through `reconcile_speaker_impact` (declined files excluded); **P5** writes go
  through `bulk_add_speaker_embeddings_v4` (the privacy backstop), never a raw `client.bulk`;
  **P6** trashed and quarantined files are included and stamped.
- **Legal holds (O-2 pending, fail closed):** `held.unmigrated_held_voices` covers held speakers,
  held profile centroids AND held cluster centroids (`cluster_<uuid>`, the rule erasure keeps by,
  `erasure_receipt.capture_queries.held_voices`); any gap pauses with `held_voiceprints_unmigrated` and the
  legacy indexes stay.
- An erasure closes the subject's open reviews, and the erasure receipt counts the ones left
  (`pg.speaker_identity_review.open`), so a survivor keeps the erasure deferred and retried.

## Rules that are easy to break

- **The upgrade is not a post-processing task.** It never reports through
  `services/files/post_processing_status.py`; per-file progress would light a card for every migrated
  file. Progress is an aggregate with no file identity (WebSocket allowlist).
- **Session lifetime:** read session → engine and OpenSearch with no session → write session.
  `embed_file.plan_file` / `run_embed` / `write_vectors` take no session.
- **Maintenance guards:** while `control.upgrade_in_progress(db)`
  Re-cluster All answers 409 `voiceprint_upgrade_running`; profile sync, the orphan sweep and
  retention run.
- **Never auto-relabel:** disagreement, low confidence, low quality and missing media become
  `speaker_identity_review` rows; numbers stored there are RAW cosine.
- **Logs never carry a storage key:** engine and storage failures log the status or the error
  class, never the error's own text.
