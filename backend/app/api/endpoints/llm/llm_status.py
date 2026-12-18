"""
LLM Status API endpoints
"""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.endpoints.auth import get_current_active_user
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.models.user import User
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_service import is_llm_available
from app.services.llm.llm_settings_outage import LLM_SETTINGS_UNREADABLE_MESSAGE
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/status")
async def get_llm_status(
    current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """
    Check if LLM services are available for the current user

    Returns:
        Dictionary containing LLM availability status and details
    """
    user_id = current_user.id
    # The handler needs nothing more from the request session, which the auth dependency
    # left in an open transaction. Release it before dialling the provider (3 s timeout),
    # so a poll from every open tab does not pin a pool connection for the round trip.
    await run_in_threadpool(db.close)
    try:
        # Check if LLM is available for this user
        try:
            is_available = await is_llm_available(user_id=user_id, task=None)
        except SQLAlchemyError:
            logger.error("LLM settings could not be read for status check", exc_info=True)
            return {
                "available": False,
                "user_id": user_id,
                "provider": None,
                "model": None,
                "context_window": None,
                "status": "settings_unavailable",
                "message": LLM_SETTINGS_UNREADABLE_MESSAGE,
            }

        # context_window: the resolved service's window, so chat's token panel does not
        # depend on /api/llm-settings/status, which is unmounted without llm.user_settings.
        status_info: dict[str, Any] = {
            "available": is_available,
            "user_id": user_id,
            "context_window": None,
        }

        if is_available:
            # Get additional info about the configured LLM
            try:
                # Reads the settings through its own session: off the event loop.
                llm_service = await run_in_threadpool(
                    LLMService.create_from_settings, user_id=user_id, task=None
                )
                if llm_service:
                    status_info.update(
                        {
                            "provider": llm_service.config.provider.value,
                            "model": llm_service.config.model,
                            "context_window": llm_service.config.max_tokens,
                            "message": "LLM service is available and configured",
                        }
                    )
                    llm_service.close()
                else:
                    status_info.update(
                        {
                            "provider": None,
                            "model": None,
                            "message": "LLM service is not configured",
                        }
                    )
            except (LLMConfigurationError, SQLAlchemyError, ValueError, OSError) as e:
                logger.warning(f"Error getting LLM service details: {e}", exc_info=True)
                status_info.update(
                    {
                        "provider": "unknown",
                        "model": "unknown",
                        "message": "LLM service encountered an error. Check server logs for details.",
                    }
                )
        else:
            status_info.update(
                {
                    "provider": None,
                    "model": None,
                    "message": "LLM service is not available. Please configure an LLM provider in your settings or check your server configuration.",
                }
            )

        return status_info

    except Exception as e:
        logger.exception(f"Error checking LLM status: {e}")
        return {
            "available": False,
            "user_id": user_id,
            "provider": None,
            "model": None,
            "context_window": None,
            "message": "An error occurred while checking LLM status. Check server logs for details.",
        }


@router.post("/test-connection")
def test_llm_connection(
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """
    Test connection to the configured LLM service

    Returns:
        Dictionary containing connection test results
    """
    try:
        with llm_settings_outage_as_503():
            llm_service = LLMService.create_from_settings(user_id=current_user.id, task=None)
        if llm_service is None:
            return {
                "success": False,
                "message": "No LLM service configured",
                "details": "Please configure an LLM provider in your settings",
            }

        # Test the connection
        success, message = llm_service.validate_connection()

        llm_service.close()

        return {
            "success": success,
            "message": message,
            "provider": llm_service.config.provider.value,
            "model": llm_service.config.model,
        }

    except DomainError:
        raise
    except Exception as e:
        logger.exception(f"Error testing LLM connection: {e}")
        return {
            "success": False,
            "message": "Connection test failed due to an unexpected error. Check server logs for details.",
            "provider": "unknown",
            "model": None,
        }
