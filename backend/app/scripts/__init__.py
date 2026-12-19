"""Operator and maintenance CLIs (``python -m app.scripts.<name>``).

Importing the package runs before any CLI module, so the API's 30 s ``statement_timeout`` is
released here: these tools walk whole tables (backfills, re-verification, seeding) and a
cancelled statement would leave them half done. Nothing in the API process imports this package.
"""

from app.db.base import engine
from app.db.migration_connection import release_statement_timeout

release_statement_timeout(engine)
