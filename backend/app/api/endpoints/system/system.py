"""System endpoints accessible to all authenticated users."""

import logging
import platform
from typing import Any
from typing import TypedDict

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app.api.capability_dependency import require_capability
from app.api.deps_context import resolve_org_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.auth import get_optional_current_user
from app.api.endpoints.system.admin_system_metrics import get_cpu_usage
from app.api.endpoints.system.admin_system_metrics import get_disk_usage
from app.api.endpoints.system.admin_system_metrics import get_gpu_usage
from app.api.endpoints.system.admin_system_metrics import get_memory_usage
from app.api.endpoints.system.admin_system_metrics import get_system_uptime
from app.core.config import settings
from app.core.env import env_bool
from app.core.exceptions import DomainError
from app.core.version import APP_VERSION
from app.db.base import get_db
from app.models.user import User
from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources.protected_media_providers import registry
from app.services.organizations.tenant_limits import effective_upload_ceiling

logger = logging.getLogger(__name__)

router = APIRouter()


def _caller_upload_ceiling(request: Request, db: Session, user: User | None) -> int | None:
    """Upload ceiling in bytes for the caller's active organization (global when anonymous).

    Resolves the organization the way every other route does (``resolve_org_context``) and
    the ceiling the way the upload gate does (``effective_upload_ceiling``): one definition
    each, so what the browser pre-checks is what the server enforces.
    """
    org_id = resolve_org_context(request, db, user)[0] if user is not None else None
    return effective_upload_ceiling(org_id).max_bytes


