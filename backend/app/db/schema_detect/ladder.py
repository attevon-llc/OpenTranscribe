"""The schema-detection ladder: every probe's answer, and every arm newest first.

``run_migrations()`` stamps an untracked database at the FIRST arm of ``LADDER`` whose
predicate holds, then lets Alembic apply everything above it. Stamping too high skips DDL the
database never received, so the order of ``LADDER`` is the contract:

* ``collect_facts`` runs every probe of every era, oldest era first, before any arm is
  evaluated: the ladder's queries and their order do not depend on which arm matches.
* ``LADDER`` is the eras' ``ARMS`` slices concatenated newest era first. Within an era the
  newest revision comes first.

A new revision gets its probe in the newest era's ``probe()`` (and a field on its facts
class) and its arm at the TOP of that era's ``ARMS``; ``tests/unit/tooling/test_schema_detection_ladder.py``
pins every arm's position.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.db.schema_detect import auth_identity
from app.db.schema_detect import cloud_seams
from app.db.schema_detect import data_safety
from app.db.schema_detect import governance
from app.db.schema_detect import ingest_tenancy
from app.db.schema_detect import legacy
from app.db.schema_detect import privacy_rights
from app.db.schema_detect.auth_identity import AuthIdentityFacts
from app.db.schema_detect.cloud_seams import CloudSeamsFacts
from app.db.schema_detect.data_safety import DataSafetyFacts
from app.db.schema_detect.governance import GovernanceFacts
from app.db.schema_detect.ingest_tenancy import IngestTenancyFacts
from app.db.schema_detect.legacy import LegacyFacts
from app.db.schema_detect.privacy_rights import PrivacyRightsFacts

if TYPE_CHECKING:
    from app.db.schema_detect.catalog import Catalog


@dataclass(frozen=True)
class SchemaFacts:
    """Every probe's answer for one database, grouped by era."""

    tables: tuple[str, ...]
    legacy: LegacyFacts
    seams: CloudSeamsFacts
    auth: AuthIdentityFacts
    tenancy: IngestTenancyFacts
    governance: GovernanceFacts
    data_safety: DataSafetyFacts
    privacy: PrivacyRightsFacts


#: One ladder entry: a predicate over the facts, and the revision to stamp when it holds.
Arm = tuple[Callable[[SchemaFacts], bool], str]


def collect_facts(cat: Catalog, tables: list[str]) -> SchemaFacts:
    """Ask every era's questions of *cat*, oldest era first (keyword order is call order)."""
    legacy_facts = legacy.probe(cat, tables)
    return SchemaFacts(
        tables=tuple(tables),
        legacy=legacy_facts,
        seams=cloud_seams.probe(cat, tables),
        auth=auth_identity.probe(cat, tables, has_auth_config=legacy_facts.has_auth_config),
        tenancy=ingest_tenancy.probe(cat, tables),
        governance=governance.probe(cat, tables),
        data_safety=data_safety.probe(cat, tables),
        privacy=privacy_rights.probe(cat, tables),
    )


LADDER: tuple[Arm, ...] = (
    privacy_rights.ARMS
    + data_safety.ARMS
    + governance.ARMS
    + ingest_tenancy.ARMS
    + auth_identity.ARMS
    + cloud_seams.ARMS
    + legacy.ARMS
)


#: What an untracked database is stamped at when no arm matches.
BASELINE_REVISION = "v010_baseline"


def detect_version(cat: Catalog, tables: list[str]) -> str | None:
    """The Alembic revision to stamp an untracked database at.

    ``None`` when there is no ``user`` table (nothing to stamp). Otherwise every probe runs
    first and the first matching arm of ``LADDER`` wins, ``BASELINE_REVISION`` when none does.
    """
    if "user" not in tables:
        return None

    facts = collect_facts(cat, tables)
    for matches, revision in LADDER:
        if matches(facts):
            return revision
    return BASELINE_REVISION
