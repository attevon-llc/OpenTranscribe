---
title: "How task recovery works"
description: "How task recovery works"
---

Part of [configuration/environment-variables](../configuration/environment-variables.md).

## Task Recovery

A periodic health check (every 10 minutes) and a startup recovery pass reclaim work whose worker
died. They never fail, or dispatch a second copy of, a transcription that is only **waiting** for
a worker — for example while GPU workers are scaled to zero, paused, or behind a long backlog.

Each transcription run carries two markers in Redis:

- a **queued** marker, set when the pipeline is published and whenever a stage hands the run back
  to the queue;
- a **lease** (heartbeat), refreshed by a worker while it is executing a stage, which also records
  which broker message holds it.

A run is treated as dead only when it has neither — its worker stopped heartbeating, or its
message is gone from the queue. When recovery does retry a file, it cancels the old run, and a
stage that picks up a run which has since been replaced exits without doing any work. If Redis
cannot be read, recovery leaves transcriptions alone.

### When a worker dies mid-transcription

A worker killed while it holds a stage (out of memory, SIGKILL at the end of a container's stop
grace period, node loss, container restart) used to leave that stage's message in the broker's
*unacked* set until the 6 h visibility timeout, and recovery then marked the file **failed**. Now
an **orphan reaper** runs every minute:

- If the stage's message is still in the broker, it is put back at the **head** of its queue (so
  the file keeps its place ahead of newer submissions) and removed from the unacked set, so it is
  never redelivered as a duplicate later. The file stays in processing throughout.
