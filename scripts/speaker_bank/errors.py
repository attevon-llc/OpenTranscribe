"""The one error the bank raises for a refusal the operator must read (exit code 1)."""

from __future__ import annotations


class BankError(Exception):
    """A bank invariant failed: an immutable file would change, a manifest disagrees, a row is invalid."""
