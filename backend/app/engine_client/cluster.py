"""``Embed.Cluster``: flat complete-linkage clusters of voiceprints, computed by the engine.

The one Python entry point to the engine's cross-file clustering (plan
``docs/design/v080_rust_clustering_and_pull_in_plan.md`` A.3.2). Python keeps the database,
OpenSearch, tenancy and privacy work and sends ONE call per tenant partition, so the engine can
never link across tenants; the engine normalises, compares, links and cuts.

* The threshold is RAW cosine (``CLUSTER_ASSIGNMENT_THRESHOLD``, 0.75), never an OpenSearch
  ``cosinesimil`` score (``utils/cosine_space.py``).
* Rows travel as a client stream of ``ClusterRequest`` chunks, each well under
  ``MAX_MESSAGE_BYTES``; the first carries the options. Row ``i`` is sent with the id
  ``i`` as 4 big-endian bytes, so the ids' byte order is the row order and the labels come back
  in row order.
* ``RESOURCE_EXHAUSTED`` (the engine's admission is full) is retried here, after the delay the
  engine names, a bounded number of times. gRPC's channel retry policy is not used for this
  call: a client-streaming call is committed once its retry buffer
  (``grpc.per_rpc_retry_buffer_size``, 256 KiB) fills (https://grpc.io/docs/guides/retry/), and
  a partition of a few hundred voiceprints is larger than that, so the channel could not resend
  it anyway.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.client import MAX_MESSAGE_BYTES
from app.engine_client.client import get_client
from app.engine_client.embed import Priority
from app.engine_client.errors import EngineBusyError

logger = logging.getLogger(__name__)

#: Payload bytes per chunk: a quarter of the message bound leaves room for ids and framing.
CHUNK_BYTES = MAX_MESSAGE_BYTES // 4
#: Bytes of one row id.
ID_BYTES = 4
#: Attempts of one call while the engine answers ``RESOURCE_EXHAUSTED``.
BUSY_ATTEMPTS = 4
#: Upper bound of one wait between those attempts, in seconds.
BUSY_WAIT_CAP_S = 5.0


@dataclass(frozen=True)
class ClusterLabels:
    """The engine's answer: one label per row, in row order."""

    labels: tuple[int, ...]
    #: Rows whose vector was zero or not finite; each is a cluster of its own.
    invalid_rows: frozenset[int]


def cluster_rows(
    rows: Sequence[Sequence[float]],
    *,
    min_raw_cosine: float,
    priority: Priority,
    deadline_s: float,
) -> ClusterLabels:
    """Cluster ``rows`` by complete linkage, cut at ``min_raw_cosine``, in ONE engine call.

    Args:
        rows: The vectors, all of one length.
        min_raw_cosine: RAW cosine in ``[-1, 1]`` at or above which two rows may share a cluster.
        priority: The engine admission class.
        deadline_s: The gRPC deadline of one attempt.

    Returns:
        The labels in row order (numbered 0, 1, ... by each cluster's first row).

    Raises:
        ValueError: ``rows`` is empty or its vectors differ in length.
        EngineError: The call failed (``EngineBusyError`` after ``BUSY_ATTEMPTS`` refusals).
    """
    matrix = np.asarray(rows, dtype="<f4")
    if matrix.ndim != 2 or matrix.shape[0] == 0 or matrix.shape[1] == 0:
        raise ValueError("cluster_rows needs at least one row and equal-length vectors")
    options = pb.ClusterOptions(
        dim=int(matrix.shape[1]),
        min_raw_cosine=float(min_raw_cosine),
        priority=pb.Priority.Name(int(priority)),
    )
    for attempt in range(1, BUSY_ATTEMPTS + 1):
        try:
            reply = get_client().cluster(_chunks(matrix, options), timeout_s=deadline_s)
            break
        except EngineBusyError as exc:
            if attempt == BUSY_ATTEMPTS:
                raise
            wait = min(exc.retry_after_s or 1.0, BUSY_WAIT_CAP_S)
            logger.info("Cluster: engine busy (attempt %d), retrying in %.1fs", attempt, wait)
            time.sleep(wait)
    if len(reply.labels) != matrix.shape[0]:
        raise ValueError(f"engine returned {len(reply.labels)} labels for {matrix.shape[0]} rows")
    return ClusterLabels(tuple(int(x) for x in reply.labels), frozenset(reply.invalid_rows))


def _chunks(matrix: np.ndarray, options: pb.ClusterOptions) -> Iterator[pb.ClusterRequest]:
    """The request stream: options on the first chunk, every chunk under ``CHUNK_BYTES``."""
    per_chunk = max(1, CHUNK_BYTES // (matrix.shape[1] * 4 + ID_BYTES))
    for start in range(0, matrix.shape[0], per_chunk):
        block = matrix[start : start + per_chunk]
        request = pb.ClusterRequest(
            ids=[i.to_bytes(ID_BYTES, "big") for i in range(start, start + len(block))],
            vectors_f32le=block.tobytes(),
        )
        if start == 0:
            request.options.CopyFrom(options)
        yield request
