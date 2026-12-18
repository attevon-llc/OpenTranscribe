"""SQL of the erasure ledger's restore from its journal (#442).

The repository layer of :func:`app.services.privacy.ledger.restore_from_journal`; the sweep reads
are :mod:`app.services.privacy.ledger_queries`. Takes the session first and never commits. Plan:
``tests/unit/privacy/test_erasure_ledger_plans.py``.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry

#: Rows per round trip when the whole ledger's uuids are streamed.
_UUID_PAGE = 2000


def journalled_uuids(db: Session) -> Iterator[str]:
    """Every ledger entry's uuid, streamed (``yield_per``): one column, never whole rows.

    https://docs.sqlalchemy.org/en/20/orm/queryguide/api.html#fetching-large-result-sets-with-yield-per
    """
    for (u,) in db.query(ErasureLedgerEntry.uuid).yield_per(_UUID_PAGE):
        yield str(u)
