"""``AdminService.Capacity`` of a running engine, for the admin status panel.

The panel asks one question of an engine target: which contract does it speak, which features does
it serve, which profile and configuration is it running. ``/healthz`` already carries the identity
(profile, configuration hash, contract version); ``AdminService.Capacity`` is the contract's own answer
about features and admission, and ``check_capacity`` is the one place that refuses another major.
The call is bounded by a short deadline and carries the internal secret as gRPC metadata.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

import grpc

from app.core.env import env_str
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc
from app.engine_client.contract import ContractMismatchError
from app.engine_client.contract import check_capacity
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers

logger = logging.getLogger(__name__)

#: ``server.grpc_bind``'s port (engine.proto, ``[server]`` of the engine config). Not published.
GRPC_PORT_ENV = "OT_ENGINE_GRPC_PORT"
DEFAULT_GRPC_PORT = 8711
CAPACITY_TIMEOUT_S = 3.0


def grpc_target(base_url: str) -> str:
    """``host:port`` of the engine's gRPC listener, from its HTTP base URL (same host)."""
    host = urlsplit(base_url).hostname or "ot-engine"
    return f"{host}:{env_str(GRPC_PORT_ENV, str(DEFAULT_GRPC_PORT))}"


def engine_capacity(base_url: str) -> dict[str, Any]:
    """What ``AdminService.Capacity`` says, checked against this client's contract major.

    Returns:
        ``{"contract_ok": True, "features": [...], "free_audio_seconds": ..., "queue_depth": {...},
        "loaded_models": [...]}`` on success, otherwise ``{"contract_ok": False, "error": "..."}``
        with the reason. Never raises: the panel shows the reason instead of failing.
    """
    metadata = [(k.lower(), v) for k, v in _headers().items()]
    try:
        with grpc.insecure_channel(grpc_target(base_url)) as channel:
            reply = engine_pb2_grpc.AdminServiceStub(channel).Capacity(
                pb.CapacityRequest(), timeout=CAPACITY_TIMEOUT_S, metadata=metadata
            )
        features = check_capacity(reply)
    except ContractMismatchError as exc:
        return {"contract_ok": False, "error": str(exc)}
    except grpc.RpcError as exc:
        code = exc.code().name if hasattr(exc, "code") else "UNKNOWN"
        logger.debug("engine AdminService.Capacity failed: %s", code, exc_info=True)
        return {"contract_ok": False, "error": f"AdminService.Capacity failed: {code}"}
    except EngineSecretError as exc:
        return {"contract_ok": False, "error": str(exc)}
    return {
        "contract_ok": True,
        "features": sorted(features),
        "free_audio_seconds": reply.free_audio_seconds,
        "queue_depth": dict(reply.queue_depth),
        "loaded_models": list(reply.loaded_models),
    }


def _headers() -> dict[str, str]:
    return engine_auth_headers()