@router.get("/capabilities")
def get_system_capabilities(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> dict[str, Any]:
    """Edition + capability map driving server-side feature gating.

    The frontend reads this after a session exists (and at bootstrap) and renders only
    the surfaces listed as enabled; gated endpoints independently 404 when off (the
    backend gate is the authority — see app.core.capabilities). Community
    edition returns everything-on defaults; the cloud edition's resolver
    computes edition ∩ subscription tier.

    The caller is resolved optionally (issue #1274): platform staff additionally see the
    platform surfaces the server lets them use through a disabled capability. Anonymous
    and invalid credentials fall back to the resolver's own answer; this route never 401s.
    The body therefore depends on the caller, so the response is never cacheable by a
    shared cache.
    """
    from app.core.capabilities import CAPABILITY_AUDIENCE
    from app.core.capabilities import edition
    from app.core.capabilities import get_capabilities_for_viewer
    from app.services.access.platform_access import tenancy_mode

    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"

    return {
        "edition": edition(),
        # "single" | "multi". In multi, platform admins reach tenant content only through a
        # support-access grant (issue #1122). Fails closed to "multi" when undeterminable.
        "tenancy_mode": tenancy_mode(db).value,
        "capabilities": get_capabilities_for_viewer(request, current_user),
        # WHO each surface is for (user|team|org_admin|platform) — drives
        # which UI area renders it; roles below the audience see nothing.
        "audience": CAPABILITY_AUDIENCE,
        # Published abuse/DMCA intake address (empty = not configured) so the UI
        # can surface a "report content" / takedown contact link. See
        # docs/security/abuse-and-takedown.md.
        "abuse_contact_email": settings.ABUSE_CONTACT_EMAIL,
        # The ceiling `validate_file_size_for_tenant` (files/upload.py) enforces for THIS
        # caller: the admin's MAX_UPLOAD_BYTES (issue G10), tightened by the caller's
        # per-tenant ceiling. `None` means no limit — the frontend must not invent one.
        "max_upload_bytes": _caller_upload_ceiling(request, db, current_user),
        # False when POST /api/files is disabled (issue #1008): the upload service must
        # then never fall back from the presigned path to the API-mediated POST.
        "api_mediated_upload_enabled": settings.API_MEDIATED_UPLOAD_ENABLED,
    }


class _HostStats(TypedDict):
    """Host probe readings; the fallback after a probe failure must carry the same keys."""

    cpu: dict[str, Any]
    memory: dict[str, Any]
    disk: dict[str, Any]
    gpu: list[dict[str, Any]]
    uptime: str


def _device_mode_info(gpu_stats: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute the CPU/GPU device-mode summary surfaced by /system/stats.

    The frontend uses these fields to render the CPU-only mode advisory
    banner in Settings → System Statistics. Distinguishes "user opted out
    via FORCE_CPU_MODE" from "host has no working GPU" so the UI can
    show the right reason text.
    """
    force_cpu = env_bool("FORCE_CPU_MODE", False)
    first_gpu = gpu_stats[0] if gpu_stats else {}
    gpu_available = first_gpu.get("available") is True
    # On fresh GPU-host startup, get_gpu_usage() returns
    # {"available": False, "loading": True} until the worker pushes its
    # first stats. Treat that transient state as "unknown — assume GPU"
    # so the CPU banner doesn't flash on every cold start.
    gpu_loading = first_gpu.get("loading") is True

    if force_cpu:
        device_mode = "cpu"
    elif gpu_available or gpu_loading:
        device_mode = "cuda"
    else:
        # No FORCE_CPU_MODE flag and no usable GPU — auto-fallback CPU.
        # MPS isn't currently surfaced via get_gpu_usage(); leave that
        # to a follow-up if Apple-Silicon visibility becomes a need.
        device_mode = "cpu"

    return {
        "device_mode": device_mode,
        "force_cpu_mode": force_cpu,
        "whisper_model": settings.WHISPER_MODEL,
    }


@router.get("/stats", response_model=dict[str, Any])
def get_system_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    _capability: None = Depends(require_capability("system.hardware_stats")),
) -> Any:
    """
    Get system statistics accessible to all authenticated users, where the
    ``system.hardware_stats`` capability is enabled.

    Returns system health metrics (CPU, memory, disk, GPU) and aggregate
    statistics about files, tasks, and models. Self-host/community
    deployments enable this capability by default (any signed-in user on
    a single-tenant instance reasonably sees their own server's health);
    the cloud edition disables it for tenants (``cloud/capabilities.py``),
    since this data is shared multi-tenant infrastructure telemetry and
    platform-wide aggregate counts, not anything scoped to the caller's own
    organization. Platform staff still bypass the gate
    (``require_capability``'s ``platform_admin_bypass``).

    ``transcripts.total_segments`` and ``speakers.total`` are planner estimates once the table
    holds 100,000 rows or more (``*_is_estimate`` says which); smaller tables are exact.
    """
    logger.info(f"System stats requested by user {current_user.email}")

    try:
        # System statistics
        system_stats: _HostStats
        try:
            system_stats = {
                "cpu": get_cpu_usage(),
                "memory": get_memory_usage(),
                "disk": get_disk_usage(),
                "gpu": get_gpu_usage(),
                "uptime": get_system_uptime(),
            }
        except Exception as e:
            logger.exception(f"Error getting system stats: {e}")
            system_stats = {
                "cpu": {
                    "total_percent": "Unknown",
                    "per_cpu": [],
                    "logical_cores": 0,
                    "physical_cores": 0,
                },
                "gpu": [
                    {
                        "available": False,
                        "name": "Error",
                        "memory_total": "Unknown",
                        "memory_used": "Unknown",
                        "memory_free": "Unknown",
                        "memory_percent": "Unknown",
                    }
                ],
                "memory": {
                    "total": "Unknown",
                    "available": "Unknown",
                    "used": "Unknown",
                    "percent": "Unknown",
                },
                "disk": {
                    "total": "Unknown",
                    "used": "Unknown",
                    "free": "Unknown",
                    "percent": "Unknown",
                },
                "uptime": "Unknown",
            }

        # Consolidated database statistics (efficient aggregate queries)
        from app.services.system.stats_helpers import get_file_stats
        from app.services.system.stats_helpers import get_models_info
        from app.services.system.stats_helpers import get_queue_depths
        from app.services.system.stats_helpers import get_recent_tasks
        from app.services.system.stats_helpers import get_task_and_timing_stats
        from app.services.system.stats_helpers import get_throughput_and_eta
        from app.services.system.stats_helpers import get_user_stats

        user_stats = get_user_stats(db)
        file_stats = get_file_stats(db)
        task_stats, file_timing = get_task_and_timing_stats(db)
        recent = get_recent_tasks(db, limit=10)
        throughput, eta = get_throughput_and_eta(db)
        queue_depths = get_queue_depths()
        models_info = get_models_info(db)

        total_files = file_stats["total"]
        total_speakers = file_stats["speakers"]
        total_segments = file_stats["segments"]

        # Construct the response
        return {
            "users": user_stats,
            "files": {
                "total": total_files,
                "new": file_stats["new"],
                "total_duration": file_stats["total_duration"],
                "segments": total_segments,
            },
            "transcripts": {
                "total_segments": total_segments,
                "total_segments_is_estimate": file_stats["segments_estimated"],
            },
            "speakers": {
                "total": total_speakers,
                "total_is_estimate": file_stats["speakers_estimated"],
                "avg_per_file": round(total_speakers / total_files, 2) if total_files > 0 else 0,
            },
            "models": models_info,
            "system": {
                "version": APP_VERSION,
                "uptime": system_stats["uptime"],
                "memory": system_stats["memory"],
                "cpu": system_stats["cpu"],
                "disk": system_stats["disk"],
                "gpus": system_stats["gpu"],  # list of GPU stat dicts
                "platform": platform.platform(),
                "python_version": platform.python_version(),
                **_device_mode_info(system_stats["gpu"]),
            },
            "tasks": {**task_stats, "recent": recent},
            "throughput": throughput,
            "eta": eta,
            "file_timing": file_timing,
            "queues": queue_depths,
            "queues_available": queue_depths is not None,
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error getting system stats: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.get("/config/protected-media-auth", response_model=list[ProtectedMediaAuthConfig])
def get_protected_media_auth(
    current_user: User = Depends(get_current_active_user),
) -> list[ProtectedMediaAuthConfig]:
    """List the protected-media login forms that apply to the caller.

    The upload dialog reads this to decide, per pasted URL, whether to ask for a
    username and password for an authenticated media site. Only host names and field
    descriptors are returned; no stored credential ever leaves the server.
    """
    try:
        return registry.auth_configs(user_id=current_user.id)
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error retrieving protected media configuration: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error retrieving protected media configuration",
        ) from e
