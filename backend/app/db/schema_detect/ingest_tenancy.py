"""Schema detection, v389-v433: erasure ledger, ingest artifacts, tenancy, support access.

The erasure ledger, file facts, recorded-date provenance, redaction coverage, overlap timing,
the super-admin link flag, tenant-owned tags/collections/names, duration provenance,
support-access grants and the per-file transcription request. ``matches_v433`` is the
shared fingerprint the newer arms build on.

``probe()`` issues this era's queries in the order the ladder always has; ``ARMS`` is this
era's slice of the newest-first ladder (``ladder.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.db.schema_detect._chain import Step
from app.db.schema_detect._chain import chain_arms
from app.db.schema_detect._chain import chain_matcher
from app.db.schema_detect.auth_identity import matches_v388

if TYPE_CHECKING:
    from app.db.schema_detect.catalog import Catalog
    from app.db.schema_detect.ladder import Arm


@dataclass(frozen=True)
class IngestTenancyFacts:
    """Probe answers for v389-v433."""

    has_erasure_ledger: bool
    has_file_facts: bool
    has_recorded_date_provenance: bool
    has_redaction_coverage: bool
    has_overlap_timing_columns: bool
    has_platform_super_admin_link_authorized: bool
    has_tag_org_unique: bool
    has_media_playback_path: bool
    has_collection_org_unique: bool
    has_speaker_profile_tenant_unique: bool
    has_duration_source: bool
    has_support_access_grant: bool
    has_requested_options: bool


def probe(cat: Catalog, tables: list[str]) -> IngestTenancyFacts:
    """Ask this era's questions of *cat*, in ladder order."""
    return IngestTenancyFacts(
        # v389: the GDPR Art. 17 erasure ledger. Probed on the CHECK rather than on the
        # table, because the constraint is the part that carries the guarantee — a hand-made
        # `erasure_ledger` without `ck_erasure_ledger_counters_numeric` is a table that can
        # store the personal data the ledger exists not to retain, and re-running the
        # revision is exactly the right repair for it.
        has_erasure_ledger="erasure_ledger" in tables
        and cat.has_constraint("ck_erasure_ledger_counters_numeric"),
        # v390: file_facts — the deterministic ingest artifacts (#383 Phase 2). Probed on the
        # table rather than on a column, because the whole revision is one CREATE TABLE.
        has_file_facts="file_facts" in tables,
        # v391: recorded_date + its provenance on media_file. Probed on the CHECK rather than
        # on the column deliberately — the constraint is the half of the revision that carries
        # the design (a date with no source is unrepresentable), and keying on it means a
        # database left with the columns but not the CHECKs by a partial run falls through to
        # v390 and re-runs v391, which the idempotent DDL handles. Keying on the column would
        # stamp that database as done and leave the rule unenforced.
        has_recorded_date_provenance=cat.has_constraint("ck_media_file_recorded_date_provenance"),
        # v392: media_file.redaction_coverage — which detectors a finished scan actually ran.
        # Single-marker revision (one ADD COLUMN, no constraint), so unlike v391 there is no
        # rule to key on and the column IS the fingerprint.
        has_redaction_coverage=cat.has_column("media_file", "redaction_coverage"),
        # v393: file_pipeline_timing's transcribe/diarize overlap markers. Three ADD COLUMNs,
        # no constraint, so a column IS the fingerprint — the same shape v392's
        # has_redaction_coverage uses. `transcript_ready_ms` is the probe rather than one of
        # the two diarize columns only because it is the one the revision's own docstring
        # calls the perceived-latency marker; all three land in one statement, so any of them
        # would do.
        has_overlap_timing_columns=cat.has_column("file_pipeline_timing", "transcript_ready_ms"),
        # v397: user.platform_super_admin_link_authorized — the escape hatch for
        # account_linking's super_admin JIT-link refusal (issue #993). Single ADD
        # COLUMN, no constraint, so the column is the fingerprint — same shape as v392's
        # has_redaction_coverage / v393's has_overlap_timing_columns. Numbered v397, not
        # v394: see the revision file's docstring for why (a reserved-but-unmerged range).
        has_platform_super_admin_link_authorized=cat.has_column(
            "user", "platform_super_admin_link_authorized"
        ),
        # v420: tenant-owned tags (issue #1050). Keyed on uq_tag_org_name rather than on
        # tag.organization_id: the index is created LAST, after the backfill, so a run that
        # died mid-backfill leaves the column without it and correctly re-runs v420.
        has_tag_org_unique=cat.has_index("uq_tag_org_name"),
        # v421: media_file.playback_path, the browser-playable rendition of an original no
        # browser decodes. Single ADD COLUMN, so the column is the fingerprint.
        has_media_playback_path=cat.has_column("media_file", "playback_path"),
        # v422: tenant-owned collections (issue #1051). Keyed on uq_collection_org_name,
        # created LAST (after the backfill), for the same reason as v420's marker.
        has_collection_org_unique=cat.has_index("uq_collection_org_name"),
        # v430: per-tenant unique names on speaker profiles, speaker collections and
        # vocabulary (issue #1110). Keyed on uq_speaker_profile_user_tenant_name, the index
        # the revision creates LAST (after the tenant-stamp backfill).
        has_speaker_profile_tenant_unique=cat.has_index("uq_speaker_profile_user_tenant_name"),
        # v431: media_file.duration_source — where `duration` came from (issue #969).
        # Single-marker revision (one ADD COLUMN plus one CHECK, no backfill), so the
        # column IS the fingerprint — the same shape v392/v393 use.
        has_duration_source=cat.has_column("media_file", "duration_source"),
        # v432: support-access grants (issue #1122). Keyed on the CHECK the revision creates
        # LAST, so a database interrupted part-way through the revision does not look finished
        # and is re-run (every statement in it is idempotent).
        has_support_access_grant="support_access_grant" in tables
        and cat.has_constraint("ck_support_access_grant_target_kind"),
        # v433: the per-file transcription request (issues #1203, #1202, #1198). Keyed on the
        # last column the revision adds; the watch-source default drop has no marker of its own.
        has_requested_options=cat.has_column("media_file", "requested_disable_diarization"),
    )