- If the message is gone too (a cold shutdown's cancel drops it on Redis), a replacement run is
  dispatched at retry priority.

A worker loss is noticed within one lease TTL plus one sweep — about 2.5 minutes by default.
Infrastructure requeues are counted per file, separately from the admin retry limit, and a file
that keeps killing workers fails with *"interrupted ... after several automatic retries"* once
`TRANSCRIPTION_MAX_INFRA_REQUEUES` is spent.

A stage of a file that is being cancelled is never put back; its delivery is dropped and the
cancellation backstop resolves the file. Every other late-acknowledged task (utility, CPU and
enrichment tasks, and countdown tasks a worker was holding until their time) has no lease, so
the reaper puts it back once no live worker has reported holding it for
`BROKER_ORPHAN_UNTRACKED_STALE_SECONDS` after delivery or after its ETA. A task the
worker-loss replay sweep already tracks is left to that sweep.

```bash
TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS=15   # Default: 15 — lease refresh
TRANSCRIPTION_HEARTBEAT_TTL_SECONDS=90        # Default: 90 — detection latency for a dead worker
BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS=60       # Default: 60 — how often the reaper runs
BROKER_ORPHAN_STALE_SECONDS=120               # Default: 120 — grace for a delivery not yet started
TRANSCRIPTION_RECLAIM_GRACE_SECONDS=120       # Default: 120 (never below the TTL) — a run this young is never reclaimed
BROKER_ORPHAN_UNTRACKED_STALE_SECONDS=600     # Default: 600 — grace for a non-transcription delivery
BROKER_ORPHAN_MAX_REQUEUES=5                  # Default: 5 — worker losses per non-transcription message
TRANSCRIPTION_MAX_INFRA_REQUEUES=5            # Default: 5 — worker losses per file before it fails
TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD=3 # Default: 3 — for the poison-file alert gauge
```

**Keep `CELERY_VISIBILITY_TIMEOUT` at 6 h.** Redis has no per-message lease, so that one value
applies to every late-acknowledged task however long it legitimately runs; lowering it re-runs
live work. Recovery no longer depends on it.

### Failures: permanent vs transient

Every processing failure is sorted into one of two classes:

- **Permanent** — the input is unusable: corrupt or undecodable media, no audio track, no
  speech, an empty or too-short file, an unsupported format, DRM/encrypted content. The file
  fails at once with that reason and is never retried automatically.
- **Transient** — the infrastructure failed (out of memory, a lost connection, a timeout, a
  worker that died) or the cause is unknown. The file is put back in the queue within minutes,
  with exponential backoff and jitter, **ahead of files submitted after it**, until the admin's
  *max retries* setting (Settings → Task Health Monitor) is used up. Only then does it fail, with a
  reason that says it was interrupted and retried.

Celery's own shutdown settings: `CELERY_WORKER_SOFT_SHUTDOWN_TIMEOUT` (default 30) and
`CELERY_WORKER_SOFT_SHUTDOWN_ON_IDLE` (default true) apply to a **cold** shutdown (SIGQUIT) only;
a plain SIGTERM is a warm shutdown that waits for running tasks without limit, so give worker
containers a stop grace period longer than your longest stage. Prefer the warm shutdown: on the
Redis broker a cold shutdown's cancel acknowledges (drops) the running stage's message, and the
file then waits for the reaper to re-dispatch it.

```bash
# Longest a transcription may wait in the queue before its message is treated as lost
TRANSCRIPTION_QUEUE_MAX_WAIT_SECONDS=604800   # Default: 7 days


# Longest a transcription may RUN, measured from when a worker started it (not from upload)
TASK_MAX_DURATION_TRANSCRIPTION_SECONDS=3600  # Default: 3600
# Budget for other task types, which record their start when they begin running
TASK_MAX_DURATION_DEFAULT_SECONDS=1800        # Default: 1800

# How long a task must go without an update before the health check considers it
TASK_RECOVERY_STALENESS_SECONDS=300           # Default: 300
# ...and before startup recovery considers it orphaned
TASK_RECOVERY_ORPHANED_HOURS=1                # Default: 1
```

An invalid value (non-numeric, or below 1) logs a warning and falls back to the default. The
values are read when a worker starts, so restart the workers after changing them.

### Tasks whose worker dies

When a worker is killed mid-task (out of memory, SIGKILL, node loss), Celery can't hand the
task to another worker. Most tasks are acknowledged as soon as a worker receives them, so the
message is gone. A task that acknowledges late waits in the broker until the visibility
timeout (6 h). So the tasks that are safe to run twice (speaker attributes, speaker
clustering, analytics, waveform, thumbnail, playback rendition, search indexing, file facts,
summary, topics, LLM speaker identification) record themselves while they run and send a
heartbeat. A sweep every two minutes re-sends any whose heartbeat has lapsed, under the same
task id, and gives up (marking the task failed) after a set number of re-sends, so a task
that kills its worker every time can't loop. Transcription is never re-sent this way.

```bash
# Heartbeat refresh interval, and how long a worker may go silent before its tasks are re-sent
TASK_HEARTBEAT_INTERVAL_SECONDS=30   # Default: 30
TASK_HEARTBEAT_TTL_SECONDS=120       # Default: 120 (must exceed the interval)
# How many times one task is re-sent after losing its worker before it is failed
TASK_REPLAY_MAX_ATTEMPTS=2           # Default: 2 (0 = never re-send)
# Records older than this are dropped instead of re-sent
TASK_REPLAY_MAX_AGE_SECONDS=86400    # Default: 86400
```

`MINIO_KMS_AUTO_ENCRYPTION` is `on` unless `.env` sets it, so the bundled object store needs a valid
`MINIO_KMS_SECRET_KEY` to start. A production deployment refuses to start with it `off` unless
`ALLOW_UNENCRYPTED_OBJECT_STORE=true` is also set. The opt-out is for installs that knowingly keep
objects unencrypted (for example when encryption is provided by the disk or storage layer) and
needs both lines, `MINIO_KMS_AUTO_ENCRYPTION=off` and `ALLOW_UNENCRYPTED_OBJECT_STORE=true`; it
does nothing else. **Back up `MINIO_KMS_SECRET_KEY`**: if it is lost,
every object encrypted with it is permanently unreadable. Development stacks and installs using an
external object store (`STORAGE_BACKEND` other than `minio`) are not checked.
