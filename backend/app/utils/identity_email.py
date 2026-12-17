"""The one rule for an email address used as an account identity: compare it without case.

RFC 5321 section 2.4 lets a mail server treat the local part as case-sensitive, but no
mainstream provider does, and a person types their address however they like. OWASP's
Authentication Cheat Sheet ("User IDs") says user ids should be case-insensitive: ``Alice`` and
``alice`` must be the same account. Releases before this one stored an address as typed and
compared it exactly in some places and lower-cased in others, so an account registered as
``Mixed@Example.com`` could never log in (audit D9).

Every write of ``user.email`` (and ``user_invitation.email``) stores
:func:`normalize_identity_email` of the value, and every identity lookup matches
``lower(email)`` through :func:`identity_email_match`, which the ``ix_user_lower_email`` /
``uq_user_lower_email`` expression index serves. The form is ``str.strip().lower()``, not
``casefold()``: the lookup compares against PostgreSQL ``lower()``, and ``casefold`` maps some
letters (``ß`` to ``ss``) that ``lower()`` leaves alone, so a casefolded key could miss its row.

Docs: https://www.rfc-editor.org/rfc/rfc5321#section-2.4,
https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#user-ids
"""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy import SQLColumnExpression
from sqlalchemy import func


def normalize_identity_email(value: str) -> str:
    """The stored and compared form of an identity email: surrounding space removed, lower case.

    Args:
        value: An address as typed or as an identity provider asserted it.

    Returns:
        ``value.strip().lower()``.
    """
    return value.strip().lower()


def identity_email_order(
    email_column: SQLColumnExpression[str], id_column: SQLColumnExpression[int]
) -> tuple[ColumnElement, ...]:
    """The one order that picks a row when legacy accounts differ only in case.

    The account stored in the normalised (lower-case) spelling first, then the oldest (lowest
    id). It depends on the stored rows alone, never on how the address was typed, so a single
    lookup, the batch lookup and the direct-SQL login all choose the same account for an
    address. (Before audit D9, login always reached the lower-case row.)
    """
    return ((email_column == func.lower(email_column)).desc(), id_column.asc())


def identity_email_match(
    email_column: SQLColumnExpression[str], id_column: SQLColumnExpression[int], email: str
) -> tuple[ColumnElement[bool], tuple[ColumnElement, ...]]:
    """The filter and ordering that resolve an address to at most one account.

    Matches ``lower(email)`` against the normalised address. Accounts that predate this rule
    and differ only in case (left as they were by revision ``v502``) all match; the ordering
    (:func:`identity_email_order`) makes the answer deterministic.

    Args:
        email_column: The ``email`` column of the account table.
        id_column: Its integer primary key.
        email: The address to look up, as given.

    Returns:
        ``(where, order_by)``: apply both, then take the first row.
    """
    where = func.lower(email_column) == normalize_identity_email(email)
    return where, identity_email_order(email_column, id_column)
