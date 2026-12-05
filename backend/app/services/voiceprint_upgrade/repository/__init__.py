"""Every SQL statement of the voiceprint upgrade (repository layer, ``rules/database.md``).

One function per statement, split by concern: ``runs`` (the run row and its totals), ``items``
(scope pages, the file claim, progress), ``scans`` (the keyset scans of the rebuild and re-match
phases), ``reviews`` (the review queue) and ``exports`` (the admin CSV). Callers use
``from app.services.voiceprint_upgrade import repository`` and ``repository.<function>``.

Each function takes the caller's ``Session`` and plain arguments, returns plain data (frozen
dataclasses, never ORM rows), and **never commits**: the caller owns the transaction, so a worker
keeps the three-phase session shape (a short read session, no session while it calls the engine
or OpenSearch, a short write session; ``app/tasks/CLAUDE.md``).

Rules every function follows:

* integer keys inside (``id``), UUIDs only as returned columns for the layers above;
* set-based: a page of speakers is one statement (``unnest``), never a query per row;
* keyset paging only, never ``OFFSET``; every page is bounded by ``MAX_PAGE``;
* parameters are always bound; no SQL text is built from values.

Every number stored or returned here (``quality``, review ``confidence``) is **raw cosine**.
"""

from __future__ import annotations

from app.services.voiceprint_upgrade.repository._common import MAX_PAGE
from app.services.voiceprint_upgrade.repository.exports import CsvPage
from app.services.voiceprint_upgrade.repository.exports import CsvRow
from app.services.voiceprint_upgrade.repository.exports import review_csv_page
from app.services.voiceprint_upgrade.repository.items import ClaimedItem
from app.services.voiceprint_upgrade.repository.items import Cursor
from app.services.voiceprint_upgrade.repository.items import FileClaim
from app.services.voiceprint_upgrade.repository.items import ItemPageCounts
from app.services.voiceprint_upgrade.repository.items import ItemUpdate
from app.services.voiceprint_upgrade.repository.items import claim_next_file
from app.services.voiceprint_upgrade.repository.items import done_since
from app.services.voiceprint_upgrade.repository.items import harmonize_file_phases
from app.services.voiceprint_upgrade.repository.items import insert_items_page
from app.services.voiceprint_upgrade.repository.items import item_status_counts
from app.services.voiceprint_upgrade.repository.items import mark_items
from app.services.voiceprint_upgrade.repository.items import scopes_of_speakers
from app.services.voiceprint_upgrade.repository.reviews import NewReview
from app.services.voiceprint_upgrade.repository.reviews import ReviewCursor
from app.services.voiceprint_upgrade.repository.reviews import ReviewRow
from app.services.voiceprint_upgrade.repository.reviews import ReviewScope
from app.services.voiceprint_upgrade.repository.reviews import count_open_reviews
from app.services.voiceprint_upgrade.repository.reviews import get_review
from app.services.voiceprint_upgrade.repository.reviews import insert_reviews
from app.services.voiceprint_upgrade.repository.reviews import list_reviews
from app.services.voiceprint_upgrade.repository.reviews import reown_reviews
from app.services.voiceprint_upgrade.repository.reviews import resolve_review
from app.services.voiceprint_upgrade.repository.reviews import void_open_reviews_of_owner
from app.services.voiceprint_upgrade.repository.reviews import void_open_reviews_of_speakers
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.repository.runs import bump_totals
from app.services.voiceprint_upgrade.repository.runs import complete_run_exists
from app.services.voiceprint_upgrade.repository.runs import create_run_if_absent
from app.services.voiceprint_upgrade.repository.runs import get_run
from app.services.voiceprint_upgrade.repository.runs import latest_run
from app.services.voiceprint_upgrade.repository.runs import open_run
from app.services.voiceprint_upgrade.repository.runs import replace_totals
from app.services.voiceprint_upgrade.repository.runs import set_engine_fingerprint
from app.services.voiceprint_upgrade.repository.runs import set_run_progress
from app.services.voiceprint_upgrade.repository.runs import set_run_state
from app.services.voiceprint_upgrade.repository.runs import set_throttle
from app.services.voiceprint_upgrade.repository.scans import ClusterRef
from app.services.voiceprint_upgrade.repository.scans import ProfileRef
from app.services.voiceprint_upgrade.repository.scans import RematchSpeaker
from app.services.voiceprint_upgrade.repository.scans import clusters_to_rebuild
from app.services.voiceprint_upgrade.repository.scans import human_linked_speakers
from app.services.voiceprint_upgrade.repository.scans import machine_identity_speakers
from app.services.voiceprint_upgrade.repository.scans import profiles_to_rebuild

__all__ = [
    "ClaimedItem",
    "ClusterRef",
    "CsvPage",
    "CsvRow",
    "Cursor",
    "FileClaim",
    "ItemPageCounts",
    "ItemUpdate",
    "MAX_PAGE",
    "NewReview",
    "ProfileRef",
    "RematchSpeaker",
    "ReviewCursor",
    "ReviewRow",
    "ReviewScope",
    "RunRow",
    "bump_totals",
    "claim_next_file",
    "clusters_to_rebuild",
    "count_open_reviews",
    "create_run_if_absent",
    "done_since",
    "get_review",
    "get_run",
    "harmonize_file_phases",
    "human_linked_speakers",
    "insert_items_page",
    "insert_reviews",
    "item_status_counts",
    "complete_run_exists",
    "latest_run",
    "list_reviews",
    "machine_identity_speakers",
    "mark_items",
    "open_run",
    "profiles_to_rebuild",
    "replace_totals",
    "reown_reviews",
    "resolve_review",
    "review_csv_page",
    "scopes_of_speakers",
    "set_engine_fingerprint",
    "set_run_progress",
    "set_run_state",
    "set_throttle",
    "void_open_reviews_of_owner",
    "void_open_reviews_of_speakers",
]
