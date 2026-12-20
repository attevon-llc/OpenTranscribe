"""Dependency aliases that open a route to service tokens with one scope (issue #1393).

A service token authenticates only on a route whose EVERY auth path carries the same
``Security(..., scopes=[...])`` declaration (FastAPI "OAuth2 scopes",
<https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/>): the scopes travel down to
``get_current_user``, whose ``SecurityScopes`` the service-token resolver checks. A route
declared with plain ``Depends`` refuses every service token, so routes are closed by default.

Human sessions are unaffected: a scope restricts service tokens only.

To open a route: replace each of its auth dependencies with the alias for the scope, use
``media_*_grant_refusal`` instead of ``Depends(refuse_under_support_grant)``, and add one row
to ``tests/fixtures/service_token_routes.py``. ``tests/unit/auth/test_service_token_scope_declarations.py``
fails when the route and the table disagree, or when only some auth paths were converted.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Security

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.core.service_scopes import SCOPE_MEDIA_DELETE
from app.core.service_scopes import SCOPE_MEDIA_READ
from app.core.service_scopes import SCOPE_MEDIA_SUBMIT
from app.models.user import User
from app.services.access.request_context import RequestContext

MediaSubmitContext = Annotated[
    RequestContext, Security(get_current_context, scopes=[SCOPE_MEDIA_SUBMIT])
]
MediaSubmitUser = Annotated[User, Security(get_current_active_user, scopes=[SCOPE_MEDIA_SUBMIT])]
MediaReadContext = Annotated[
    RequestContext, Security(get_current_context, scopes=[SCOPE_MEDIA_READ])
]
MediaReadUser = Annotated[User, Security(get_current_active_user, scopes=[SCOPE_MEDIA_READ])]
MediaDeleteContext = Annotated[
    RequestContext, Security(get_current_context, scopes=[SCOPE_MEDIA_DELETE])
]
MediaDeleteUser = Annotated[User, Security(get_current_active_user, scopes=[SCOPE_MEDIA_DELETE])]

#: ``refuse_under_support_grant`` for a submit route's ``dependencies=[...]``.
media_submit_grant_refusal = Security(refuse_under_support_grant, scopes=[SCOPE_MEDIA_SUBMIT])
#: The same for a delete route's ``dependencies=[...]``.
media_delete_grant_refusal = Security(refuse_under_support_grant, scopes=[SCOPE_MEDIA_DELETE])
