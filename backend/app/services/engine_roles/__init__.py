"""Self-healing for work that depends on an engine role (embeddings, PII, toxicity, ...).

A task whose engine role cannot serve (its model failed to load and the engine answers 503,
the engine is unreachable, it does not serve the model) must neither hang nor retry forever.
The life of such a task:

1. ``backoff.RetryPolicy``: bounded retries, exponential backoff with full jitter (Celery's own
   ``get_exponential_backoff_interval``), the engine's ``Retry-After`` honoured as a floor.
2. ``waiting``: once the retries are spent, the task's ``Task`` row is parked as ``waiting``
   with a fixed "waiting for <role>: <reason>" sentence, which the API shows.
3. ``redrive``: ``system.health_check`` re-queues waiting rows, a bounded batch per pass, as
   soon as ``health`` (the engine's per-role health) reports the role ready.

``roles`` names the roles; ``unavailable`` decides which failures mean "the role is not
serving" (anything else keeps its task's own failure path).
"""
