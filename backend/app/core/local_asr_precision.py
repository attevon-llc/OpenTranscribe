"""Measured trades of serving a local Whisper model at a reduced precision.

The engine lists which precisions it can serve each model at (``ModelSetStatus.precisions``: FP16
and INT8 on the CUDA lane of a build with the INT8 encoder, FP32 alone on the CPU lane). FP16 is
the default. Choosing INT8 trades accuracy for speed and memory, and the library shows that trade
BEFORE the administrator chooses it, from this one table: a row per (catalog model id, precision)
that was measured against the same model at its default. A model and precision with no row was
not measured, and the UI says exactly that; it never shows a guessed number.

Every row names the dataset, the date and the card it was measured on. Adding a row needs a run
of the same protocol (``docs-site/docs/administration/local-model-precision.md``, "How the trade
is measured"); a row is replaced, never averaged with an older one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Precision = Literal["fp32", "fp16", "int8"]

#: The order precisions are listed in, the default of the CUDA lane first.
PRECISION_ORDER: tuple[Precision, ...] = ("fp16", "int8", "fp32")

_AMI_DEV = (
    "AMI dev, 18 meetings (9.67 h, Mix-Headset, CC BY 4.0), 94,430 reference words; "
    "WER with the repo's normaliser; speed and memory of the whole engine job"
)


@dataclass(frozen=True)
class PrecisionTrade:
    """What a precision costs and saves against the model's default, as measured.

    Attributes:
        wer_delta_pp: Pooled word error rate change in percentage points (positive = worse).
        worst_file_wer_delta_pp: The largest WER change of one file of the set (positive = worse).
        speed_change_pct: Throughput change in percent (positive = faster).
        vram_change_mib: Peak GPU memory change of the engine process in MiB (negative = less).
        dataset: What it was measured on.
        measured_on: ISO date of the measurement.
        hardware: The card it was measured on.
    """

    wer_delta_pp: float
    worst_file_wer_delta_pp: float
    speed_change_pct: float
    vram_change_mib: int
    dataset: str
    measured_on: str
    hardware: str


#: (catalog model id, precision) -> its measured trade against the model's default.
MEASURED: dict[tuple[str, str], PrecisionTrade] = {
    # M-2A item 4 (2026-12-08): INT8 export of turbo vs its FP16 export, both runs deterministic
    # (INT8 run twice, identical WER to six digits). RTFx 224.3 -> 251.5/253.5; process VRAM peak
    # 4612 -> 4164/4132 MiB. Word start times unchanged (median 0 ms, within-100 ms +0.15 pp).
    ("large-v3-turbo", "int8"): PrecisionTrade(
        wer_delta_pp=0.18,
        worst_file_wer_delta_pp=0.64,
        speed_change_pct=12.0,
        vram_change_mib=-450,
        dataset=_AMI_DEV,
        measured_on="2026-12-08",
        hardware="NVIDIA RTX 3080 Ti",
    ),
}


def trade(model_id: str, precision: str) -> PrecisionTrade | None:
    """The measured trade of serving ``model_id`` at ``precision``; ``None`` when not measured."""
    return MEASURED.get((model_id, precision))
