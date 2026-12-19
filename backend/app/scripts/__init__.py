"""Operator and maintenance CLIs (``python -m app.scripts.<name>``).

Importing this package has no side effects. A CLI that talks to the database calls
``app.scripts.cli_db.release_cli_statement_timeout()`` on its DB path.
"""
