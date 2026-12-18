"""An in-process fake engine (``Jobs``, ``Admin``, ``Embed``, ``Text``) over a real gRPC channel."""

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
    "jobs.assembly.assigned",
    "jobs.diarize",
    "jobs.external_transcript",
    "jobs.forget",
    "jobs.gender",
    "media.align",
    "result.chunked",
    "result.waveform",
    "speakers.cluster",
]


class FakeEngine(
    engine_pb2_grpc.JobsServiceServicer,
    engine_pb2_grpc.AdminServiceServicer,
    engine_pb2_grpc.EmbedServiceServicer,
    engine_pb2_grpc.TextServiceServicer,
    engine_pb2_grpc.MediaServiceServicer,
):
    """Scriptable: ``script(request, context)`` yields the events of a Submit,
    ``embed_script(request, context)`` returns the reply of an ``Embed``,
    ``cluster_script(chunks, context)`` the reply of a ``Cluster`` (its received chunks), and
    ``pii_script`` / ``classify_script`` / ``rerank_script`` the replies of ``Text.DetectPii`` /
    ``Text.Classify`` / ``Text.Rerank``, and ``probe_script`` the reply of ``Media.Probe``."""

    def __init__(self, script: Callable[..., Iterator[pb.JobEvent]] | None = None, major: int = 1):
        self.script = script or (lambda request, context: iter(()))
        self.major = major
        self.requests: list[pb.SubmitRequest] = []
        self.cancelled: list[str] = []
        self.forgotten: list[str] = []
        self.capacity_calls = 0
        self.metadata: list[dict[str, str]] = []
        self.forget_error: grpc.StatusCode | None = None
        self.forget_reply = pb.ForgetResponse(results_dropped=1)
        self.holdings_error: grpc.StatusCode | None = None
        self.holdings_asked: list[list[str]] = []
        self.holdings_reply = pb.HoldingsResponse()
        self.cancel_seen = threading.Event()
        self.embed_script: Callable[..., pb.EmbedResponse] = lambda request, context: (
            pb.EmbedResponse()
        )
        self.embed_requests: list[pb.EmbedRequest] = []
        self.embed_metadata: list[dict[str, str]] = []
        self.cluster_script: Callable[..., pb.ClusterResponse] = lambda chunks, context: (
            pb.ClusterResponse()
        )
        self.cluster_calls: list[list[pb.ClusterRequest]] = []
        self.features = list(FEATURES)
        self.loaded_models: list[str] = []
        self.pii_script: Callable[..., pb.DetectPiiResponse] = lambda request, context: (
            pb.DetectPiiResponse(items=[pb.TextSpans() for _ in request.texts])
        )
        self.classify_script: Callable[..., pb.ClassifyResponse] = lambda request, context: (
            pb.ClassifyResponse(items=[pb.LabelScores() for _ in request.texts])
        )
        self.rerank_script: Callable[..., pb.RerankResponse] = lambda request, context: (
            pb.RerankResponse(logits=[0.0 for _ in request.passages])
        )
        self.align_script: Callable[..., pb.AlignResponse] = lambda request, context: (
            pb.AlignResponse()
        )
        self.align_requests: list[pb.AlignRequest] = []
        self.text_requests: list[pb.DetectPiiRequest | pb.ClassifyRequest | pb.RerankRequest] = []
        self.probe_script: Callable[..., pb.ProbeResponse] = lambda request, context: (
            pb.ProbeResponse()
        )
        self.probe_requests: list[pb.ProbeRequest] = []

    def Capacity(self, request, context):  # noqa: N802 - generated servicer name
        self.capacity_calls += 1
        return pb.CapacityResponse(
            contract_version=pb.ContractVersion(major=self.major, minor=0),
            features=self.features,
            loaded_models=self.loaded_models,
        )

    def DetectPii(self, request, context):  # noqa: N802 - generated servicer name
        self.text_requests.append(request)
        return self.pii_script(request, context)

    def Rerank(self, request, context):  # noqa: N802 - generated servicer name
        self.text_requests.append(request)
        return self.rerank_script(request, context)

    def Classify(self, request, context):  # noqa: N802 - generated servicer name
        self.text_requests.append(request)
        return self.classify_script(request, context)

    def Align(self, request, context):  # noqa: N802 - generated servicer name
        self.align_requests.append(request)
        return self.align_script(request, context)

    def Probe(self, request, context):  # noqa: N802 - generated servicer name
        self.probe_requests.append(request)
        return self.probe_script(request, context)

    def Embed(self, request, context):  # noqa: N802 - generated servicer name
        self.embed_requests.append(request)
        self.embed_metadata.append(dict(context.invocation_metadata()))
        return self.embed_script(request, context)

    def Cluster(self, request_iterator, context):  # noqa: N802 - generated servicer name
        chunks = list(request_iterator)
        self.cluster_calls.append(chunks)
        return self.cluster_script(chunks, context)

    def Submit(self, request, context):  # noqa: N802 - generated servicer name
        self.requests.append(request)
        self.metadata.append(dict(context.invocation_metadata()))
        for event in self.script(request, context):
            yield pb.SubmitResponse(event=event)

    def Cancel(self, request, context):  # noqa: N802 - generated servicer name
        self.cancelled.append(request.job_id)
        self.cancel_seen.set()
        return pb.CancelResponse(found=True)

    def Forget(self, request, context):  # noqa: N802 - generated servicer name
        if self.forget_error is not None:
            context.abort(self.forget_error, "engine down")
        self.forgotten.append(request.file_ref)
        return self.forget_reply

    def Holdings(self, request, context):  # noqa: N802 - generated servicer name
        if self.holdings_error is not None:
            context.abort(self.holdings_error, "engine down")
        self.holdings_asked.append(list(request.file_refs))
        return self.holdings_reply


def serve(engine: FakeEngine) -> tuple[grpc.Server, str]:
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    engine_pb2_grpc.add_JobsServiceServicer_to_server(engine, server)
    engine_pb2_grpc.add_AdminServiceServicer_to_server(engine, server)
    engine_pb2_grpc.add_EmbedServiceServicer_to_server(engine, server)
    engine_pb2_grpc.add_TextServiceServicer_to_server(engine, server)
    engine_pb2_grpc.add_MediaServiceServicer_to_server(engine, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, f"127.0.0.1:{port}"


def result_event(**fields) -> pb.JobEvent:
    return pb.JobEvent(result=pb.JobResult(**fields))
