"""Disk guard of a chunk-index rebuild: refuse when a second copy would cross the high watermark.

A rebuild holds two copies of the chunk index until the retained one is retired (plan section
3.2, step 7, owner D7: refuse below the high watermark).
"""

from __future__ import annotations

from typing import Any

# --------------------------------------------------------------------------------------


def parse_watermark(value: str | None) -> tuple[str, float]:
    """``("ratio", 0.9)`` for ``"90%"``/``"0.9"``, ``("bytes", n)`` for a free-space floor (pure).

    OpenSearch's ``cluster.routing.allocation.disk.watermark.high`` is either a used-space
    ratio/percentage or an absolute free-space value; the default is 90%
    (https://docs.opensearch.org/latest/install-and-configure/configuring-opensearch/cluster-settings/).
    """
    raw = (value or "90%").strip().lower()
    if raw.endswith("%"):
        return "ratio", float(raw[:-1]) / 100.0
    units = {"kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4, "b": 1}
    for unit, factor in units.items():
        if raw.endswith(unit):
            return "bytes", float(raw[: -len(unit)]) * factor
    number = float(raw)
    return ("ratio", number) if number <= 1.0 else ("bytes", number)


def would_cross_high_watermark(
    *, total_bytes: int, used_bytes: int, needed_bytes: int, watermark: str | None
) -> bool:
    """Whether writing ``needed_bytes`` more would put the node past the high watermark (pure)."""
    kind, threshold = parse_watermark(watermark)
    after = used_bytes + needed_bytes
    if kind == "ratio":
        return total_bytes <= 0 or after / total_bytes > threshold
    return total_bytes - after < threshold


TENANT_DISK_SENTENCE = (
    "The move needs a copy of the tenant's search documents, and that copy would put the "
    "OpenSearch disk past its high watermark. Free disk space first."
)


def disk_refusal(client: Any, live_index: str, *, share: float = 1.0) -> str | None:
    """A fixed refusal sentence when a copy of ``live_index`` would not fit, else None.

    ``share`` is the fraction of the index that is copied: 1.0 for a rebuild, the tenant's share
    of the documents for a tenant move (which then answers with its own sentence).
    """
    allocation = client.cat.allocation(format="json", bytes="b") or []
    size_rows = client.cat.indices(index=live_index, format="json", bytes="b") or []
    needed = int(sum(int(row.get("store.size") or 0) for row in size_rows) * share)
    cluster = client.cluster.get_settings(include_defaults=True, flat_settings=True) or {}
    key = "cluster.routing.allocation.disk.watermark.high"
    watermark = next(
        (
            cluster.get(scope, {}).get(key)
            for scope in ("transient", "persistent", "defaults")
            if cluster.get(scope, {}).get(key)
        ),
        None,
    )
    for row in allocation:
        total = int(row.get("disk.total") or 0)
        used = int(row.get("disk.used") or 0)
        if total and would_cross_high_watermark(
            total_bytes=total, used_bytes=used, needed_bytes=needed, watermark=watermark
        ):
            if share < 1.0:
                return TENANT_DISK_SENTENCE
            return (
                "A rebuild needs a second copy of the search index, and that copy would put "
                "the OpenSearch disk past its high watermark. Free disk space first."
            )
    return None
