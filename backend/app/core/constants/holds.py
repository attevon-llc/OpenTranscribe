"""Coded defaults and limits of legal and content holds."""

#: Placing and releasing organization holds (issue #1276): one budget per user across both POSTs.
#: A hold is rare and deliberate; the limit is a brake on a runaway script, not a workflow.
ORG_HOLD_RATE_LIMIT = "30/hour"
#: Placing and releasing the instance administrator's platform holds (``/admin/holds``, v467): one
#: budget per user across both POSTs, the same brake as the organization's.
ADMIN_HOLD_RATE_LIMIT = "30/hour"
