"""The bundled Grafana dashboards are well formed and query only metrics something exports."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DASHBOARDS = sorted((ROOT / "deploy" / "monitoring" / "grafana" / "dashboards").glob("*.json"))
# Metrics the maintained exporters publish (postgres, redis, cAdvisor, node), not our code.
EXPORTER_PREFIXES = ("pg_", "redis_", "container_", "node_")
# A queried metric that is neither an exporter's nor named in the backend source needs an entry
# here with the reason it is legitimate; there is no prefix that exempts a name from the check.
ALLOWED_UNEXPORTED: dict[str, str] = {}
KNOWN_DATASOURCES = {"prometheus", "opentranscribe-pg", "jaeger"}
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


def _unexported(dashboards: list[Path] | None = None, source: str | None = None) -> list[str]:
    """Every queried metric that no exporter, no backend code and no allowlist entry accounts for."""
    source = _backend_source() if source is None else source
    missing = []
    for path in DASHBOARDS if dashboards is None else dashboards:
        for panel in _panels(json.loads(path.read_text())):
            for target in panel["targets"]:
                for name in _metric_names(target.get("expr", "")):
                    base = re.sub(r"_(bucket|sum|count)$", "", name)
                    if name.startswith(EXPORTER_PREFIXES) or base in ALLOWED_UNEXPORTED:
                        continue
                    if base not in source:
                        missing.append(f"{path.name}: {name}")
    return missing


def test_queried_metrics_exist():
    assert len(DASHBOARDS) >= 4
    assert _unexported() == []


def test_a_metric_outside_the_old_prefixes_is_checked_too(tmp_path: Path):
    dash = {
        "panels": [
            {
                "type": "timeseries",
                "targets": [{"expr": "rate(engine_bogus_total[5m]) + user_signups_total"}],
            }
        ]
    }
    path = tmp_path / "d.json"
    path.write_text(json.dumps(dash))
    found = _unexported([path], source="user_signups_total = Counter(...)")
    assert found == ["d.json: engine_bogus_total"]


def test_the_allowlist_names_a_reason_and_only_metrics_a_dashboard_queries():
    queried = {
        re.sub(r"_(bucket|sum|count)$", "", n)
        for path in DASHBOARDS
        for panel in _panels(json.loads(path.read_text()))
        for target in panel["targets"]
        for n in _metric_names(target.get("expr", ""))
    }
    assert all(reason.strip() for reason in ALLOWED_UNEXPORTED.values())
    assert set(ALLOWED_UNEXPORTED) <= queried
