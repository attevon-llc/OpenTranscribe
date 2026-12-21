---
title: Live capacity
description: How many live transcription sessions a card can serve, why the shipped numbers are provisional, and how to measure your own card with ot-engine-bench live-capacity.
---

Each live engine has a number of **slots**: how many live sessions it serves at once on one card.
One more session is told **No free slot right now**. The slots are engine settings:

| Live engine | Setting | Shipped value |
|---|---|---|
| NVIDIA streaming | `live.max_streams` | `4` on every GPU profile, `0` on `cpu` (counted only once a streaming model set is installed) |
| Parakeet | `live.max_redecode_sessions.parakeet` | `2` on every GPU profile, `0` on `cpu` |
| Whisper | `live.max_redecode_sessions.whisper` | `1` on every GPU profile, `0` on `cpu` |

## The shipped values are mostly provisional

The re-decode slots of the RTX A6000 have been measured (see below); its streaming slots have
not, so like every other profile in `engine/config/profiles/` (`rtx3080ti-12g`, `a10g-24g`,
`l4-24g`, `t4-16g`, `cpu`) it carries `capacity_source = "provisional"`: conservative slot counts derived from the batch measurements of
the RTX 3080 Ti, with the derivation written in `engine/config/defaults.toml`. A derived value can
be too high (sessions fall behind while batch jobs run) or too low (capacity left unused).

The engine says so where you look:

- At start it logs one warning: `live capacity is provisional: ... run ot-engine-bench
  live-capacity --profile <profile> once and keep the operator file it writes`.
- The engine's `GET /healthz` (port 8710, internal network) carries
  `"live": {"capacity_source": "provisional"}`, or `"measured"`.

## Measure your card

`ot-engine-bench live-capacity` finds, for each live engine, the highest number of sessions the
card keeps within the latency bounds **while batch jobs run beside them**, and writes the slots.
Each candidate count is a real engine started on the real card, so run it on the machine and card
that will serve live sessions, with the stack's own engine stopped
(`./opentr.sh stop`) so the two do not share the card.

It runs from a source checkout, because the benchmark binary is not part of the engine image:

```bash
cd engine
cargo build --release -p ot-engine-server -p ot-engine-bench
./target/release/ot-engine-bench live-capacity \
    --profile rtx3080ti-12g \
    --engine-bin ./target/release/ot-engine \
    --operator-file my-engine.toml \
    --mix ../docs/results/benchmark-corpus/load_mix_g5.json \
    --vram nvml:1 \
    --cell-arg=--key --cell-arg=/path/to/live-token-key.pem \
    --engines parakeet,whisper --lag-bound partial=1500 \
    --thresholds ../docs/results/benchmark-corpus/parity_thresholds.json \
    --out runs/live-capacity \
    --write-tune live-capacity.toml
```

| Option | Meaning |
|---|---|
| `--profile` | The shipped profile your card runs (the engine log names it at start). |
| `--operator-file` | Your operator file: where the models are, the secret file and the binds. |
| `--mix` | The `ot-load-mix/v1` file: the batch background and the recordings the live sessions replay. `docs/results/benchmark-corpus/load_mix_g5.json` is the project's; use recordings you are allowed to use. |
| `--cell-arg` | An argument passed to every run of the cell runner; repeatable. The live token flags go here (see below). |
| `--vram` | The card whose memory is sampled: `nvml:<index>`, the same index the engine opens. |
| `--engines` | Which live engines to measure (`nvidia_streaming`, `parakeet`, `whisper`; default all). The streaming engine is measured only when its model set is installed. |
| `--max-sessions`, `--seconds`, `--runs` | Search ceiling (64), length of one run (180 s), and runs per count (2; a count is kept only when every run keeps every bound). |
| `--lag-bound` | A p95 bound on the client-side lag of one event type, for example `partial=1500`, applied to every engine measured. A `partial`'s lag is its transit after the audio arrived (`live.client.partial_transit_ms`), not a word latency. By default a re-decode engine (`parakeet`, `whisper`) holds it to its own cadence plus `live.redecode.partial_lag_slack_ms` (1000 + 500 = 1500 ms as shipped), and the streaming engine does not bound it: its chunk and first-word latency are judged on the engine's own histograms, against the thresholds file's rows for the lookahead it runs at (`live.streaming.*` for lookahead 1, `live.la6.streaming.*` for the shipped 6; a lookahead with no rows is refused). |
| `--batch` | `mix` (default): the mix's batch side runs beside the live sessions, and a run in which it transcribed nothing is an invalid cell, not a count. `none`: the live engine alone, for its per-stage budget on an idle card; such a run is not a capacity. Refusals of batch jobs are reported in each run's measurement (`batch_refusals`) and do not break a live count. Each run keeps the engine's `/metrics` scrape from its start and end beside its measurement (`<run>.before.prom`, `<run>.after.prom`). |

