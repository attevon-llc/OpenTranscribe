"""The bundled Grafana dashboards are well formed and query only metrics something exports."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DASHBOARDS = sorted((ROOT / "monitoring" / "grafana" / "dashboards").glob("*.json"))
BACKEND_PREFIXES = ("http_", "db_", "pipeline_", "celery_", "cache_")
# Metrics the maintained exporters publish (postgres, redis, cAdvisor, node), not our code.
EXPORTER_PREFIXES = ("pg_", "redis_", "container_", "node_")
KNOWN_DATASOURCES = {"prometheus", "opentranscribe-pg"}
_NOT_METRICS = {"sum", "rate", "histogram_quantile", "by", "le", "irate", "avg", "max", "min", "or"}


def _panels(dash: dict) -> list[dict]:
    return [p for p in dash["panels"] if p["type"] != "row"]


def _metric_names(expr: str) -> set[str]:
    expr = re.sub(r'"[^"]*"', '""', expr)
    return {
        t
        for t in re.findall(r"[a-zA-Z_:][a-zA-Z0-9_:]*", expr)
        if "_" in t and t not in _NOT_METRICS and not t.startswith("container_label")
    }


def _backend_source() -> str:
    return "\n".join(p.read_text() for p in (ROOT / "backend" / "app").rglob("*.py"))


def test_dashboards_present():
    names = {p.stem for p in DASHBOARDS}
    assert {"opentranscribe", "product", "pipeline-stages", "load"} <= names


def test_dashboard_structure():
    uids = []
    for path in DASHBOARDS:
        dash = json.loads(path.read_text())
        uids.append(dash["uid"])
        ids = [p["id"] for p in dash["panels"]]
        assert len(ids) == len(set(ids)), f"{path.name}: duplicate panel ids"
        for panel in _panels(dash):
            assert panel["datasource"]["uid"] in KNOWN_DATASOURCES, f"{path.name}: {panel['title']}"
            for target in panel["targets"]:
                assert target["datasource"]["uid"] == panel["datasource"]["uid"]
    assert len(uids) == len(set(uids))


def _unexported() -> list[str]:
    source = _backend_source()
    missing = []
    for path in DASHBOARDS:
        for panel in _panels(json.loads(path.read_text())):
            for target in panel["targets"]:
                for name in _metric_names(target.get("expr", "")):
                    base = re.sub(r"_(bucket|sum|count)$", "", name)
                    if name.startswith(EXPORTER_PREFIXES) or not base.startswith(BACKEND_PREFIXES):
                        continue
                    if base not in source:
                        missing.append(f"{path.name}: {name}")
    return missing


def test_queried_metrics_exist():
    assert len(DASHBOARDS) >= 4
    assert _unexported() == []
