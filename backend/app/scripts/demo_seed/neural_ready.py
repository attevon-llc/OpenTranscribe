"""Hold the demo seed until neural search can embed what it indexes.

Indexing a file while the embedding model is still registering writes its chunks text-only, and
that is permanent: ``search_index_maintenance`` repairs files with no chunks, not files with
text-only ones (``services/search/neural_bootstrap.py``'s docstring), and the demo runs no worker
afterwards anyway. A seed that beat the model would open a public demo whose search is
keyword-only for every item, so the seed runs the same bootstrap the API does, under the same
lock, and refuses to start until it reports ready.
"""

from __future__ import annotations

import sys
import time

#: Ceiling for the model to register and deploy. demo-reset.sh's ``up --wait`` allows 900 s for
#: the whole stack; a cold local registration measured 30-90 s, a remote download longer.
NEURAL_WAIT_SECONDS = 600.0
_POLL_SECONDS = 10.0


def wait_for_neural_search(
    timeout: float = NEURAL_WAIT_SECONDS, poll: float = _POLL_SECONDS
) -> bool:
    """Run the neural bootstrap until it is ready or disabled, or ``timeout`` passes.

    Args:
        timeout: Seconds to keep trying before giving up.
        poll: Seconds between attempts.

    Returns:
        True when neural search is ready or switched off; False (with the reason on stderr)
        when it never became ready.
    """
    from app.core.constants.search import NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS
    from app.services.search.neural_bootstrap import ensure_neural_search_bootstrap
    from app.tasks.search.search_maintenance_task import NEURAL_BOOTSTRAP_LOCK_KEY
    from app.utils.task_lock import task_lock_manager

    deadline = time.monotonic() + timeout
    reason = "the API's own bootstrap held the lock the whole time"
    while True:
        # The API's startup path and the beat self-heal take this lock; running the sequence
        # beside either of them can deploy a model the other is still registering.
        with task_lock_manager.acquire_lock(
            NEURAL_BOOTSTRAP_LOCK_KEY, timeout=NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS
        ) as acquired:
            if acquired:
                result = ensure_neural_search_bootstrap()
                if result.state in ("ok", "disabled"):
                    print(f"neural search: {result.state}")
                    return True
                reason = f"{result.stage}: {result.detail}"
        if time.monotonic() >= deadline:
            print(
                f"neural search is not ready after {timeout:.0f} s ({reason}); seeding now "
                "would index every item without embeddings, for good",
                file=sys.stderr,
            )
            return False
        time.sleep(poll)
