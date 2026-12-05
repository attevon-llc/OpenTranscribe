"""The one place the upgrade's phase modules open a database session.

Every phase reads in one short session, works with none open, and writes in another
(``app/tasks/CLAUDE.md``). Opening them through this module lets the session-lifetime test swap
a depth-tracking stand-in for all phases at once.
"""

from app.db.session_utils import session_scope

__all__ = ["session_scope"]
