"""Coded defaults and limits of processing jobs: the task secret handoff."""

# Lifetime of a credential handed to a Celery task through the encrypted Redis handoff
# (utils/task_secret_handoff.py) instead of as a broker argument. It must outlive: time in
# the queue (allowance), every retry backoff of process_youtube_url_task (30 + 120 + 480 s)
# and the failed attempts that precede each retry (early, retriable failures: allowance each).
# Each attempt reads the secret once at its start, so a long download does not extend it.
TASK_SECRET_QUEUE_ALLOWANCE_SECONDS = 3600
TASK_SECRET_RETRY_BACKOFF_TOTAL_SECONDS = 30 + 120 + 480
TASK_SECRET_FAILED_ATTEMPT_ALLOWANCE_SECONDS = 900
TASK_SECRET_HANDOFF_TTL_SECONDS = (
    TASK_SECRET_QUEUE_ALLOWANCE_SECONDS
    + TASK_SECRET_RETRY_BACKOFF_TOTAL_SECONDS
    + 3 * TASK_SECRET_FAILED_ATTEMPT_ALLOWANCE_SECONDS
)
