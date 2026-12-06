"""An in-process fake engine (``Jobs`` and ``Admin``) served over a real gRPC channel."""

from __future__ import annotations

import threading
from collections.abc import Callable
from collections.abc import Iterator
from concurrent import futures

import grpc

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc

FEATURES = [
    "admin.capacity",
    "embed.gender",
    "embed.windows",
    "jobs.asr",
    "jobs.assembly",
    "jobs.diarize",
    "jobs.external_transcript",
    "jobs.forget",
    "jobs.gender",
    "result.chunked",
    "result.waveform",
]


class FakeEngine(
    engine_pb2_grpc.JobsServicer, engine_pb2_grpc.AdminServicer, engine_pb2_grpc.EmbedServicer
):
    """Scriptable: ``script(request, context)`` yields the events of a Submit, and
    ``embed_script(request, context)`` returns the reply of an ``Embed``."""

    def __init__(self, script: Callable[..., Iterator[pb.JobEvent]] | None = None, major: int = 1):
        self.script = script or (lambda request, context: iter(()))
        self.major = major
        self.requests: list[pb.JobRequest] = []
        self.cancelled: list[str] = []
        self.forgotten: list[str] = []
        self.capacity_calls = 0
        self.metadata: list[dict[str, str]] = []
        self.forget_error: grpc.StatusCode | None = None
        self.cancel_seen = threading.Event()
        self.embed_script: Callable[..., pb.EmbedReply] = lambda request, context: pb.EmbedReply()
        self.embed_requests: list[pb.EmbedRequest] = []
        self.embed_metadata: list[dict[str, str]] = []
        self.features = list(FEATURES)

    def Capacity(self, request, context):  # noqa: N802 - generated servicer name
        self.capacity_calls += 1
        return pb.CapacityReply(
            contract_version=pb.ContractVersion(major=self.major, minor=0),
            features=self.features,
        )

    def Embed(self, request, context):  # noqa: N802 - generated servicer name
        self.embed_requests.append(request)
        self.embed_metadata.append(dict(context.invocation_metadata()))
        return self.embed_script(request, context)

    def Submit(self, request, context):  # noqa: N802 - generated servicer name
        self.requests.append(request)
        self.metadata.append(dict(context.invocation_metadata()))
        yield from self.script(request, context)

    def Cancel(self, request, context):  # noqa: N802 - generated servicer name
        self.cancelled.append(request.job_id)
        self.cancel_seen.set()
        return pb.CancelReply(found=True)

    def Forget(self, request, context):  # noqa: N802 - generated servicer name
        if self.forget_error is not None:
            context.abort(self.forget_error, "engine down")
        self.forgotten.append(request.file_ref)
        return pb.ForgetReply(results_dropped=1)


def serve(engine: FakeEngine) -> tuple[grpc.Server, str]:
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    engine_pb2_grpc.add_JobsServicer_to_server(engine, server)
    engine_pb2_grpc.add_AdminServicer_to_server(engine, server)
    engine_pb2_grpc.add_EmbedServicer_to_server(engine, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, f"127.0.0.1:{port}"


def result_event(**fields) -> pb.JobEvent:
    return pb.JobEvent(result=pb.JobResult(**fields))
