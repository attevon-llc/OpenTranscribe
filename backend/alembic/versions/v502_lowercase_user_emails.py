"""Store every account email in lower case where that names no other account (audit D9).

Why
---
Releases up to this one stored an address as typed (``Mixed@Example.com``; pydantic's
``EmailStr`` lowers only the domain), while password login lower-cased what was typed and
compared it exactly. An account registered in mixed case could never sign in with its password,
and the same address in another case could register a second account. The application now
treats an identity email case-insensitively everywhere (``app.utils.identity_email``: every
write stores ``lower(btrim(email))``, every lookup matches ``lower(email)``; RFC 5321 section 2.4
and OWASP's Authentication Cheat Sheet, "User IDs"). This revision makes the stored data agree.

What it does
------------
* ``user.email`` becomes ``lower(btrim(email))`` for every account whose address is held by no
  other account in any case. Pending invitations (``user_invitation`` rows neither used nor
  revoked) get the same treatment, since accepting one creates an account under that address.
* Accounts that differ ONLY in case (``Ann@x.org`` and ``ann@x.org``) are left exactly as they
  are: merging or renaming one would hand a person's data or sign-in to another, and that is an
  administrator's decision. Sign-in resolves such an address deterministically (the account
  stored in lower case, else the oldest). The upgrade never fails on them. Two accounts count as
  one address when ``lower(btrim(email))`` agrees, the form the application stores
  (``normalize_identity_email``); the startup runner counts them the same way.
* ``system_settings`` ``auth.email_case_normalisation`` records JSON ``{"revision", "lowered",
  "invitations_lowered", "collisions", "recorded_at"}``: counts, and each colliding group as its
  account ids (no address is copied into the record). The record is written on every upgrade,
  also when nothing changed, and is this revision's detection marker. Each colliding group is
  also logged as a WARNING with its account ids.
* No DDL. The case-insensitive UNIQUE index ``uq_user_lower_email`` is built after the upgrade,
  concurrently, by the startup runner (``app.db.lookup_indexes.ensure_email_index``), and only
  when no colliding pair remains; until then the runner keeps the plain ``ix_user_lower_email``
  and logs an ERROR on every start. So the revision takes only the row locks of the rows it
  updates.

A re-run finds the record and changes nothing. The downgrade deletes the record and drops the
two indexes the startup runner built for this revision (``uq_user_lower_email``,
``ix_user_lower_email``), so a downgraded database matches the schema of the release before.
Lower-cased addresses stay: that is what every older release's login compared against already,
so there is nothing to restore (forward only on released data).

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v502_lowercase_user_emails
Revises: v501_drop_redundant_media_file_indexes
Create Date: 2026-12-17
"""

import json
import logging

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "v502_lowercase_user_emails"
down_revision = "v501_drop_redundant_media_file_indexes"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

#: ``system_settings`` key of the record. Mirrors
#: ``app.core.constants.auth.EMAIL_CASE_RECORD_KEY`` (pinned equal by the consistency test; a
#: migration does not import application code).
RECORD_KEY = "auth.email_case_normalisation"

RECORD_EXISTS_SQL = "SELECT 1 FROM system_settings WHERE key = :key"

#: Addresses held by more than one account once case and surrounding space are ignored.
COLLISIONS_SQL = """
    SELECT lower(btrim(email)) AS address, array_agg(id ORDER BY id) AS ids
      FROM "user"
  GROUP BY lower(btrim(email))
    HAVING count(*) > 1
  ORDER BY min(id)
"""

#: Every other account whose stored address is not already in the normalised form.
LOWER_USERS_SQL = """
    UPDATE "user" AS u
       SET email = lower(btrim(u.email))
     WHERE u.email <> lower(btrim(u.email))
       AND NOT EXISTS (
             SELECT 1 FROM "user" AS o
              WHERE o.id <> u.id AND lower(btrim(o.email)) = lower(btrim(u.email))
           )
"""

LOWER_INVITATIONS_SQL = """
    UPDATE user_invitation
       SET email = lower(btrim(email))
     WHERE email <> lower(btrim(email))
       AND used_at IS NULL
       AND revoked_at IS NULL
"""

RECORD_SQL = """
    INSERT INTO system_settings (key, value, description)
    VALUES (:key, :value, :description)
    ON CONFLICT (key) DO NOTHING
"""

RECORD_DESCRIPTION = (
    "What the v502 upgrade did to stored account emails: how many it lower-cased, and the "
    "account ids of each address held by accounts that differ only in case, which it left for "
    "an administrator. Written once."
)

DELETE_RECORD_SQL = "DELETE FROM system_settings WHERE key = :key"

#: The two ``lower(email)`` indexes ``app.db.lookup_indexes.ensure_email_index`` builds after
#: the upgrade (names mirror ``USER_LOWER_EMAIL_UNIQUE`` / ``USER_LOWER_EMAIL``; the
#: consistency test pins them equal). A downgrade must remove whichever exists.
RUNNER_INDEXES = ("uq_user_lower_email", "ix_user_lower_email")


def lower_and_record(conn) -> dict:
    """Lower-case every address that collides with no other account, and write the record.

    Module-level so the consistency test runs exactly what the upgrade runs.

    Returns:
        The record written, or ``{}`` when it already existed.
    """
    if conn.execute(sa.text(RECORD_EXISTS_SQL), {"key": RECORD_KEY}).first() is not None:
        return {}
    collisions = [[int(i) for i in ids] for _address, ids in conn.execute(sa.text(COLLISIONS_SQL))]
    lowered = int(conn.execute(sa.text(LOWER_USERS_SQL)).rowcount or 0)
    invitations = int(conn.execute(sa.text(LOWER_INVITATIONS_SQL)).rowcount or 0)
    record = {
        "revision": revision,
        "lowered": lowered,
        "invitations_lowered": invitations,
        "collisions": collisions,
        "recorded_at": str(conn.execute(sa.text("SELECT now()")).scalar()),
    }
    conn.execute(
        sa.text(RECORD_SQL),
        {"key": RECORD_KEY, "value": json.dumps(record), "description": RECORD_DESCRIPTION},
    )
    logger.info(
        "v502: lower-cased %d account email(s) and %d pending invitation(s) (recorded in "
        "system_settings %r)",
        lowered,
        invitations,
        RECORD_KEY,
    )
    for ids in collisions:
        logger.warning(
            "v502: accounts %s hold one email address in different case; left unchanged. "
            "Sign-in picks the lower-case spelling, else account %d. Rename or delete all but "
            "one to let the case-insensitive unique index be built.",
            ids,
            ids[0],
        )
    return record


def upgrade() -> None:
    """Lower-case the stored addresses that collide with no other account, and record it."""
    lower_and_record(op.get_bind())


def drop_record_and_indexes(conn) -> None:
    """Delete the record and the runner-built indexes. Module-level for the consistency test."""
    conn.execute(sa.text(DELETE_RECORD_SQL), {"key": RECORD_KEY})
    for name in RUNNER_INDEXES:
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))


def downgrade() -> None:
    """Delete the record and the runner-built indexes; lower-cased addresses stay."""
    drop_record_and_indexes(op.get_bind())