# Each arm is v388's fingerprint plus every step up to its own, so a step lists only what its
# revision adds. Every revision here only adds, so the older arm needs no exclusion of the
# newer one: the newer arm is strictly more specific and the ladder returns the FIRST match.
_STEPS: tuple[Step, ...] = (
    ("v389_add_erasure_ledger", (lambda f: f.tenancy.has_erasure_ledger,)),
    ("v390_add_file_facts", (lambda f: f.tenancy.has_file_facts,)),
    (
        "v391_add_recorded_date_provenance",
        (lambda f: f.tenancy.has_recorded_date_provenance,),
    ),
    ("v392_add_redaction_coverage", (lambda f: f.tenancy.has_redaction_coverage,)),
    ("v393_add_overlap_timing_columns", (lambda f: f.tenancy.has_overlap_timing_columns,)),
    (
        "v397_add_platform_super_admin_link_authorized",
        (lambda f: f.tenancy.has_platform_super_admin_link_authorized,),
    ),
    ("v420_add_tag_organization_id", (lambda f: f.tenancy.has_tag_org_unique,)),
    ("v421_add_media_playback_path", (lambda f: f.tenancy.has_media_playback_path,)),
    ("v422_add_collection_tenancy", (lambda f: f.tenancy.has_collection_org_unique,)),
    (
        "v430_per_tenant_speaker_and_vocab_names",
        (lambda f: f.tenancy.has_speaker_profile_tenant_unique,),
    ),
    ("v431_add_media_duration_provenance", (lambda f: f.tenancy.has_duration_source,)),
    ("v432_support_access_grant", (lambda f: f.tenancy.has_support_access_grant,)),
    (
        "v433_add_requested_transcription_options",
        (lambda f: f.tenancy.has_requested_options,),
    ),
)

ARMS: tuple[Arm, ...] = chain_arms(matches_v388, _STEPS)

#: The newest fingerprint of this era, the base the governance era builds on.
matches_v433 = chain_matcher(matches_v388, _STEPS)
