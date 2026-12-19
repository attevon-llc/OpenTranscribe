"""Wire schema of ``GET /health/ready``."""

from typing import Literal

from pydantic import BaseModel


class ReadinessResponse(BaseModel):
    """Readiness: ``ready`` (200) or ``not_ready`` (503) with each probe's outcome.

    Attributes:
        status: ``ready`` when every critical dependency answered.
        checks: Probe name to its short outcome text (for example ``ok`` or an error class).
    """

    status: Literal["ready", "not_ready"]
    checks: dict[str, str]
