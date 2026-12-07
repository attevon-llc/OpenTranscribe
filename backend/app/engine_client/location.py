"""Where the engine listens, as the backend and every worker read it.

``OT_ENGINE_URL`` is the engine's address inside the compose network (``docker-compose.yml``
sets it on the backend and every worker). gRPC (``client.engine_target``), the HTTP health
probes (``health``) and the OpenAI-compatible embeddings endpoint (``services.embeddings``) all
derive from this one value.
"""

from __future__ import annotations

from typing import Final

from app.core.env import env_str

URL_ENV: Final = "OT_ENGINE_URL"

#: The engine's listener inside the compose network.
DEFAULT_URL: Final = "http://ot-engine:8710"


def engine_base_url() -> str:
    """The engine's base URL, without a trailing slash."""
    return env_str(URL_ENV, DEFAULT_URL).strip().rstrip("/")
