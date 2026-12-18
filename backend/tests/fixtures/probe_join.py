"""Wait out a background redaction detector probe so it cannot outlive the test that started it."""

from __future__ import annotations

import sys


def join_inflight_detector_probe(timeout: float = 120) -> bool:
    """Join ``app.services.redaction.detector_probe._probe_thread`` if one is alive.

    Reads the module only if already imported, so tests that never touch redaction do not
    pay an import. Returns True if it had to wait on a live thread. Fails if the thread is still
    running after ``timeout`` seconds.
    """
    probe = sys.modules.get("app.services.redaction.detector_probe")
    thread = getattr(probe, "_probe_thread", None)
    if thread is None or not thread.is_alive():
        return False
    thread.join(timeout=timeout)
    assert not thread.is_alive(), "a redaction detector probe started by this test is still running"
    return True