### Live tokens

The sessions that are played need tokens the engine accepts. By default the runner signs them
itself (`--mint local`) with the private Ed25519 key you give it (`--cell-arg=--key
--cell-arg=<pkcs8 pem>`), for an engine whose `live.keys_dir` holds the matching public key as
`<kid>.pub.pem`. Four flags, all passed with `--cell-arg=`, say how:

- `--engine-name <name>`: the token's `eng` claim, which the engine compares with its own
  `live.engine_name`. Default: the `live.engine_name` of the engine configuration, so you rarely
  need it.
- `--origin <origin>`: the `Origin` of the WebSocket handshake. Default: `http://` and the
  address the runner connects to, which the engine accepts as same-origin. Give an origin from
  `live.allowed_origins` if you changed that rule.
- `--ws-url <url>`: where the sessions connect. Default: the engine's own HTTP listener.
- `--mint local` also makes the engine's control calls go to an address nothing answers on
  (`live.control_url` is replaced in the file the runner starts the engine with, never in
  yours), because the application knows no session minted here and would reject the token. The
  run therefore needs no application stack. To drive the whole product instead, use
  `--mint api` with `--api-url` and `--cookie-file`.

The batch background asks for the model reroute policy the application sends by default
(`reroute`), so a mix with `family: auto` or a family the card lacks runs as it does in the
product.

A count is kept only when every bound holds, every session was held and **no session sent a
`degraded` event**: a session the card cannot keep up with stops sending partials and reports
`degraded` instead, so the partials that still arrive stay inside their bound however far behind
the count is.

It writes the result document (`ot-live-capacity/v1`) and every run's files under `--out`, and,
with `--write-tune`, an operator file with the measured slots, `capacity_source = "measured"`,
and the date and command beside them. An engine that cannot keep even one session is written as
`0` slots with the bound that broke, so the file can still be given to the engine; a run that
fails keeps the engines measured before it. Exit codes: `0` done, `1` a run or a file failed, `2`
bad input, `3` an engine could not keep even one session within the bounds.

## Use the result

Keep the file `--write-tune` wrote and give its values to the engine, in one of two ways:

