"""The engine's load tools as window sessions: commands, the mix scaling, the aux record."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import aux_record
from paper_bench import cli
from paper_bench import run
from paper_bench import schedule
from paper_bench import tool_legs
from paper_bench import tool_session
from paper_bench.steps import Runner
from paper_bench.steps import StepError

pytestmark = pytest.mark.unit


def _dry(window: str) -> str:
    lines: list[str] = []
    session = schedule.WINDOWS[window].sessions[0]
    assert (
        tool_legs.tool_session(
            window, session, run.Options(dry_run=True, window_id="d"), lines.append
        )
        == 0
    )
    return "\n".join(lines).replace("'", "")


def test_the_live_leg_signs_tokens_locally_and_scores_the_log():
    text = _dry("W3")
    assert "ot-live-sim run --corpus" in text and "parity_ami_test16.json" in text
    assert "--mint local --key" in text and "ot_live_token_key" in text
    assert "--ws-url ws://{engine_ip}:8710/v1/live" in text
    assert text.index("ot-live-sim") < text.index("score_live_latency.py") < text.index("write-aux")
    assert "--max-seconds 300" in text and "/L-live/" in text


def test_the_load_leg_runs_three_scaled_steps_against_the_engine_grpc_address():
    text = _dry("W4")
    assert text.count("ot-engine-bench load run") == 3
    assert "--grpc {engine_ip}:8711" in text and "ot_engine_internal_secret" in text
    for tag in ("x0.25", "x0.5", "x1"):
        assert f"load-{tag}.json" in text


def test_the_playback_leg_builds_the_video_then_runs_the_viewers_against_the_stack_url():
    text = _dry("W5")
    assert "playback_matrix.py --out" in text and "--rows load_long.avi" in text
    assert "playback-load-test.py --sessions 2 --max-sessions 2" in text
    assert "--base-url {api_url}" in text and "api-url" in text
    assert text.index("playback_matrix.py") < text.index("playback-load-test.py")


def test_every_tool_leg_starts_the_stack_before_the_tool_and_records_before_it_stops():
    for window in ("W3", "W4", "W5"):
        text = _dry(window)
        order = [
            text.index(x)
            for x in (
                "opentr.sh start dev --fresh ppc",
                "container ot-engine",
                "write-aux",
                "opentr.sh stop --fresh ppc",
            )
        ]
        assert order == sorted(order), window


def test_the_mix_is_scaled_keeping_at_least_one_session_and_manifests_become_absolute():
    base = json.loads(tool_legs.LOAD_MIX.read_text())
    quarter = tool_legs.scaled_mix(base, 0.25)
    assert [e["sessions"] for e in quarter["live"]] == [8, 2, 1]
    assert all(Path(e["corpus"]["manifest"]).is_absolute() for e in quarter["live"])
    assert Path(quarter["batch"]["corpora"][0]["manifest"]).is_absolute()
    assert [e["sessions"] for e in tool_legs.scaled_mix(base, 1.0)["live"]] == [32, 8, 4]
    assert base["live"][0]["sessions"] == 32  # the committed mix is untouched


def test_the_container_address_is_read_from_the_compose_network_or_refused():
    def ok(cmd, **_):
        assert cmd[:2] == ["docker", "inspect"] and "{{range" in cmd[3]
        return SimpleNamespace(stdout="172.20.0.7\n")

    assert tool_session.container_ip("ot-engine-1", ok) == "172.20.0.7"
    with pytest.raises(StepError, match="no address"):
        tool_session.container_ip("x", lambda *_a, **_k: SimpleNamespace(stdout="\n"))


def test_missing_binaries_stop_the_leg_with_the_build_command(tmp_path):
    step = tool_session.bin_check(tmp_path, ("ot-live-sim",))
    with pytest.raises(StepError, match="cargo build --release -p ot-engine-bench"):
        step.call({})
    (tmp_path / "ot-live-sim").write_text("")
    step.call({})


def test_the_runner_records_the_exit_code_of_every_command_step():
    runner = Runner(False, lambda _l: None)
    steps = [
        tool_legs.Step("ok", (sys.executable, "-c", "pass")),
        tool_legs.Step("one", (sys.executable, "-c", "raise SystemExit(1)"), ok_codes=(0, 1)),
    ]
    runner.run(steps)
    assert runner.exit_codes == {"ok": 0, "one": 1}


def _aux_doc(**over):
    doc = {
        "schema": "ot-paper-aux/v1",
        "leg": "L-live",
        "window_id": "w",
        "system": {"id": "C", "code_commit": "abcdef0123"},
        "identity": {"commit": "abcdef0123", "gpu": {"index": 1}},
        "gpu": {"index": 1, "pci_bus_id": "x", "emulated": False},
        "start_utc": "a",
        "end_utc": "b",
        "commands": [{"name": "live-sim", "argv": ["x"], "exit_code": 0}],
    }
    doc.update(over)
    return doc


def test_an_aux_record_needs_commands_and_identity_and_copies_only_aggregates(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "live-run.jsonl").write_text("secret words\n")
    (raw / "live-latency.json").write_text("{}")
    docs = tmp_path / "docs"
    outputs = [
        aux_record.output("live-run", raw / "live-run.jsonl"),
        aux_record.output("live-latency", raw / "live-latency.json", docs),
        aux_record.output("missing", raw / "nope.json"),
    ]
    record = aux_record.write_aux(docs / "aux-0.json", _aux_doc(outputs=outputs))
    assert [o.committed is not None for o in record.outputs] == [False, True, False]
    assert not (docs / "live-run.jsonl").exists() and (docs / "live-latency.json").exists()
    assert record.outputs[2].sha256 is None
    with pytest.raises(aux_record.AuxError):
        aux_record.write_aux(tmp_path / "x.json", _aux_doc(commands=[]))
    with pytest.raises(aux_record.AuxError, match="identity"):
        aux_record.write_aux(tmp_path / "y.json", _aux_doc(identity={"commit": "x"}))


def test_windows_three_to_five_list_through_the_cli(capsys):
    for number in (3, 4, 5):
        assert cli.main(["window", "--window", f"W{number}", "--dry-run"]) == 0
    assert capsys.readouterr().out.count("write-aux") == 3
