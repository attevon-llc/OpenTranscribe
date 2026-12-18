"""Mounting of one endpoint router on the API router, with the gates every mount shares."""

from enum import Enum

from fastapi import APIRouter
from fastapi import Depends


def mount_router(
    parent: APIRouter,
    router: APIRouter,
    prefix: str,
    tags: list[str | Enum] | None = None,
    capability: str | None = None,
    platform_admin_bypass: bool = True,
    refuse_under_grant: bool | None = None,
) -> None:
    """Include a router with route handling that works with and without trailing slashes.

    This ensures consistent API behavior regardless of whether the frontend sends requests
    with or without trailing slashes, which is important for production with nginx.

    Args:
        parent: The router that receives it
        router: The router to include
        prefix: The prefix for the router (e.g., '/users')
        tags: Tags for the router for API documentation
        capability: Optional capability key gating the whole router — routes
            return 404 when the deployment's capability resolver disables it
            (community default: everything enabled, so no behavior change;
            platform staff bypass applies). See app.core.capabilities.
        platform_admin_bypass: Let superusers through a disabled capability.
            Off for deployment-locked surfaces, which no account may reach.
        refuse_under_grant: Answer 403 ``support_grant_action_not_permitted`` to a request
            carrying a support-access grant header. ``None`` (default) means "yes for every
            ``/admin`` prefix, no otherwise": a grant is for in-product diagnosis of one
            tenant and never reaches deployment administration, chat/LLM, search or
            account surfaces (#1122).
    """
    if tags is None:
        tags = [prefix.strip("/")]  # Default tag based on prefix

    # Ensure prefix starts with / but doesn't end with one
    normalized_prefix = "/" + prefix.strip("/")
    if refuse_under_grant is None:
        refuse_under_grant = normalized_prefix == "/admin" or normalized_prefix.startswith(
            "/admin/"
        )

    dependencies = []
    if capability is not None:
        from app.api.capability_dependency import require_capability

        dependencies.append(
            Depends(require_capability(capability, platform_admin_bypass=platform_admin_bypass))
        )
    if refuse_under_grant:
        from .deps_context import refuse_under_support_grant

        dependencies.append(Depends(refuse_under_support_grant))

    # Include the router with the normalized prefix
    parent.include_router(
        router, prefix=normalized_prefix, tags=tags, dependencies=dependencies or None
    )
