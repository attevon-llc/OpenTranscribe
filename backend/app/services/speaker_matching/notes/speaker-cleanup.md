# Speaker cleanup: removing a voice (issue #1214)

A speaker's voice is copied into more than its own voiceprint document: every cluster it
belongs to stores a `cluster_<uuid>` centroid (a weighted mean of the members' voiceprints,
profile-linked members counting double), its profile stores a `profile_<uuid>` embedding (a
mean of the members'), and the transcript index planes carry its label. Deleting the speaker
row, or moving it out of a cluster or profile, changes none of those by itself — and the
`ON DELETE CASCADE` on `speaker_cluster_member` erases the only record of which centroids
averaged it in. #1211 fixed this for the file purge alone; every per-speaker path kept the
removed voice inside some aggregate. Split by concern: `speaker_cleanup.py` (capture + reconcile), `speaker_identity_rules.py` (blacklist / cannot-link checks, `record_unassignment`), `speaker_identity_moves.py` (`unlink_from_profile`, `join_cluster_identity`, `detach_from_cluster`).

Every path now does the same two calls around its own write:

```python
impact = capture_speaker_impact(db, [speaker_id], removed=True, reindex=True)  # BEFORE
db.delete(speaker)
db.commit()
raise_if_incomplete(reconcile_speaker_impact(db, impact))  # AFTER commit
```

Callers: `speakers.py` (delete, merge, verify accept/reject/create, profile moves in the
update task), `transcript_segments.py` (orphan cleanup), `speaker_update.py` (auto-profile
and retroactive matching), `speaker_profiles.py` (profile delete), `speaker_clusters.py`
(cluster delete), `speaker_clustering_service` (unassign, split, merge, promote, batch
assign, upload-time clustering, re-cluster), `speaker_matching_service` (profile
propagation), `speaker_embedding_reassignment_task` (segment-reassign voiceprint drift),
`files/reprocess.py` (transcription and rediarize clears), `file_retry.reset_file_for_retry`,
`speaker_merge_task` (the target half) and `file_cleanup_service.purge_media_file`.

The same module is also the ONE implementation of **assignment** bookkeeping (#1233): a path
that ADDS a speaker to a cluster or profile names what it touched in a `SpeakerImpact` and
hands it to `reconcile_speaker_impact` after its commit, exactly like a removal — so
membership rows, `Speaker.cluster_id`, `member_count`, the centroid, the profile embedding
and the speaker's own document's `profile_id`/`display_name` (`relabel_speaker_ids`) agree.

The rules it applies are the product's existing ones, written once:

| After the change | Result |
|---|---|
| The removed speaker's own voiceprint | erased from every speaker index, verified by a survivor count |
| A cluster with 0 members left | row deleted and centroid erased, **promoted or not** (`batch_recluster` rebuilds promoted clusters from profiles; an empty one was listed with nobody in it) |
| A cluster with 1 member | kept, centroid = that member (upload-time singletons are how matching works; `list_clusters` hides them, Re-cluster All only rebuilds groups of 2+) |
| Any other cluster | `member_count` and centroid recomputed, `_update_cluster_centroid(strict=True)` |
| A profile that lost or gained a member | embedding recomputed, `update_profile_embedding(strict=True)` |
| A centroid or profile embedding that cannot be rebuilt | **erased** (absent is rebuilt later; stale is a copy of the removed voice) |
| A file whose segments lost their speaker | `dispatch_transcript_reindex` — chunk, digest and summary rosters rebuilt from Postgres |

- **Failures are returned, never swallowed.** `reconcile_speaker_impact` never raises and
  logs every residual at ERROR; request paths call `raise_if_incomplete`, which raises
  `SpeakerCleanupIncompleteError` (a `SearchIndexError`, so `main.py` answers **503** with the
  fixed `CLEANUP_INCOMPLETE_MESSAGE` — no driver text). Background and bulk paths (merge
  task, update task, retry, reprocess) keep going and report `status: partial` or the log.
  The change itself has committed either way; the 503 says the cleanup did not finish.
- **Capture BEFORE the write, reconcile AFTER the commit.** After the delete, Postgres can no
  longer say which clusters held the speaker; before the commit, a rollback would leave the
  aggregates rebuilt for a change that never happened.
- **And commit right after the writes.** A link flushed but not committed holds the speaker's
  row lock, and a merge's `DELETE FROM speaker` of that row waits on it. The label task's
  `_update_profile_embedding` once flushed, ran the privacy and impact reads, and committed
  inside the rebuild. Its callers now read first and it commits before the rebuild
  (`tests/unit/speakers/test_speaker_profile_assignment_lock_scope.py`).
- **A merge is split in two on purpose.** The endpoint rebuilds the SOURCE's clusters and
  profile synchronously but does not erase its voiceprint — `process_speaker_merge_background`
  reads it to average into the target, then `_reconcile_speakers_after_merge` rebuilds the
  target's side and verifies the source document is gone.
- **Deleting a profile restores labels.** A linked speaker carries the profile's name as its
  display name (`speaker_profile_rename`'s invariant), so members whose display name *is*
  the profile's name get it cleared and the chunk plane is told through
  `SpeakerRenameTracker`; a name the user set to something else survives. A cluster labelled
  with the profile's name loses the label.
- **A reindex that could not be queued is a residual** (#1233). `_reindex_files` calls
  `search/reindex_dispatch.queue_transcript_reindex`, which returns `QUEUED`,
  `ALREADY_PENDING` (the debounce window already holds the reindex this change needs) or
  `FAILED`; only `FAILED` becomes a `transcript_index` residual. `dispatch_transcript_reindex`
  is the bool view of the same call for callers that only ask "queued now?". A failed
  publish also releases the debounce claim it took — keeping it told every later mutation
  of that file, for the whole window, that a reindex nobody queued was pending.
