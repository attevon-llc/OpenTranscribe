"""Acknowledging a non-commercial licence before a restricted model is downloaded (D4).

A restricted model (``tier == "restricted"``, e.g. CrisperWhisper under CC-BY-NC-4.0) may be
downloaded on a self-hosted deployment, but only after the administrator was shown its licence
and said so: the request must carry ``acknowledged_licence_id`` equal to the entry's SPDX id.
This is the "licence shown at selection" of D4, not the recorded acceptance of D15
(``licence_acceptance``), which belongs to models whose licence the manifest pins by hash.
"""

from __future__ import annotations

from app.core import local_asr_catalog as catalog
from app.core.exceptions import InvalidInputError

NOT_ACKNOWLEDGED_CODE = "licence_not_acknowledged"
NOT_ACKNOWLEDGED_MESSAGE = "Acknowledge the licence of this model before downloading it."


def requires_acknowledgement(entry: catalog.LocalAsrModel) -> bool:
    """Whether ``entry`` is non-commercial weights that need the licence acknowledged."""
    return entry.tier == "restricted"


def require_acknowledged(
    entry: catalog.LocalAsrModel, acknowledged_licence_id: str | None
) -> catalog.LocalAsrModel:
    """Return ``entry``, or raise a 400 ``licence_not_acknowledged``.

    The error is raised for a restricted model whose licence id was not echoed back.
    """
    if requires_acknowledgement(entry) and acknowledged_licence_id != entry.licence_id:
        raise InvalidInputError(
            {"code": NOT_ACKNOWLEDGED_CODE, "message": NOT_ACKNOWLEDGED_MESSAGE}
        )
    return entry
