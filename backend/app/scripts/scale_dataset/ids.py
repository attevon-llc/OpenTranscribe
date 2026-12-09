"""Deterministic identities for cloned rows (plan section 7.3, "Ids").

Public ids are ``uuid5(namespace(dataset), "<table>:<seed_key>:<clone>")``: the same dataset id and
seed always give the same uuid, and two datasets never collide. Integer keys come from a block the
builder reserved on each table's sequence; :class:`IdCursor` hands them out in build order, which is
fixed, so a count-only pass and the write pass agree row for row.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter

ROOT_NAMESPACE = uuid.UUID("0b0b1f3e-7c55-5a64-9d6e-5ca1e5ca1e00")
DATASET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
EMAIL_DOMAIN = "loadtest.invalid"


def check_dataset_id(dataset: str) -> str:
    """Return ``dataset`` if it is usable in an email local part and a storage prefix."""
    if not DATASET_ID_RE.match(dataset):
        raise ValueError(f"dataset id must match {DATASET_ID_RE.pattern}, got {dataset!r}")
    return dataset


def namespace(dataset: str) -> uuid.UUID:
    """The uuid5 namespace of one dataset id."""
    return uuid.uuid5(ROOT_NAMESPACE, check_dataset_id(dataset))


def clone_uuid(dataset: str, table: str, seed_key: str, clone: str | int) -> uuid.UUID:
    """The public uuid of one cloned row."""
    return uuid.uuid5(namespace(dataset), f"{table}:{seed_key}:{clone}")


def user_email(dataset: str, n: int) -> str:
    """The login of bot ``n`` of a dataset (a ``.invalid`` address, so it can never receive mail)."""
    return f"{check_dataset_id(dataset)}-{n}@{EMAIL_DOMAIN}"


class IdCursor:
    """Hands out consecutive integer ids per table from reserved bases.

    ``bases`` maps table name to the last id *before* the reserved block (the value the sequence
    returned before it was moved past the block). A cursor with no bases counts from zero, which is
    how the sizing pass learns how many ids to reserve.
    """

    def __init__(self, bases: dict[str, int] | None = None) -> None:
        """Start every table at its block's base (zero when ``bases`` is empty)."""
        self._bases = dict(bases or {})
        self.taken: Counter[str] = Counter()

    def take(self, table: str) -> int:
        """The next unused id of ``table``."""
        self.taken[table] += 1
        return self._bases.get(table, 0) + self.taken[table]


def email_regex(dataset: str) -> str:
    """A Postgres regex matching exactly this dataset's bot logins (not a longer dataset id)."""
    return rf"^{re.escape(check_dataset_id(dataset))}-[0-9]+@{re.escape(EMAIL_DOMAIN)}$"


def org_slug_regex(dataset: str) -> str:
    """A Postgres regex matching exactly this dataset's organization slugs (``<id>-org-<n>``).

    A prefix would also match the organizations of a dataset whose id starts with ``<id>-org-``.
    """
    return rf"^{re.escape(check_dataset_id(dataset))}-org-[0-9]+$"
