"""The gRPC probes of ``scripts/engine/engine_probes.py`` against an in-process fake ``Jobs`` servicer.

The fake follows engine.proto's contract: ``Submit`` is idempotent on ``job_id`` (a second call
reattaches), ``Cancel`` ends the stream with ``cancelled``, and a dropped stream does not stop the
job. Each test also has a planted fault so the probe is seen to fail when the engine misbehaves.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent import futures
from pathlib import Path

import grpc
import pytest

from app.engine_client import contract
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.engine_client.mapping import ResultAssembler

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "engine_probes", _REPO / "scripts" / "engine" / "engine_probes.py"
)
assert _spec and _spec.loader
probes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probes)


def _wrap(event: pb.JobEvent) -> pb.SubmitResponse:
    return pb.SubmitResponse(event=event)


class FakeJobs(pb_grpc.JobsServiceServicer):
    def __init__(
        self,
        cancel_delay_s: float = 0.0,
        forget_dropped: bool = False,
        result: pb.JobResult | None = None,
    ) -> None:
        self.cancel_delay_s = cancel_delay_s
        self.forget_dropped = forget_dropped  # plants the bug: a dropped stream loses the job
        self.result = result
        self.jobs: dict[str, threading.Event] = {}
        self.ended: dict[str, threading.Event] = {}  # set once a stream's handler has finished

    def Submit(self, request, context) -> Iterator[pb.SubmitResponse]:  # noqa: N802 - the generated servicer's name
        earlier = self.ended.get(request.job_id)
        if self.forget_dropped and earlier is not None:
            # The server notices a dropped stream on its own schedule, which on a loaded host can
            # come after the probe's hold; wait for it so the planted bug always shows.
            earlier.wait(10)
        known = request.job_id in self.jobs
        cancelled = self.jobs.setdefault(request.job_id, threading.Event())
        ended = self.ended[request.job_id] = threading.Event()
        try:
            yield _wrap(pb.JobEvent(accepted=pb.Accepted(reattached=known)))
            yield _wrap(
                pb.JobEvent(progress=pb.Progress(stage=pb.PROGRESS_STAGE_DECODE, fraction=0.1))
            )
            if self.result is not None:
                yield _wrap(pb.JobEvent(result=self.result))
                return
            while context.is_active() and not cancelled.is_set():
                cancelled.wait(0.01)
            if cancelled.is_set():
                threading.Event().wait(self.cancel_delay_s)
                yield _wrap(pb.JobEvent(cancelled=pb.Cancelled()))
        finally:
            # Also reached when the server abandons the stream between two events.
            if self.forget_dropped and not context.is_active() and not cancelled.is_set():
                self.jobs.pop(request.job_id, None)
            ended.set()

    def Cancel(self, request, context) -> pb.CancelResponse:  # noqa: N802 - the generated servicer's name
        event = self.jobs.get(request.job_id)
        if event is not None:
            event.set()
        return pb.CancelResponse(found=event is not None)


class FakeAdmin(pb_grpc.AdminServiceServicer):
    """Advertises contract 1.x and every feature the request table can name."""

    def Capacity(self, request, context) -> pb.CapacityResponse:  # noqa: N802 - the generated servicer's name
        names: set[str] = set()
        for entry in contract.FIELD_FEATURES.values():
            names.update(
                [entry]
                if isinstance(entry, str)
                else [v for v in entry.values() if v]
                if isinstance(entry, dict)
                else []
            )
        return pb.CapacityResponse(
            contract_version=pb.ContractVersion(major=1, minor=0), features=sorted(names)
        )


@pytest.fixture
def ports() -> list[int]:
    """The port of every fake engine a test started, newest last."""
    return []


@pytest.fixture
def serve(ports: list[int]):
    servers: list[grpc.Server] = []

    def start(jobs: FakeJobs):
        server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
        pb_grpc.add_JobsServiceServicer_to_server(jobs, server)
        pb_grpc.add_AdminServiceServicer_to_server(FakeAdmin(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        servers.append(server)
        ports.append(port)
        return pb_grpc.JobsServiceStub(grpc.insecure_channel(f"127.0.0.1:{port}"))

    yield start
    for server in servers:
        server.stop(0)


def _request(job_id: str = "11111111-1111-1111-1111-111111111111") -> pb.SubmitRequest:
    return pb.SubmitRequest(job_id=job_id, priority=pb.PRIORITY_BULK)


def test_cancel_latency_is_measured_from_cancel_to_the_cancelled_event(serve):
    jobs = serve(FakeJobs(cancel_delay_s=0.3))
    got = probes.probe_cancel(jobs, pb, _request(), [], deadline_s=30)
    assert 0.3 <= got["latency_s"] < 2.0


def test_a_slow_cancel_fails_the_committed_gate(serve, tmp_path):
    jobs = serve(FakeJobs(cancel_delay_s=2.3))
    got = probes.probe_cancel(jobs, pb, _request("22222222-2222-2222-2222-222222222222"), [], 30)
    assert got["latency_s"] >= 2.3

    scores = tmp_path / "cancel.json"
    scores.write_text(
        json.dumps(
            {
                "schema": "ot-parity-score/v1",
                "aggregate": {"latency_s": probes._metric(got["latency_s"])},
            }
        )
    )
    gate = subprocess.run(
        [
            sys.executable,
            str(_REPO / "scripts" / "bench" / "parity_gate.py"),
            "--scores",
            str(scores),
            "--thresholds",
            str(_REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"),
            "--family",
            "cancel",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert gate.returncode == 1, gate.stdout + gate.stderr


def test_cancelling_a_job_that_already_finished_is_a_probe_error_not_a_pass(serve):
    jobs = serve(FakeJobs(result=pb.JobResult(language="en")))
    with pytest.raises(probes.ProbeError, match="ended"):
        probes.probe_cancel(jobs, pb, _request("33333333-3333-3333-3333-333333333333"), [], 30)


def test_a_dropped_stream_reattaches_on_the_same_job_id(serve):
    jobs = serve(FakeJobs())
    got = probes.probe_reattach(
        jobs,
        pb,
        _request("44444444-4444-4444-4444-444444444444"),
        [],
        30,
        hold_s=0.05,
        run_to_end=False,
    )
    assert got == {"ok": 1.0}


def test_an_engine_that_forgets_the_dropped_job_fails_reattach(serve):
    jobs = serve(FakeJobs(forget_dropped=True))
    got = probes.probe_reattach(
        jobs,
        pb,
        _request("55555555-5555-5555-5555-555555555555"),
        [],
        30,
        hold_s=0.3,
        run_to_end=False,
    )
    assert got == {"ok": 0.0}


def _word(text: str, start: float, speaker: str) -> pb.AssignedWord:
    return pb.AssignedWord(word=text, start_s=start, end_s=start + 0.2, speaker=speaker)


def test_the_shadow_diff_counts_text_speakers_and_start_offsets():
    engine = [
        {"w": "Hello,", "start": 0.0, "speaker": "SPEAKER_01"},
        {"w": "world", "start": 0.5, "speaker": "SPEAKER_01"},
        {"w": "again", "start": 1.0, "speaker": "SPEAKER_00"},
        {"w": "extra", "start": 1.5, "speaker": "SPEAKER_00"},
    ]
    stored = [
        {"w": "hello", "start": 0.01, "speaker": "SPEAKER_00"},
        {"w": "world", "start": 0.52, "speaker": "SPEAKER_00"},
        {"w": "again", "start": 1.01, "speaker": "SPEAKER_01"},
    ]

    got = probes.shadow_diff(engine, stored)

    # 3 of 4 + 3 words match: 2 * 3 / 7. Labels are swapped but consistent: a perfect mapping.
    assert got["shadow.word_text_match"]["value"] == pytest.approx(6 / 7, abs=1e-6)
    assert got["shadow.speaker_agreement"]["value"] == 1.0
    assert got["shadow.word_start_median_abs_s"]["value"] == pytest.approx(0.01)


def test_a_planted_speaker_error_lowers_the_agreement():
    engine = [
        {"w": w, "start": i * 0.5, "speaker": s}
        for i, (w, s) in enumerate([("a", "X"), ("b", "X"), ("c", "X"), ("d", "Y")])
    ]
    stored = [
        {"w": w, "start": i * 0.5, "speaker": s}
        for i, (w, s) in enumerate([("a", "P"), ("b", "P"), ("c", "Q"), ("d", "Q")])
    ]

    got = probes.shadow_diff(engine, stored)

    assert got["shadow.word_text_match"]["value"] == 1.0
    assert got["shadow.speaker_agreement"]["value"] == 0.75  # "c" disagrees under the best mapping


def test_the_shadow_probe_reads_assigned_segments_from_a_chunked_result(serve):
    result = pb.JobResult(
        assigned_segments=[
            pb.AssignedSegment(
                text="hi there",
                start_s=0.0,
                end_s=1.0,
                speaker="SPEAKER_00",
                words=[_word("hi", 0.0, "SPEAKER_00"), _word("there", 0.4, "SPEAKER_00")],
            )
        ]
    )
    data = result.SerializeToString()
    cut = len(data) // 2

    class Chunked(FakeJobs):
        def Submit(self, request, context):  # noqa: N802 - the generated servicer's name
            yield _wrap(pb.JobEvent(accepted=pb.Accepted()))
            yield _wrap(pb.JobEvent(result_chunk=pb.ResultChunk(seq=0, data=data[:cut])))
            yield _wrap(pb.JobEvent(result_chunk=pb.ResultChunk(seq=1, last=True, data=data[cut:])))

    jobs = serve(Chunked())
    got = probes.collect_result(jobs.Submit(_request()), ResultAssembler)

    assert probes.engine_words(got) == [
        {"w": "hi", "start": 0.0, "speaker": "SPEAKER_00"},
        {"w": "there", "start": 0.4, "speaker": "SPEAKER_00"},
    ]


def test_build_request_sets_the_assembly_mode_and_the_source():
    args = argparse.Namespace(
        s3="bucket/path/key.wav", url="", family="parakeet", model="m", job_id="", deadline_s=60.0
    )
    raw = probes.build_request(pb, args, assigned=False)
    shadow = probes.build_request(pb, args, assigned=True)

    assert raw.assembly.mode == pb.ASSEMBLY_MODE_RAW
    assert shadow.assembly.mode == pb.ASSEMBLY_MODE_ASSIGNED
    assert raw.source.s3.bucket == "bucket" and raw.source.s3.key == "path/key.wav"
    assert raw.asr.family == pb.ASR_FAMILY_PARAKEET and raw.asr.model == "m"
    assert len(raw.fairness_key) == 16 and raw.job_id


def test_the_cancel_command_runs_end_to_end_and_records_the_card(serve, ports, capsys):
    serve(FakeJobs(cancel_delay_s=0.1))
    identity = json.dumps(
        {"commit": "abc", "gpu": {"name": "RTX A6000", "pci_bus_id": "00000000:81:00.0"}}
    )
    code = probes.main(
        [
            "cancel",
            "--s3",
            "b/k",
            "--family",
            "whisper",
            "--system",
            "t",
            "--identity-json",
            identity,
            "--deadline-s",
            "30",
            "--target",
            f"127.0.0.1:{ports[-1]}",
        ]
    )
    doc = json.loads(capsys.readouterr().out)

    assert code == 0
    assert doc["schema"] == "ot-parity-score/v1" and doc["probe"] == "cancel"
    assert 0.1 <= doc["aggregate"]["latency_s"]["value"] < 2.0
    assert doc["run"]["gpu"]["pci_bus_id"] == "00000000:81:00.0"
