Rows run on this host, which can use GPU 1 only (RTX 3080 Ti); data in
`docs/results/benchmarks/v080/gpum/README.md`, branch `v080/gpum`. The table of this issue names v0.7.0
components (diar-native, CTranslate2); on v0.8.0 the matrix is engine profiles and builds.

Run: `rtx3080ti-12g` whole engine alone and three jobs at once; `gpu.profile = auto` resolves to it on
this card; budgets 7812 (8 GB), 6600 and 6200 with smaller lanes run, 5860 and below refuse ASR;
diarization alone on a 4 GB card's budget runs. `ot-engine config check --deny-pending` passes for
`rtx3080ti-12g` and exits 3 for `a6000-48g`, `a10g-24g`, `l4-24g`, `t4-16g` (27 values each pending a
measurement row) and `cpu` (15).

Blocked: `a6000-48g` (GPU 2 was reserved for other work and in use; GPU 0 is never used); `t4-16g`, `l4-24g`,
`a10g-24g` (no such card; needs an AWS run); Blackwell sm_120 (no card, no profile); arm64 and the engine CPU
build (no aarch64 host; the engine's CPU Whisper is unmerged); multi-GPU routing (needs two cards);
Parakeet rows (models not provisioned in the verified root); item 9 (remote builder capacity; needs ssh to
the builder, not a GPU row). Items 1 to 4 and 6 to 7 of the original table concern v0.7.0 images and stay
blocked on hardware (Graviton, Blackwell, RTX 50) as written; item 5 (`Dockerfile.blackwell` builds on amd64)
is buildable here but a lane may not build images, so it was not run. Rows stay open until those machines run.
