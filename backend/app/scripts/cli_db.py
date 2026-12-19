"""The one place an ``app.scripts`` CLI opts out of the API's ``statement_timeout``.

These tools walk whole tables (backfills, re-verification, seeding); a statement cancelled at
the API's 30 s bound would leave them half done. Importing this module is free: the engine (and
with it the settings) is only built when a CLI calls :func:`release_cli_statement_timeout`,
and a CLI calls it only on a path that talks to the database, so DB-free subcommands (for
example ``demo_seed subset``) still run on a host with no database and no ``/app``.
"""


def release_cli_statement_timeout() -> None:
    """Stop the API's ``statement_timeout`` applying to this CLI process's connections."""
    from app.db.base import engine
    from app.db.migration_connection import release_statement_timeout

    release_statement_timeout(engine)
