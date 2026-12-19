"""``scripts/bench/engine_metrics_snapshot.py``: two ``/metrics`` scrapes become ``eff.*`` values.

Pure text in, JSON out: the fixtures are two Prometheus text expositions of the engine's metrics
(plan section 2.5), one taken before a run and one after. Hand-computed expectations below.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "bench" / "engine_metrics_snapshot.py"
_FIXTURES = _REPO / "backend" / "tests" / "fixtures" / "engine_metrics"
_GATE = _REPO / "scripts" / "bench" / "parity_gate.py"


def _load():
    spec = importlib.util.spec_from_file_location("engine_metrics_snapshot", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load()


def _score(*extra: str, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "score",
            "--after",
            str(_FIXTURES / "after.prom"),
            "--cpu-only",
            *extra,
            "--system",
            "v080-test",
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _agg(path: Path) -> dict:
    doc = json.loads(path.read_text())
    assert doc["schema"] == "ot-parity-score/v1"
    assert doc["kind"] == "eff"
    aggregate: dict = doc["aggregate"]
    return aggregate


def test_two_scrapes_become_the_expected_eff_values(tmp_path):
    out = tmp_path / "eff.json"
    result = _score("--before", str(_FIXTURES / "before.prom"), out=out)
    assert result.returncode == 0, result.stderr
    agg = _agg(out)

    # One audio hour between the scrapes: 7200 s - 3600 s.
    assert agg["eff.h2d_bytes_per_audio_hour"]["value"] == 280_000_000  # (330+50) - 100 MB
    assert agg["eff.h2d_pcm_bytes_per_audio_hour"]["value"] == 230_000_000
    assert agg["eff.h2d_features_bytes_per_audio_hour"]["value"] == 50_000_000
    assert agg["eff.d2h_bytes_per_audio_hour"]["value"] == 70_000_000
    assert agg["eff.d2h_alignment_bytes_per_audio_hour"]["value"] == 70_000_000
    assert agg["eff.pcie_copies_pinned"]["value"] == 20
    assert agg["eff.pcie_copies_upstream"]["value"] == 10
    assert agg["eff.pcie_copies_pageable"]["value"] == 0
    # (0.9 + 0.3 - 0.5) seconds over (3 + 1 - 2) first-audio observations.
    assert agg["eff.decode_first_audio_s_mean"]["value"] == pytest.approx(0.35)
    assert agg["eff.decode_bytes_read_per_object_byte"]["value"] == pytest.approx(0.5)
    assert agg["eff.stage_seconds_diarization"] == {"value": 60.0, "n": 2}


def test_no_before_scrape_means_the_counters_began_at_zero(tmp_path):
    out = tmp_path / "eff.json"
    assert _score(out=out).returncode == 0
    agg = _agg(out)

    assert agg["eff.h2d_pcm_bytes_per_audio_hour"]["value"] == 165_000_000  # 330 MB over 2 h


def test_the_output_is_byte_identical_on_a_second_run(tmp_path):
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    args = ("--before", str(_FIXTURES / "before.prom"))
    assert _score(*args, out=first).returncode == 0
    assert _score(*args, out=second).returncode == 0

    assert first.read_bytes() == second.read_bytes()


def test_no_audio_between_scrapes_has_null_values_the_gate_refuses(tmp_path):
    same = tmp_path / "same.prom"
    same.write_text((_FIXTURES / "after.prom").read_text())
    out = tmp_path / "eff.json"
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "score",
            "--before",
            str(same),
            "--after",
            str(same),
            "--cpu-only",
            "--system",
            "idle",
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert _agg(out)["eff.h2d_bytes_per_audio_hour"] == {"value": None, "n": 0}

    thresholds = tmp_path / "thresholds.json"
    thresholds.write_text(
        json.dumps(
            {
                "schema": "ot-parity-thresholds/v1",
                "metrics": {
                    "eff.h2d": {
                        "metric": "eff.h2d_bytes_per_audio_hour",
                        "family": "eff",
                        "direction": "lower_is_better",
                        "bound": 121_000_000,
                    }
                },
            }
        )
    )
    gate = subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(out),
            "--thresholds",
            str(thresholds),
            "--family",
            "eff",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert gate.returncode == 2, gate.stdout + gate.stderr


def test_a_missing_input_is_exit_2(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "score",
            "--after",
            str(tmp_path / "nope.prom"),
            "--cpu-only",
            "--system",
            "x",
            "--out",
            str(tmp_path / "o.json"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2
    assert "cannot read" in result.stderr


class _Metrics(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (_FIXTURES / "after.prom").read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_scrape_reads_the_text_over_http(tmp_path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Metrics)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/metrics"
        assert snapshot.scrape(url, timeout=5) == (_FIXTURES / "after.prom").read_text()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_scrape_refuses_a_non_http_url():
    with pytest.raises(snapshot.InputError):
        snapshot.scrape("file:///etc/passwd")


def _models(tmp_path: Path, *extra: str) -> dict:
    out = tmp_path / "eff.json"
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "score",
            "--before",
            str(_FIXTURES / "models_before.prom"),
            "--after",
            str(_FIXTURES / "models_after.prom"),
            "--cpu-only",
            *extra,
            "--system",
            "models",
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    doc: dict = json.loads(out.read_text())
    return doc


def test_batch_size_queue_p95_and_frontend_seconds_are_per_model_and_per_audio_hour(tmp_path):
    agg = _models(tmp_path)["aggregate"]

    # (340 - 40) batch items over (40 - 10) batches; whisper had no scrape before: 20 / 5.
    assert agg["eff.batch_size_mean.parakeet.encode"] == {"value": 10.0, "n": 30}
    assert agg["eff.batch_size_mean.whisper-large-v3.generate"] == {"value": 4.0, "n": 5}
    # Pooled over both classes the cumulative counts are 80, 90, 100, 100 at 0.1, 0.5, 1.0, +Inf;
    # rank 95 falls in (0.5, 1.0]: 0.5 + 0.5 * (95 - 90) / (100 - 90).
    assert agg["eff.queue_p95_s.parakeet"] == {"value": 0.75, "n": 100}
    # (108 - 36) wall seconds over one audio hour.
    assert agg["eff.decode_wall_s_per_audio_hour"]["value"] == 72.0


def test_vram_peak_is_the_highest_value_over_the_after_scrape_and_every_sample(tmp_path):
    peaks = tmp_path / "peaks.json"
    peaks.write_text(
        json.dumps(
            {
                "scrapes": [
                    'ot_engine_vram_bytes{kind="nvml_used"} 9000\n',
                    'ot_engine_vram_bytes{kind="nvml_used"} 7000\n'
                    'ot_engine_vram_bytes{kind="leased_weights"} 3500\n'
                    'ot_engine_vram_bytes{kind="external"} 1000\n',
                ]
            }
        )
    )
    agg = _models(tmp_path, "--vram-peaks", str(peaks))["aggregate"]

    assert agg["eff.vram_peak_bytes_nvml_used"] == {"value": 9000.0, "n": 3}
    assert agg["eff.vram_peak_bytes_leased_weights"]["value"] == 3500.0
    assert agg["eff.vram_peak_bytes_external"]["value"] == 1000.0


def test_without_samples_the_peak_is_the_after_scrape_alone(tmp_path):
    agg = _models(tmp_path)["aggregate"]

    assert agg["eff.vram_peak_bytes_nvml_used"] == {"value": 5000.0, "n": 1}


def test_a_histogram_with_no_observations_has_a_null_quantile():
    assert snapshot.histogram_quantile(0.95, {0.1: 0.0, float("inf"): 0.0}) is None
    assert (
        snapshot.histogram_quantile(0.5, {1.0: 4.0, float("inf"): 10.0}) == 1.0
    )  # the highest finite bound


def test_the_run_block_names_the_card_or_says_cpu_only(tmp_path):
    doc = _models(tmp_path)

    assert doc["run"]["gpu"] is None
    assert doc["run"]["commit"]  # the commit is always recorded


def test_a_card_or_cpu_only_is_required(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "score",
            "--after",
            str(_FIXTURES / "after.prom"),
            "--system",
            "x",
            "--out",
            str(tmp_path / "o.json"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2  # argparse: one of --gpu / --cpu-only


def test_the_watch_keeps_the_vram_lines_and_stops_at_its_deadline():
    body = (
        "# HELP ot_engine_vram_bytes x\n# TYPE ot_engine_vram_bytes gauge\n"
        'ot_engine_vram_bytes{kind="nvml_used"} 42\nother_metric 1\n'
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        got = snapshot.watch(f"http://127.0.0.1:{server.server_port}/metrics", 0.05, 0.2)
    finally:
        server.shutdown()

    assert len(got["scrapes"]) >= 2
    assert all("other_metric" not in text and "nvml_used" in text for text in got["scrapes"])


@pytest.mark.parametrize("duration", [0, -1, 7 * 3600])
def test_the_watch_refuses_an_unbounded_or_empty_duration(duration):
    with pytest.raises(snapshot.InputError):
        snapshot.watch("http://127.0.0.1:1/metrics", 1.0, duration)
