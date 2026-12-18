"""Which organization a request acts in, confirmed against the membership mirror.

Lives in ``services`` (not ``api``) because ``transcription.pipeline_plan_inputs`` resolves the
same scope for a settings preview; ``app.api.deps_context`` re-exports it for the routes.
"""

import logging

from sqlalchemy.orm import Session

from app.core.request_scope import RequestScope
from app.models.user import User
from app.services.organizations.organization_service import find_active_org_by_external_id
from app.services.organizations.organization_service import find_membership

logger = logging.getLogger(__name__)


def resolve_org_context(
    request: RequestScope, db: Session, user: User
) -> tuple[int | None, str | None]:
    """Resolve ``(org_id, org_role)`` for ``user`` on this request (None = personal).

    The SINGLE source of org-scope resolution, reused by ``get_current_context``
    AND by optional-auth routes (e.g. the thumbnail) so the membership-mirror
    authorization rule is never reimplemented divergently. Authorization follows
    the mirror, not the token alone: a removed member resolves to personal scope.
    """
    identity = getattr(request.state, "external_identity", None)
    if identity is None or not getattr(identity, "org_id", None):
        return None, None

    org = find_active_org_by_external_id(db, identity.org_id)
    if org is None:
        # Org not mirrored (webhook lag) — fall back to personal scope rather
        # than failing the request; the next webhook/login sync repairs it.
        logger.warning(f"Unknown org in token: {identity.org_id} (falling back to personal)")
        return None, None

    membership = find_membership(db, org.id, user.id)
    if membership is None:
        # Token claims an org the mirror doesn't confirm (e.g. member just
        # removed). Authorization follows the mirror: personal scope only.
        logger.warning(
            f"User {user.id} carries org {identity.org_id} in token "
            "but has no membership row — personal scope applied"
        )
        return None, None

    # Cloud contract: refine the access-log org_id from the provider's raw
    # string (stashed by get_current_user) to OUR local Organization.id, now
    # that org context is confirmed against the membership mirror. Access log
    # only — never a Prometheus label. Cloud inherits this on submodule bump.
    request.state.org_id = org.id
    return org.id, membership.role
