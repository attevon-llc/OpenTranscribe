"""A namespaced hop's upgrade variants keep their own container names (D-050, F3).

``update-full`` downloads the stock compose files (``container_name: opentranscribe-*``) and
starts the stack in the same command, so the namespace that ``sc_apply_namespace`` wrote into the
installed files is gone before anything could re-apply it. B-v0.6.0 then recreated the stock names
inside project ``ot-reltest-b-v060`` and, run beside B-stock or A-std, collided with them. The
variant overlay, which the manager adds to every compose call, now carries the namespace's
``container_name`` for each service that has one, and the variant asserts no stock name is left.
"""

from __future__ import annotations

import json

import pytest

from tests.unit.support._upgrade_variants_shell import run_variants

pytestmark = pytest.mark.unit

_NS = "ot-reltest-b-v060"


def _compose_json(tmp_path):
    path = tmp_path / "compose.json"
    services = {
        "postgres": {"container_name": "opentranscribe-postgres"},
        "backend": {"container_name": "opentranscribe-backend"},
        "ot-engine": {},
    }
    path.write_text(json.dumps({"services": services}), encoding="utf-8")
    return str(path)


def test_a_namespaced_overlay_names_every_container_in_the_namespace(tmp_path):
    out = tmp_path / "overlay.yml"
    run_variants(
        tmp_path,
        f'uv_write_overlay "{out}"',
        GR_SCENARIO_PROJECT=_NS,
        OT_SCENARIO_NS=_NS,
        FAKE_COMPOSE_JSON=_compose_json(tmp_path),
    )
    text = out.read_text(encoding="utf-8")
    assert f"container_name: {_NS}-postgres" in text, text
    assert f"container_name: {_NS}-backend" in text, text
    assert "opentranscribe-" not in text, text
    assert text.count("pull_policy: never") == 3, text
    assert 'com.opentranscribe.release-test: "upgrade"' in text, text


def test_a_stock_overlay_keeps_the_stock_names(tmp_path):
    out = tmp_path / "overlay.yml"
    run_variants(
        tmp_path,
        f'uv_write_overlay "{out}"',
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_COMPOSE_JSON=_compose_json(tmp_path),
    )
    text = out.read_text(encoding="utf-8")
    assert "container_name" not in text, text
    assert text.count("pull_policy: never") == 3, text


def test_a_stock_named_container_in_a_namespaced_project_is_reported(tmp_path):
    done = run_variants(
        tmp_path,
        'printf "GOT=%s\\n" "$(uv_stock_named_containers | tr "\\n" " ")"',
        GR_SCENARIO_PROJECT=_NS,
        OT_SCENARIO_NS=_NS,
        FAKE_CONTAINER_NAMES=f"{_NS}-backend opentranscribe-postgres",
    )
    assert "GOT=opentranscribe-postgres " in done.stdout, done.stdout


def test_a_stock_hop_reports_nothing(tmp_path):
    done = run_variants(
        tmp_path,
        'printf "GOT=%s\\n" "$(uv_stock_named_containers | tr "\\n" " ")"',
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_CONTAINER_NAMES="opentranscribe-postgres",
    )
    assert "GOT=\n" in done.stdout, done.stdout
