Measured on the v0.8.0 Rust engine, RTX 3080 Ti (GPU 1; data in
`docs/results/benchmarks/v080/gpum/README.md`, branch `v080/gpum`). The hybrid mode this issue asked
about is gone; what low VRAM delivers now is set by `[gpu] vram_budget_mb` and Whisper's lane size
(`models.whisper-large-v3-turbo.native.lane.groups`, default 8).

- **8 GB (budget 7812): the whole engine runs at the same speed as the 12 GB profile**, same 6054 MiB
  process peak, no refusal, with three jobs at once. The minimum at the default lane is between
  7000 (refused) and 7200 MiB (runs).
- **Smaller lanes lower the floor:** 4 groups runs at 6600 (peak 5440 MiB; 10 to 30 percent slower alone,
  about 1.6 times slower when three jobs share it), 2 groups runs at 6200 (peak 5114 MiB; 1.5 to 1.8
  times slower alone, 2.3 times shared). 5860 (a 6 GB card) refuses ASR at every lane size.
- **Diarization alone runs on a 4 GB card's budget** (3716 with the PCM arena off, process peak
  3048 MiB, 3 s for a 17-minute file). A 4 GB tier with ASR does not exist: Whisper needs more than
  1.8 GiB beyond the 4033 MiB pinned at start even with 2 groups.
- **Refusals** reach the client as `RESOURCE_EXHAUSTED (queue_full)` after the 30 s load wait, with no log
  line about VRAM, after the file's diarization has already run. `ot-engine config check` calls every
  one of those budgets valid. Both should change (README, "Engine findings").

No 4 GB card exists on this host; the 4 GB and 6 GB rows are budget simulations of the card's usable
memory (the card minus 380 MiB). The 4 GB ASR tier is therefore refused, not built; if wanted it is a
new lane (a smaller or quantised Whisper), not a measurement.
