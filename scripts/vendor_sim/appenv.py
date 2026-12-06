"""Import the app's own rules on the host: ``select_windows`` and ``assign_speakers``.

``app.core.config`` creates its temp directory on import (``/app/temp`` in the image), so the host
points it at the system temp directory first. Nothing is read from the environment beyond that.
"""

from __future__ import annotations

import os
import tempfile

from parity._reuse import ensure_backend_importable


def prepare() -> None:
    """Set the temp dir default and make the backend importable."""
    os.environ.setdefault('TEMP_DIR', tempfile.gettempdir())
    ensure_backend_importable()