- Layer it as an operator file (`ot-engine serve --operator-file <file>`, the same mechanism the
  engine's other operator overrides use), or
- copy its values into `.env` as engine variables, which override every file:

  ```bash
  OT_ENGINE__LIVE__MAX_REDECODE_SESSIONS__PARAKEET=3
  OT_ENGINE__LIVE__MAX_REDECODE_SESSIONS__WHISPER=1
  OT_ENGINE__LIVE__MAX_STREAMS=4
  OT_ENGINE__LIVE__CAPACITY_SOURCE=measured
  ```

Restart the engine (`./opentr.sh restart-backend --only ot-engine` in a source checkout). The start
warning is gone and `/healthz` reports `"capacity_source": "measured"`. Measure again after you
change the card, the engine's VRAM budget or the models it serves.

## Live sessions beside batch jobs

Live sessions and batch jobs share one card. Three things keep a session's captions and speaker
labels on time while a batch queue runs:

- **Parakeet windows go first.** A live re-decode window has in-flight slots of its own and is
  submitted to the Parakeet scheduler as urgent: it starts at the next encoder batch, ahead of
  the batch audio already queued there, and no batch audio starts while it decodes. It waits at
  most for the encoder batch already on the card. While a session is open, batch also sends only
  `batching.live_open_max_batch` slices to the card at once (per Parakeet model), and each batch
  encoder launch holds at most `scriptrs.live_open_launch_windows` 30 s windows (`1` shipped, six
  without the cap), so that wait is one window's encode. With no session open batch runs uncapped.
- **Live diarization has its own copy of the speaker models.** A batch diarization unit is a whole
  recording and cannot be interrupted. With `live.diar.workspace_mb` above zero (`870` shipped),
  live diarization runs on a second copy of the speakrs models (33 MB of weights, plus the
  workspace it leases) on its own CUDA stream, so a tick never waits for a batch unit; it only
  shares the card's compute. The lease is the copy's measured footprint: on an RTX 3080 Ti
  (2026-12-08) the engine held 868 MiB more at start with the copy than without it, so the copy
  leases 903 MB and `ot-engine config check` counts it in the pinned sum. Set it to `0` to keep one copy of the weights: ticks then queue on the
  batch runner and can wait for the unit in flight (seconds for a long recording). The engine
  refuses to start when the ledger cannot hold the lease; lower it, or set `0`, on a small card.
- **The streaming model loads when live captions start.** The NVIDIA streaming model
  (Nemotron Speech Streaming EN at lookahead 6, 2358 MiB of weights, `live.streaming.weights_mb`)
  is lazy on every profile (`live.streaming.residency`): it loads when the first session opens and
  is given back as soon as the last session ends, or when another model needs the room. Measured on an RTX 3080 Ti (2026-12-13), a cold first session waits about
  1.1 s for the load, plus about 1.2 s for room under batch load. No profile holds it for nobody:
  while a session runs beside file jobs both models are loaded, and once captions stop the card
  goes back to the file model alone. An operator who wants it resident sets
  `OT_ENGINE__LIVE__STREAMING__RESIDENCY=pinned`; `ot-engine config check` then counts its weights
  in the pinned sum. Only the set the engine runs by default is pinned; with both sets installed
  the other stays lazy, and a set whose pinned load fails is left out while the other serves.
- **Live captions work without room for the streaming model.** The streaming model is used only
  when the card has room for it beside the offline Whisper model chosen in the app: the chosen
  model's room is never counted as free (whether it is loaded or not), and a streaming load never
  unloads it, so file transcription keeps its model while live captions run. A session is placed on
  the streaming model of its own language and lookahead only when that model has the room; without
  it, or when the model does not load in time, the session runs on the chosen Whisper model,
  re-decoding windows (`ready.engine_reason` is `streaming_no_room` or `streaming_load_failed`),
  and the status bar names the engine in use (Live: Whisper). The session's token names the chosen
  model (`wm`), so live Whisper decodes and identifies the language on it whatever the last file
  ran on, and never loads a second Whisper model. When files run on Parakeet (Auto or Parakeet in the
  settings) the token also names the chosen Parakeet model: the streaming model leaves room for it
  too, and a session without room re-decodes on Parakeet where it covers the language, on Whisper
  otherwise. On a 12 GB card with Large V3 Turbo chosen the two
  never fit together (6967 MiB committed + 2852 + 2358 = 12177 MiB against an 11908 MiB budget), so
  live captions run on Turbo there; with Small chosen (2191 MiB) both fit.
- **Live memory is reserved, and batch work makes room.** The engine holds
  `live.reserved_streams` × `live.stream_vram_mb` of the card for live sessions from the moment it
  opens the card (4 × 15 = 60 MB shipped; `reserved_streams` is `max_streams` when unset, at most
  every live slot, lowered at start to the slots the engine actually serves). Batch jobs use the
  rest of the budget and can never take it, so that many sessions open even while a batch queue
  fills the card or another process grows. `ot-engine config check` counts the reserve in the
  committed sum. A session beyond the reserve on a full card makes batch work give way, in this
  order, and stops as soon as it fits:
  1. idle models (and workspaces no unit is using) are unloaded, whatever their minimum residency;
  2. every model with batch work halves its batch size, so its next unit needs less memory;
  3. it waits up to `live.yield_wait_ms` (`2000` shipped) for a running batch unit to finish. No
     batch job can take that memory meanwhile, and the unit's memory goes to the session instead
     of being kept for the next unit.

  Nothing running is stopped: every step acts on idle memory or on the next unit. Only when all
  three fail is the session told **busy (vram)**, and the engine logs `live session refused` with
  what was tried (models unloaded, batch sizes halved, how long it waited).
- **Read the effect** on the engine's `/metrics`: `ot_engine_live_chunk_latency_seconds` (a live
  window, queued to answered), `ot_engine_live_diar_tick_seconds` (a live diarization tick), and
  `ot_engine_model_queue_seconds{class="live"}`.

See also [Engine, live sessions](./live-engine.md#live-sessions) and
[Live transcription](../user-guide/live-transcription.md).

## Measured on the RTX A6000

| Date | Card | Measurement | Result |
|---|---|---|---|
| 2026-12-08 | RTX A6000 | `ot-engine-bench live-capacity --profile a6000-48g`, 180 s per run, 2 runs per count, client partial lag p95 bound 1500 ms | Parakeet 2 sessions (3 broke: p95 1842 ms), Whisper 1 session (2 broke: p95 1640 ms). Equal to the provisional values; the profile now says `capacity_source = "measured"` for these two slots |
| 2026-12-08 | RTX A6000 | 2 live sessions of 600 s beside 60 batch files (119,625 s of audio), static control, after live windows were made to skip the batch queue | Batch ran at 86 % of its solo speed (330x against 382x real time). Live first word p95 4.88 s, end of utterance to final p95 3.95 s, speaker label p50 4.6 s, no committed word changed. Live queue wait stayed at 0.5 ms p95; while the batch ran, first word p95 was 5.76 s and it returned to 2.86 s after the batch drained |
| 2026-12-08 | RTX A6000 | Same run with `live.control = "aimd"` (Parakeet budget 500 ms) | Batch ran at 92 % of solo speed, but live first word p95 while the batch ran was 6.93 s against 5.76 s, and end of utterance to final p95 5.20 s against 3.95 s. No better for live, so `static` stays the default |
