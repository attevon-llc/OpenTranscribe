"""Which PCI card does the engine hold memory on, as the card's own bus id.

Imported as ``from tests.fixtures.engine_placement import ...``; not named ``test_*``, so never collected.

``nvidia-smi``'s ``index`` is relative to the process that asks: the gate runs inside a container
that was given ONE card, where that card is index 0 whatever its place on the host. A check that
compares ``index`` with the host's card number then reports GPU 0 (a forbidden card) for an engine
on card 1. The bus id (``00000000:04:00.0``) is the same on the host and in the container, and it
is the form the engine is configured with (``OT_ENGINE__GPU__DECLARED`` / ``..._FORBIDDEN``).
"""

from __future__ import annotations

import csv
import io
import json


def _normalise(bus_id: str) -> str:
    """``00000000:04:00.0`` for any case or width of the domain nvidia-smi prints."""
    domain, _, rest = bus_id.strip().lower().partition(":")
    return f"{domain.zfill(8)}:{rest}"


def engine_card_bus_ids(gpus_csv: str, apps_csv: str, engine_pids: set[str]) -> set[str]:
    """The bus ids of the cards on which one of ``engine_pids`` holds a CUDA context.

    Args:
        gpus_csv: ``nvidia-smi --query-gpu=pci.bus_id,uuid --format=csv,noheader``.
        apps_csv: ``nvidia-smi --query-compute-apps=pid,gpu_uuid --format=csv,noheader``.
        engine_pids: Host pids of the engine container's processes.
    """
    bus_by_uuid = {
        row[1].strip(): _normalise(row[0])
        for row in csv.reader(io.StringIO(gpus_csv))
        if len(row) == 2
    }
    return {
        bus_by_uuid[row[1].strip()]
        for row in csv.reader(io.StringIO(apps_csv))
        if len(row) == 2 and row[0].strip() in engine_pids and row[1].strip() in bus_by_uuid
    }


def declared_bus_ids(declared: str, forbidden_json: str) -> tuple[str, set[str]]:
    """The engine's configured card and its forbidden cards, normalised the same way."""
    forbidden = json.loads(forbidden_json) if forbidden_json.strip() else []
    return _normalise(declared), {_normalise(b) for b in forbidden}
