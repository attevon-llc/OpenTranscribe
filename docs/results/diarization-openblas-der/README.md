# OpenBLAS and diarization DER (issue #721)

Historical (v0.6.x): this measured the Python-era `diar-server` sidecar and its scripts, all removed
in v0.7.0. It is kept as a record of the result only.

## Purpose

`diar-server` linked whatever OpenBLAS the host image provided. Upstream reported that an OpenBLAS
change on linux/arm64 moved AMI-16 full DER from 13.8 % to 48.7 %. We measured whether the Debian
trixie library (0.3.29) differed from the one upstream validated (0.3.26) and shipped the validated
library beside the binary.

## Result

The defect did not reproduce on either architecture we could execute. Measured 2026-09-05 with
`DIAR_MODE=cpu`, a 600 s two-speaker clip scored against hand labels. On native aarch64 (Apple M2
Max), 0.3.29 also measured 0.0669 DER, identical to the control, with bit-identical segments; a
2,016-case `cblas_?gemm` probe found 0 mismatches. Graviton3/4 (SVE kernels) could not be tested.

| Arm | OpenBLAS actually mapped | segs | spk | DER(0.25) | DER(0) | JER |
|---|---|---|---|---|---|---|
| A: shipped, before the fix | 0.3.29 | 90 | 2 | **0.0669** | 0.0913 | 0.0729 |
| B: control | 0.3.26 | 90 | 2 | **0.0669** | 0.0913 | 0.0729 |
| A': shipped, after bundling | 0.3.26 (bundled) | 90 | 2 | **0.0669** | 0.0913 | 0.0729 |
| Collapsed control (one speaker) | none | 90 | 1 | 0.3301 | 0.3570 | 0.6449 |

The collapsed control shows the metric can move. Bundling was therefore insurance against unpinned
version drift, not the repair of an observed regression.
