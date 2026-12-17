---
title: Speaker index aliases and consistency repair
description: How the speakers alias points at one versioned OpenSearch index, how the v3 to v4 switch works, and how embedding consistency is repaired
---

The operator procedure is in [Speaker voiceprint upgrade](../configuration/embedding-migration.md).

## Alias-based indices

OpenSearch speaker indices are versioned and addressed through an alias:

- `speakers_v3`: 512-dimension embeddings (`pyannote/embedding`).
- `speakers_v4`: 256-dimension embeddings (WeSpeaker ResNet34-LM) of 0.6.x.
- `speakers_v5`: the current index of 0.7.0 and later. Its voiceprints come from the engine's
  pyannote community-1 speaker model, and the index records that model's fingerprint.
- `speakers`: an alias pointing at the active versioned index. All application code reads and
  writes through it, and it is created automatically on startup.

The two dimensionalities cannot share one HNSW index, so both indices exist while a migration
runs, each with a graph tuned for its size. New embeddings are written to `speakers_v4` while
`speakers_v3` keeps serving reads. Finalizing is one atomic `POST /_aliases` call that removes the
alias from `speakers_v3` and adds it to `speakers_v4`: no copy, no downtime.

The reverse swap is mechanically possible, but `swap_speaker_alias()` has one production caller
(the migration task) and is only passed the v4 index. No endpoint, task or UI swaps back, which is
why the operator page names a backup restore as the only rollback. The relevant functions are
`swap_speaker_alias()` and `get_active_versioned_index()` in the OpenSearch
service layer.

## Embedding consistency repair

A scheduled task detects mismatches between database speaker records and OpenSearch embeddings
and repairs orphaned, missing or stale ones.

- It runs every 10 minutes under a run lease: the check and each repair batch renew it, and only
  the batch that finishes the run releases it, so a running repair is never restarted. A run that
  stops renewing loses the lease after 2 hours.
- Each repair batch carries only its own files' speakers (at most 25 files and 400 speakers), so
  a large library cannot fill Redis with repair messages.
- Files that failed to repair are left out of scheduled checks for 24 hours.
- A manual repair, from Settings, Data & Storage, Speaker Embedding System, retries them.
