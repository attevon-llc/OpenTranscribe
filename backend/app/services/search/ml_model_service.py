"""OpenSearch ML Commons model management service for neural search.

This service manages ML models in OpenSearch for native neural search,
eliminating the need for client-side embedding generation.

Supports both online (HuggingFace) and offline (local file) model registration
for air-gapped deployments. The service class is composed from three mixins:
registration (``ml_model_registration``), deployment (``ml_model_deployment``) and
ingest pipelines (``ml_ingest_pipelines``). The client is owned HERE (``__init__`` /
``_ensure_client``) and every mixin reaches it through ``self._ensure_client()``, so
patching this module's ``get_opensearch_client`` takes effect for all of them.
"""

import logging
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException

from app.core.exceptions import ServiceUnavailableError
from app.services.opensearch_service import get_opensearch_client
from app.services.search.ml_ingest_pipelines import MLIngestPipelineMixin
from app.services.search.ml_model_deployment import _IN_FLIGHT_STATES
from app.services.search.ml_model_deployment import MLModelDeploymentMixin
from app.services.search.ml_model_registration import MLModelRegistrationMixin

logger = logging.getLogger(__name__)


class OpenSearchMLModelService(
    MLModelDeploymentMixin, MLModelRegistrationMixin, MLIngestPipelineMixin
):
    """Manages ML models in OpenSearch for neural search.

    Provides methods to:
    - Configure ML Commons cluster settings
    - Register pretrained models
    - Deploy/undeploy models
    - Manage neural ingest pipelines
    - Query model status
    """

    def __init__(self) -> None:
        """Connect to OpenSearch; ML cluster settings are applied on first use."""
        self._client = get_opensearch_client()
        self._ml_settings_configured = False

    def _ensure_client(self) -> bool:
        """Ensure OpenSearch client is available."""
        if self._client is None:
            self._client = get_opensearch_client()
        return self._client is not None

    def configure_ml_settings(self) -> bool:
        """Configure cluster settings for ML workloads.

        Sets:
        - plugins.ml_commons.only_run_on_ml_node: false
          (Allow ML tasks on any node, not just dedicated ML nodes)
        - plugins.ml_commons.native_memory_threshold: 99
          (Allow models to use up to 99% of native memory)
        - plugins.ml_commons.jvm_heap_memory_threshold: 95
          (Raised from the 85 default — see below. This is the sibling of the
          native-memory setting above, and leaving it at its default while raising
          that one is what produced the failure this comment exists to explain.)

        ⚠️ **Why the JVM heap threshold is raised (#495 follow-on).** ML Commons
        refuses inference when *instantaneous* JVM heap-used exceeds this percentage,
        and the neural ingest pipeline runs inference for every document — so one
        moment over the line fails an entire bulk load with
        ``circuit_breaking_exception: Memory Circuit Breaker is open``. Measured on
        the dev cluster while it happened: **heap 89%** against the 85 default.

        That was a FALSE trip, not memory exhaustion. Heap-used includes
        uncollected young-generation garbage, and the same node measured
        ``old gen 382 MB`` of a 4 GB heap moments later — a live working set under
        10%, with a 36 MB chunk index. Bulk indexing fills young gen with garbage
        faster than G1 collects it, so a healthy cluster reads as an exhausted one
        for as long as it takes a collection to run.

        95 rather than 99: it matches OpenSearch's own parent-breaker convention and
        keeps a real backstop for genuine exhaustion, which is what this setting is
        for. Disabling it outright would trade a false positive for no protection.

        Returns:
            True if settings were configured successfully.
        """
        if not self._ensure_client():
            logger.warning("OpenSearch client not available, skipping ML settings")
            return False

        if self._ml_settings_configured:
            return True

        try:
            settings_body = {
                "persistent": {
                    "plugins.ml_commons.only_run_on_ml_node": False,
                    "plugins.ml_commons.native_memory_threshold": 99,
                    "plugins.ml_commons.jvm_heap_memory_threshold": 95,
                    "plugins.ml_commons.model_access_control_enabled": False,
                }
            }

            assert self._client is not None
            self._client.cluster.put_settings(body=settings_body)
            self._ml_settings_configured = True
            logger.info("ML Commons cluster settings configured successfully")
            return True

        except OpenSearchException as e:
            logger.exception(f"Failed to configure ML Commons settings: {e}")
            return False

    def get_model_status(self, model_id: str, *, raise_on_error: bool = False) -> dict[str, Any]:
        """Get the status of a registered model.

        Args:
            model_id: The OpenSearch model ID.
            raise_on_error: If True, an unreachable registry raises instead of reading
                as an empty dict. Lookups that act on "no such model" (refusing a
                switch, deploying) must pass it.

        Returns:
            Dict with model state and info, or an empty dict when the model is unknown
            (or, without ``raise_on_error``, when the registry could not answer).

        Raises:
            ServiceUnavailableError: ``raise_on_error`` and the lookup failed.
        """
        if not self._ensure_client():
            if raise_on_error:
                raise ServiceUnavailableError("The ML model registry is unavailable.")
            return {}

        try:
            assert self._client is not None
            response = self._client.transport.perform_request(
                "GET",
                f"/_plugins/_ml/models/{model_id}",
            )

            return {
                "model_id": model_id,
                "name": response.get("name", ""),
                "state": response.get("model_state", "UNKNOWN"),
                "version": response.get("version", ""),
                "model_format": response.get("model_format", ""),
                "deployed": response.get("model_state", "").upper() == "DEPLOYED",
            }

        except NotFoundError:
            return {}
        except OpenSearchException as e:
            logger.warning(f"Could not get model status for {model_id}: {e}", exc_info=True)
            if raise_on_error:
                raise ServiceUnavailableError("The ML model registry is unavailable.") from e
            return {}

    def list_models(
        self, deployed_only: bool = False, *, raise_on_error: bool = False
    ) -> list[dict[str, Any]]:
        """List all registered models.

        Args:
            deployed_only: If True, only return deployed models.
            raise_on_error: If True, an unreachable registry raises instead of reading
                as an empty list. Lookups that act on "no such model" (registering a
                duplicate, refusing a switch) must pass it.

        Returns:
            List of model info dicts.
        """
        if not self._ensure_client():
            if raise_on_error:
                raise ServiceUnavailableError("The ML model registry is unavailable.")
            return []

        try:
            # ⚠️ ML Commons stores model CHUNK documents in this same index, and they
            # carry the same `name` as their parent. A `match_all` therefore returns
            # mostly chunks: on a cluster with two models registered, 172 documents
            # were chunks and the real model docs did not make the `size` window at
            # all. Chunk ids are `<model_id>_<n>`, so `find_model_by_name` handed a
            # CHUNK id to deploy — which 500s, which left the model-switch guard
            # answering 409 forever and made a non-default embedding model impossible
            # to adopt through the app. Chunks are exactly the documents carrying
            # `chunk_number`; model documents never do.
            search_body: dict[str, Any] = {
                "query": {"bool": {"must_not": [{"exists": {"field": "chunk_number"}}]}},
                "size": 100,
            }

            assert self._client is not None
            response = self._client.transport.perform_request(
                "POST",
                "/_plugins/_ml/models/_search",
                body=search_body,
            )

            models = []
            hits = response.get("hits", {}).get("hits", [])

            for hit in hits:
                source = hit.get("_source", {})
                model_state = source.get("model_state", "UNKNOWN").upper()

                if deployed_only and model_state != "DEPLOYED":
                    continue

                models.append(
                    {
                        "model_id": hit.get("_id", ""),
                        "name": source.get("name", ""),
                        "state": model_state,
                        "version": source.get("version", ""),
                        "model_format": source.get("model_format", ""),
                        "deployed": model_state == "DEPLOYED",
                        "algorithm": source.get("algorithm", ""),
                    }
                )

            return models

        except Exception as e:
            logger.error(f"Failed to list models: {e}")
            if raise_on_error:
                raise ServiceUnavailableError("The ML model registry is unavailable.") from e
            return []

    def find_model_by_name(self, model_name: str) -> str | None:
        """Find a model ID by its name.

        Several registrations can share a name (a registration whose task outlived its wait is
        followed by a second one). The DEPLOYED one wins, then one still being registered or
        deployed, then any other; the first match alone could be an undeployed duplicate.

        Args:
            model_name: The model name to search for.

        Returns:
            Model ID if found, None when the registry was read and has no such model.

        Raises:
            ServiceUnavailableError: The registry could not be read, which says
                nothing about whether the model exists.
        """
        matches = [m for m in self.list_models(raise_on_error=True) if m.get("name") == model_name]
        if not matches:
            return None

        def _rank(model: dict[str, Any]) -> int:
            state = str(model.get("state", "")).upper()
            if state == "DEPLOYED":
                return 0
            return 1 if state in _IN_FLIGHT_STATES else 2

        best = min(matches, key=_rank)  # min() is stable: ties keep search order
        model_id: str | None = best.get("model_id")
        return model_id


# Module-level singleton
_ml_model_service: OpenSearchMLModelService | None = None


def get_ml_model_service() -> OpenSearchMLModelService:
    """Get the ML model service singleton."""
    global _ml_model_service
    if _ml_model_service is None:
        _ml_model_service = OpenSearchMLModelService()
    return _ml_model_service
