"""Real behavioral tests for ``app/api/error_handlers.py`` (issue #474).

The static-method builder class ``ErrorHandler`` (the decorator and the builders no handler used were deleted by BE-7a).
No DB, no network.

``handle_database_errors`` was deleted (#914 STEP 6, issue #431 grep confirmed zero
call sites under ``app/`` -- its only importer anywhere was this test file). It caught
a plain ``except Exception`` around the wrapped function, which reclassified any
``HTTPException`` the wrapped function raised into an opaque 500 -- the exact
passthrough defect ``test_http_exception_passthrough.py`` exists to catch at other
call sites. Its 12 test cases (the two Success/SQLAlchemyError/GenericException/Logging
classes) went with it.
"""

from __future__ import annotations

from app.api.error_handlers import ErrorHandler


class TestErrorHandlerInternalError:
    def test_default_message_is_generic(self):
        exc = ErrorHandler.internal_error()
        assert exc.status_code == 500
        assert exc.detail == "Internal server error"

    def test_custom_message_overrides_the_default(self):
        exc = ErrorHandler.internal_error("Redaction service unavailable")
        assert exc.status_code == 500
        assert exc.detail == "Redaction service unavailable"
