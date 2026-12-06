"""ML Commons model registration by name, against OpenSearch's own model registry.

The one caller is the admin register endpoint: an explicit operator action. Bootstrap never
registers (v0.8.0, FD-7); it adopts a model the cluster already has. Mixed into
:class:`~app.services.search.ml_model_service.OpenSearchMLModelService`.
"""

import logging
import re
import time
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.services.search.ml_model_host import MLModelHost

logger = logging.getLogger(__name__)

#: Characters OpenSearch ML Commons accepts in a model description. Anything else
#: fails the WHOLE registration with `action_request_validation_exception`, so the
#: description — pure metadata nobody's code reads back — must never be able to
#: sink the operation. Found live: the registry description "50+ languages" made
#: the Settings UI's Download & deploy 500 on its first real use, because `+` is
#: not in the allowed set.
_DESCRIPTION_ALLOWED = re.compile(r"[^A-Za-z0-9 .,!?():@\-_'/\"]")


def _safe_description(description: str) -> str:
    """Reduce a description to the charset ML Commons accepts.

    Disallowed characters become spaces (then collapsed) rather than being
    deleted, so "50+ languages" degrades to "50 languages" instead of fusing
    words together.
    """
    return re.sub(r"  +", " ", _DESCRIPTION_ALLOWED.sub(" ", description)).strip()


# Model registration task polling
_REGISTRATION_POLL_INTERVAL = 2.0  # seconds
_REGISTRATION_MAX_WAIT = 300  # 5 minutes max wait for model registration


class MLModelRegistrationMixin(MLModelHost):
    """Register models with ML Commons (mixed into ``OpenSearchMLModelService``)."""

    def register_model(
        self,
        model_name: str,
        model_version: str = "1.0.1",
        model_format: str = "TORCH_SCRIPT",
        description: str = "",
    ) -> str | None:
        """Register a pretrained model in OpenSearch.

        Args:
            model_name: HuggingFace model name (e.g., 'sentence-transformers/all-MiniLM-L6-v2')
            model_version: Model version string
            model_format: Model format - TORCH_SCRIPT or ONNX
            description: Optional description

        Returns:
            Model ID if registration started successfully, None on error.
        """
        if not self._ensure_client():
            return None

        # Ensure ML settings are configured
        self.configure_ml_settings()

        try:
            # Build the model registration request
            register_body: dict[str, Any] = {
                "name": model_name,
                "version": model_version,
                "model_format": model_format,
            }

            if description:
                register_body["description"] = _safe_description(description)

            # Register the model
            assert self._client is not None
            response = self._client.transport.perform_request(
                "POST",
                "/_plugins/_ml/models/_register",
                body=register_body,
            )

            task_id = response.get("task_id")
            if not task_id:
                logger.error(f"No task_id returned for model registration: {response}")
                return None

            logger.info(f"Model registration started: {model_name}, task_id={task_id}")

            # Poll for completion
            model_id = self._wait_for_registration(task_id)
            if model_id:
                logger.info(f"Model registered successfully: {model_name} -> {model_id}")
            return model_id

        except (OpenSearchException, KeyError, TypeError) as e:
            logger.exception(f"Failed to register model {model_name}: {e}")
            return None

    def _wait_for_registration(
        self,
        task_id: str,
        *,
        max_wait: float = _REGISTRATION_MAX_WAIT,
        poll_interval: float = _REGISTRATION_POLL_INTERVAL,
    ) -> str | None:
        """Wait for model registration task to complete.

        Args:
            task_id: The registration task ID.
            max_wait: Ceiling in seconds. Defaults to the module constant; only
                overridden by tests so they don't pay the real ~300s ceiling.
            poll_interval: Seconds between polls. Same override rationale as `max_wait`.

        Returns:
            Model ID if registration succeeded, None otherwise.
        """
        start_time = time.time()

        while (time.time() - start_time) < max_wait:
            try:
                assert self._client is not None
                task_response = self._client.transport.perform_request(
                    "GET",
                    f"/_plugins/_ml/tasks/{task_id}",
                )

                state = task_response.get("state", "").upper()

                if state == "COMPLETED":
                    model_id: str | None = task_response.get("model_id")
                    return model_id

                if state in ("FAILED", "FAILED_REGISTER"):
                    error = task_response.get("error", "Unknown error")
                    logger.error(f"Model registration failed: {error}")
                    return None

                # Still in progress
                logger.debug(f"Registration task {task_id} state: {state}")
                time.sleep(poll_interval)

            except (OpenSearchException, KeyError, TypeError) as e:
                logger.warning(f"Error polling registration task: {e}", exc_info=True)
                time.sleep(poll_interval)

        logger.error(f"Model registration timed out after {max_wait}s")
        return None
