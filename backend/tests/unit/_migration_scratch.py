"""Shared scaffolding for the per-revision migration-consistency tests."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import make_url

from app.core.config import settings

VERSIONS_DIR = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def revision_path(revision: str) -> Path:
    """Path of the Alembic revision file ``revision``."""
    return VERSIONS_DIR / f"{revision}.py"


def load_revision(revision: str) -> ModuleType:
    """Import the revision module by file path (the versions directory is not a package)."""
    spec = importlib.util.spec_from_file_location(revision, revision_path(revision))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def scratch_database(tag: str) -> Iterator[Engine]:
    """An empty database of our own on the test server, named ``ot_<tag>_<random>_test``."""
    name = f"ot_{tag}_{uuid.uuid4().hex[:10]}_test"
    url = make_url(settings.DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    scratch = create_engine(url.set(database=name))
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield scratch
    finally:
        scratch.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
