"""Speaker rows a "who said X" candidate could match: one bounded, permission-scoped statement.

``candidate_speaker_rows`` reads every candidate's rows in ONE ``UNION ALL`` (each branch
ordered by speaker id and capped at ``cap + 1`` so the caller can tell a candidate that
overflowed), instead of one query per candidate. The predicates are a deliberate
over-approximation of the Python match ladder in ``speaker_roster``: a false positive costs one
extra row scored and rejected, a false negative is what they must avoid.

Nothing commits; the session comes first.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import not_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union_all
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.services.chat.speaker_name_text import _FUZZY_MAX_LENGTH_DELTA
from app.services.files.file_availability import available_pred
from app.services.privacy.redact_view import PrivacyView
from app.services.privacy.redact_view import hidden_suggestion_clause
from app.services.privacy.redact_view import machine_identity_clauses
from app.services.privacy.redact_view import visible_display_name_expr
from app.utils.speaker_name_rules import EMBEDDING_SUGGESTION_SOURCES
from app.utils.sql_like import escape_like


def _candidate_column_clause(column: Any, cand_norm: str) -> Any:
    """One SQL predicate bounding whether *column* could match *cand_norm* under ANY ladder rung.

    *cand_norm* is already normalized; the rungs are those of :func:`match_candidate`.

    A deliberate OVER-approximation of the ladder, not a re-implementation of
    it in SQL — this only decides which rows are worth reading from Postgres.
    :func:`match_candidate` still runs the real ladder in Python against
    whatever rows this fetches, so a SQL false POSITIVE costs one extra row
    scored and rejected — never a wrong match. A SQL false NEGATIVE is what
    this function must avoid:

    - exact / unique token-subset / the no_space and Korean prefix rungs are
      all, after normalization, a CONTAINMENT check in one direction or the
      other ("Dana" inside "Dana Smith", or a short CJK/Korean roster name
      inside a longer scriptio-continua run) — covered by the ``ilike`` and
      ``strpos`` clauses below, one per direction.
    - the fuzzy (short-typo) rung is approximated, not covered exactly: a
      genuine edit-distance search needs either reading every row (what this
      function exists to avoid) or a trigram index this deployment does not
      have. A typo is a small edit and rarely changes the first two
      characters, so "same length class, same leading two characters" is
      used as a bounded stand-in — narrower than the real fuzzy rung (a typo
      IN the first two characters is missed), a documented trade against
      reading the caller's whole roster to catch it.
    """
    if not cand_norm:
        return None
    escaped = escape_like(cand_norm)
    clauses = [
        column.ilike(f"%{escaped}%", escape="\\"),  # cand_norm found INSIDE column
        func.strpos(cand_norm, func.lower(column)) > 0,  # column found INSIDE cand_norm
    ]
    if len(cand_norm) >= 2:
        prefix = escape_like(cand_norm[:2])
        clauses.append(
            and_(
                column.ilike(f"{prefix}%", escape="\\"),
                func.abs(func.length(column) - len(cand_norm)) <= _FUZZY_MAX_LENGTH_DELTA,
            )
        )
    return or_(*clauses)


def _candidate_filter(columns: tuple[Any, ...], cand_norm: str) -> Any:
    """OR *cand_norm*'s per-column clauses across every raw name column.

    ``canonical_speaker_label`` picks ONE of them per row, so a row is worth reading if ANY of
    its raw columns plausibly relates to the candidate.
    """
    clauses = [
        c for c in (_candidate_column_clause(col, cand_norm) for col in columns) if c is not None
    ]
    if not clauses:
        return None
    return or_(*clauses)


_ROW_COLUMNS = (
    Speaker.name,
    Speaker.display_name,
    Speaker.suggested_name,
    Speaker.confidence,
    Speaker.suggestion_source,
    Speaker.verified,
    Speaker.identity_source,
    Speaker.profile_id,
    Speaker.media_file_id,
)


def _candidate_columns(view: PrivacyView, accessible_files: Any) -> tuple[Any, ...]:
    """The raw name columns a candidate may match, with machine-made names gated by policy."""
    # While a file's voiceprints are off, the names a voiceprint made are not candidate
    # columns (#1280): the Python ladder below would drop them through the label anyway, but a
    # hidden row fetched here still counts against the row cap, and a cap that trips only for a
    # hidden name tells the asker that the name exists.
    name_hidden, _link_hidden = machine_identity_clauses(view, accessible_files)
    suggestion_hidden = hidden_suggestion_clause(view, accessible_files)

    # A suggested name is a candidate-bearing column only when a voiceprint match produced it
    # (and the file's policy still lets it be shown): an LLM suggestion is not the speaker's
    # name, so "who said X" must not find a speaker through it (the label it would then
    # resolve to is the placeholder).
    voiceprint_suggested_name = case(
        (
            and_(
                Speaker.suggestion_source.in_(sorted(EMBEDDING_SUGGESTION_SOURCES)),
                not_(suggestion_hidden),
            ),
            Speaker.suggested_name,
        ),
        else_=None,
    )
    return (Speaker.name, visible_display_name_expr(name_hidden), voiceprint_suggested_name)


def candidate_speaker_rows(
    db: Session,
    view: PrivacyView,
    accessible_sq: Any,
    file_uuids: list[str] | None,
    candidates: list[str],
    cap: int,
) -> list[list[Any]]:
    """For each normalized candidate, the speaker rows that could plausibly match it.

    Rows come from accessible, non-quarantined files only, narrowed to ``file_uuids`` when the
    turn carries an explicit scope. Each candidate's list holds at most ``cap + 1`` rows in
    speaker-id order (one past the cap says it overflowed); a candidate no predicate can be
    built for yields an empty list. ONE statement for all candidates.
    """
    columns = _candidate_columns(view, select(accessible_sq))
    branches: list[Any] = []
    for position, cand in enumerate(candidates):
        clause = _candidate_filter(columns, cand)
        if clause is None:
            continue
        branch = (
            select(*_ROW_COLUMNS, literal(position).label("candidate"))
            .join(MediaFile, MediaFile.id == Speaker.media_file_id)
            .where(Speaker.media_file_id.in_(select(accessible_sq)), available_pred(), clause)
            .order_by(Speaker.id)
            .limit(cap + 1)
        )
        if file_uuids is not None:
            branch = branch.where(MediaFile.uuid.in_(file_uuids))
        branches.append(select(branch.subquery()))
    grouped: list[list[Any]] = [[] for _ in candidates]
    if not branches:
        return grouped
    for row in db.execute(union_all(*branches)).all():
        grouped[row.candidate].append(row)
    return grouped
