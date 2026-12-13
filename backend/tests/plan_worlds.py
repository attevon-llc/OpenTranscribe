"""Shared, library-shaped plan worlds for natural-mode plan tests.

A natural-mode plan test asserts the planner's OWN choice, so the world must be shaped like a
real library: a few heavy owners beside many light ones, tenants of very different sizes, and
tables large enough that a sequential scan costs more than an index read. One recipe serves
every hot-family plan module (files and admin listings, speakers and chat, auth and
permissions), so it is built once per schema into a cached ``ot_seed_*`` template
(``fixtures/seed_cache.py``) and each module runs on its own copy, statistics included.

Use it from a plan module::

    from plan_worlds import LIBRARY_SEED

    PLAN_SEED = LIBRARY_SEED                  # the module-level name seed_cache reads

    def test_x(seed_session, seed_handle): ...

``LIBRARY_SEED`` (all ids in the handle, every time fixed, no ``now()``):

- **Tenants.** Two organizations, ``org_a`` and ``org_b``.
- **Owners.** ``big_a`` (``org:admin`` of A) and ``big_b`` (``org:member`` of B) own
  ``BIG_FILES`` files each; ``SMALL_USERS`` light owners own ``SMALL_FILES`` each. A light owner
  ``i`` (0-based) is a member of A when ``i % 3 == 0``, of B when ``i % 3 == 1``, and personal
  only otherwise. Every tenth file of an organization member is personal (no organization).
- **Directory.** ``DIRECTORY_USERS`` accounts with no files, alternating between A and B: a
  provisioned directory makes ``user`` and ``organization_membership`` big enough that a lookup
  by key has a reason to use its index.
- **Files.** Status mostly ``completed`` (every 25th ``processing``, every 50th ``error``), seven
  languages, one in a hundred trashed. Uploads interleave owners, as real uploads do, so no
  owner's rows are physically clustered.
- **Speakers.** ``SPEAKERS_PER_FILE`` per file (``SPEAKER_00``..``SPEAKER_09``); speaker 0 of
  every seventh file is linked to one of its owner's profiles (``PROFILES_BIG`` per heavy
  owner, ``PROFILES_SMALL`` per light owner), dealt so each profile's files mix personal,
  organization, trashed and unfinished ones as the owner's files do.
- **Identities.** Every profile-linked speaker carries its profile's name as ``display_name``
  and is verified; speaker 2 of every ``SUGGESTED_EVERY``-th file (an organization file:
  ``rn % 20 = 1``) holds an unverified, medium-confidence suggestion (``Suggested 0``..
  ``Suggested 99``, per owner; a light owner's are ``Suggested 0``..``Suggested 9``).
- **Clusters.** ``CLUSTERS_BIG`` per heavy owner, ``CLUSTERS_SMALL`` per light owner, in the
  owner's main tenant; speaker 1 of every file is a member (``speaker.cluster_id`` set, so ten
  members a heavy cluster), every tenth cluster labelled, every fiftieth promoted to a profile.
- **Segments.** ``SEGMENTS_PER_FILE`` for each heavy owner's first ``SEGMENTED_FILES_PER_BIG``
  files (2,000 files in all), round-robin over that file's speakers.
- **Collections.** Per owner and tenant: ``BIG_ORG_COLLECTIONS`` organization collections for
  a heavy owner (every tenth ``restricted``), ``BIG_PERSONAL_COLLECTIONS`` personal ones, two
  for a light owner in each tenant they upload into. Every file sits in one collection of its
  owner in its own tenant, dealt round-robin in upload order, so no collection is empty.
- **Groups and shares.** ``GROUPS_PER_ORG`` groups per organization holding that
  organization's light members and some directory users, dealt round-robin so every group
  has members (``group_a`` holds ``small_member_a``). Each heavy owner shares 20 of their
  organization collections with light members and 10 with groups; light personal owners share
  a personal collection with each other.
- **Tags.** ``ORG_TAGS`` per organization, ``PERSONAL_TAGS`` per owner with personal files; two
  tags per file, from the file's own tenant.
- **Chat.** ``CHAT_MESSAGES`` messages: ten per conversation, 200 conversations per heavy owner
  and two per light owner, each in the owner's main tenant. Each assistant message names two
  of its owner's first 200 files in ``chat_message_source`` (the first cited); one source row
  in a hundred has lost its file (``media_file_id`` NULL, as a destroy leaves it).
- **Tasks.** One ``transcription`` row per file, in the state its file's status implies
  (``completed``, ``in_progress`` or ``failed``), created a minute after the upload, and a
  ``summarization`` row for every second completed file of each owner, in upload order:
  ``task`` grows with the library, as the pipeline leaves it.
- **Sessions and MFA.** ``refresh_token`` rows the way rotation and the sweep leave them:
  thousands per heavy owner, a few live, one in ``EXPIRED_EVERY`` expired and not yet swept, the
  rest revoked but not yet expired; ``user_mfa`` for every third account.

The collection, membership and session counts are what plan modules extend: one that needs a new
table filled adds a statement here (the key follows this file, so the template rebuilds once).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from tests.fixtures.seed_cache import Seed

if __name__ == "tests.plan_worlds":
    # A second module object would be a second recipe id: a second template of the same world.
    raise ImportError("import this module as `plan_worlds`, not `tests.plan_worlds`")

BIG_FILES = 20_000
SMALL_USERS = 50
SMALL_FILES = 200
DIRECTORY_USERS = 20_000
SPEAKERS_PER_FILE = 10
SEGMENTS_PER_FILE = 50
SEGMENTED_FILES_PER_BIG = 1_000
PROFILES_BIG = 200
PROFILES_SMALL = 5
BIG_ORG_COLLECTIONS = 100
BIG_PERSONAL_COLLECTIONS = 20
SMALL_COLLECTIONS = 2
GROUPS_PER_ORG = 10
ORG_TAGS = 50
PERSONAL_TAGS = 10
SUGGESTED_EVERY = 20
SUGGESTED_NAMES = 100
CLUSTERS_BIG = 2_000
CLUSTERS_SMALL = 4
CHAT_CONVERSATIONS_BIG = 200
CHAT_CONVERSATIONS_SMALL = 2
CHAT_MESSAGES_PER_CONVERSATION = 10
CHAT_MESSAGES = (
    2 * CHAT_CONVERSATIONS_BIG + SMALL_USERS * CHAT_CONVERSATIONS_SMALL
) * CHAT_MESSAGES_PER_CONVERSATION
SESSIONS_BIG = 3_000
SESSIONS_SMALL = 20
ACTIVE_SESSIONS_BIG = 10
ACTIVE_SESSIONS_SMALL = 2
#: One spent session row in this many has expired and waits for the sweep: the daily
#: ``auth.cleanup_expired_refresh_tokens`` deletes expired rows, and a row lives
#: ``JWT_REFRESH_TOKEN_EXPIRE_DAYS`` (7) days, so at most one day's expiries in eight sit unswept.
#: A world where most rows are expired makes ``expires_at > now()`` look selective, and the
#: planner reads every unexpired session of the platform instead of the user's live ones.
EXPIRED_EVERY = 8

#: Every time the world writes is fixed, so the template is not rebuilt daily.
BASE_TIME = "2026-01-01 00:00:00+00"
#: Expiry of a still-valid session: far enough ahead that a test run never passes it.
FUTURE_TIME = "2099-01-01 00:00:00+00"

_PREFIX = "plan-lib-"
_FILES = "plan-lib/%"


def _small_org(i: int, org_a: int, org_b: int) -> int | None:
    return org_a if i % 3 == 0 else org_b if i % 3 == 1 else None


def _exec(conn: Connection, sql: str, **params: Any) -> None:
    conn.execute(text(sql), params)


def _users(conn: Connection) -> dict[str, int]:
    emails = [f"{_PREFIX}big-a@example.com", f"{_PREFIX}big-b@example.com"]
    emails += [f"{_PREFIX}small-{i:03d}@example.com" for i in range(SMALL_USERS)]
    emails += [f"{_PREFIX}dir-{i:05d}@example.com" for i in range(DIRECTORY_USERS)]
    _exec(
        conn,
        'INSERT INTO "user" (uuid, email, hashed_password, full_name, is_active, is_superuser, '
        "role, platform_super_admin_link_authorized, auth_type, allow_local_fallback, "
        "must_change_password, email_verified, created_at, updated_at) "
        "SELECT gen_random_uuid(), e.email, 'plan-world-no-login', e.email, true, false, 'user', "
        "false, 'local', false, false, true, CAST(:base AS timestamptz), "
        "CAST(:base AS timestamptz) FROM unnest(CAST(:emails AS text[])) WITH ORDINALITY "
        "AS e(email, n) ORDER BY e.n",
        emails=emails,
        base=BASE_TIME,
    )
    rows = conn.execute(
        text('SELECT email, id FROM "user" WHERE email LIKE :p'), {"p": f"{_PREFIX}%"}
    ).all()
    return {email.removeprefix(_PREFIX).removesuffix("@example.com"): int(i) for email, i in rows}


def _organizations(conn: Connection) -> tuple[int, int]:
    rows = conn.execute(
        text(
            "INSERT INTO organization (uuid, name, is_active) VALUES "
            "(gen_random_uuid(), 'plan-library-a', true), "
            "(gen_random_uuid(), 'plan-library-b', true) RETURNING name, id"
        )
    ).all()
    ids = {str(name): int(org) for name, org in rows}
    return int(ids["plan-library-a"]), int(ids["plan-library-b"])


def _memberships(conn: Connection, ids: dict[str, int], org_a: int, org_b: int) -> None:
    rows: list[tuple[int, int, str]] = [
        (org_a, ids["big-a"], "org:admin"),
        (org_b, ids["big-b"], "org:member"),
    ]
    for i in range(SMALL_USERS):
        org = _small_org(i, org_a, org_b)
        if org is not None:
            rows.append((org, ids[f"small-{i:03d}"], "org:member"))
    rows += [
        (org_a if i % 2 == 0 else org_b, ids[f"dir-{i:05d}"], "org:member")
        for i in range(DIRECTORY_USERS)
    ]
    _exec(
        conn,
        "INSERT INTO organization_membership (organization_id, user_id, role) "
        "SELECT * FROM unnest(CAST(:orgs AS integer[]), CAST(:users AS integer[]), "
        "CAST(:roles AS text[]))",
        orgs=[r[0] for r in rows],
        users=[r[1] for r in rows],
        roles=[r[2] for r in rows],
    )


def _owners(ids: dict[str, int], org_a: int, org_b: int) -> list[tuple[int, int | None, int]]:
    """``(user, main organization or None, files)`` for every account that uploads."""
    owners: list[tuple[int, int | None, int]] = [
        (ids["big-a"], org_a, BIG_FILES),
        (ids["big-b"], org_b, BIG_FILES),
    ]
    owners += [
        (ids[f"small-{i:03d}"], _small_org(i, org_a, org_b), SMALL_FILES)
        for i in range(SMALL_USERS)
    ]
    return owners


def _media_files(conn: Connection, owners: list[tuple[int, int | None, int]]) -> None:
    _exec(
        conn,
        "INSERT INTO media_file (uuid, user_id, organization_id, filename, storage_path, "
        "file_size, content_type, status, language, duration, upload_time, completed_at, "
        "deleted_at, purge_after, trash_origin) "
        "SELECT gen_random_uuid(), o.uid, CASE WHEN n % 10 <> 0 THEN o.org END, "
        "'lib-' || n || '.wav', 'plan-lib/' || o.uid || '/' || n, 1000 + n, 'audio/wav', "
        "CASE WHEN n % 50 = 0 THEN 'error' WHEN n % 25 = 0 THEN 'processing' "
        "ELSE 'completed' END, (ARRAY['en','en','en','es','de','fr','ja'])[1 + n % 7], "
        "60 + n % 3600, t.at, "
        "CASE WHEN n % 25 <> 0 THEN t.at + interval '5 minutes' END, "
        "CASE WHEN n % 100 = 7 THEN t.at + interval '1 day' END, "
        "CASE WHEN n % 100 = 7 THEN t.at + interval '31 days' END, "
        "CASE WHEN n % 100 = 7 THEN 'user' END "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:orgs AS integer[]), "
        "CAST(:counts AS integer[])) AS o(uid, org, cnt) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS n "
        "CROSS JOIN LATERAL (SELECT CAST(:base AS timestamptz) "
        "+ n * interval '1 minute' + o.uid * interval '1 second' AS at) AS t "
        "ORDER BY n, o.uid",
        uids=[o[0] for o in owners],
        orgs=[o[1] for o in owners],
        counts=[o[2] for o in owners],
        base=BASE_TIME,
    )
    _exec(conn, "ANALYZE media_file")


#: Each seeded file with its rank among its owner's files (1-based, upload order).
_RANKED_FILES = (
    "SELECT id, user_id, organization_id, "
    "row_number() OVER (PARTITION BY user_id ORDER BY id) AS rn "
    f"FROM media_file WHERE storage_path LIKE '{_FILES}'"
)


def _speakers(conn: Connection, owners: list[tuple[int, int | None, int]], big: set[int]) -> None:
    _exec(
        conn,
        "INSERT INTO speaker_profile (uuid, user_id, organization_id, name) "
        "SELECT gen_random_uuid(), o.uid, o.org, 'Person ' || k "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:orgs AS integer[]), "
        "CAST(:counts AS integer[])) AS o(uid, org, cnt) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS k",
        uids=[o[0] for o in owners],
        orgs=[o[1] for o in owners],
        counts=[PROFILES_BIG if o[0] in big else PROFILES_SMALL for o in owners],
    )
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}), "
        "prof AS MATERIALIZED (SELECT id, user_id, "
        "row_number() OVER (PARTITION BY user_id ORDER BY id) - 1 AS k, "
        "count(*) OVER (PARTITION BY user_id) AS c FROM speaker_profile) "
        "INSERT INTO speaker (uuid, user_id, media_file_id, name, profile_id) "
        "SELECT gen_random_uuid(), f.user_id, f.id, 'SPEAKER_' || lpad(s::text, 2, '0'), "
        "CASE WHEN s = 0 AND f.rn % 7 = 0 THEN (SELECT p.id FROM prof p "
        # (m + m / c) % c, not m % c: with m % c a profile's files were rn = 7k + 7c*j, all one
        # residue mod 100, so every one of profile 1's files was personal (rn % 10 = 0) and every
        # one of profile 2's trashed (rn % 100 = 7). Shifting by one each lap mixes the classes.
        "WHERE p.user_id = f.user_id AND p.k = ((f.rn / 7) + (f.rn / 7) / p.c) % p.c) END "
        "FROM f CROSS JOIN generate_series(0, :last) AS s ORDER BY f.id, s",
        last=SPEAKERS_PER_FILE - 1,
    )
    _exec(conn, "ANALYZE speaker")
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}) "
        "INSERT INTO transcript_segment (uuid, media_file_id, speaker_id, start_time, end_time, "
        "text, is_overlap) "
        "SELECT gen_random_uuid(), f.id, sp.id, k * 6.0, k * 6.0 + 5.5, "
        "'segment ' || k || ' of file ' || f.rn || ' in the plan library', false "
        "FROM f CROSS JOIN generate_series(0, :last) AS k "
        "JOIN speaker sp ON sp.media_file_id = f.id "
        "AND sp.name = 'SPEAKER_' || lpad((k % :speakers)::text, 2, '0') "
        "WHERE f.user_id = ANY(CAST(:big AS integer[])) AND f.rn <= :files ORDER BY f.id, k",
        last=SEGMENTS_PER_FILE - 1,
        speakers=SPEAKERS_PER_FILE,
        big=sorted(big),
        files=SEGMENTED_FILES_PER_BIG,
    )


def _identities(conn: Connection) -> None:
    _exec(
        conn,
        "UPDATE speaker s SET display_name = p.name, verified = true "
        "FROM speaker_profile p WHERE s.profile_id = p.id",
    )
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}) "
        "UPDATE speaker s SET suggested_name = 'Suggested ' || ((f.rn / :every) % :names), "
        "confidence = 0.6, verified = false "
        "FROM f WHERE s.media_file_id = f.id AND s.name = 'SPEAKER_02' AND f.rn % :every = 1",
        every=SUGGESTED_EVERY,
        names=SUGGESTED_NAMES,
    )


def _clusters(conn: Connection, owners: list[tuple[int, int | None, int]], big: set[int]) -> None:
    _exec(
        conn,
        "INSERT INTO speaker_cluster (uuid, user_id, organization_id, label, member_count, "
        "quality_score, created_at, updated_at) "
        "SELECT gen_random_uuid(), o.uid, o.org, "
        "CASE WHEN k % 10 = 0 THEN 'lib cluster ' || k END, 0, 0.5 + (k % 50) / 100.0, "
        "CAST(:base AS timestamptz) + k * interval '1 minute', "
        "CAST(:base AS timestamptz) + k * interval '1 minute' "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:orgs AS integer[]), "
        "CAST(:counts AS integer[])) AS o(uid, org, cnt) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS k ORDER BY k, o.uid",
        uids=[o[0] for o in owners],
        orgs=[o[1] for o in owners],
        counts=[CLUSTERS_BIG if o[0] in big else CLUSTERS_SMALL for o in owners],
        base=BASE_TIME,
    )
    _exec(
        conn,
        "WITH c AS (SELECT id, user_id, row_number() OVER (PARTITION BY user_id ORDER BY id) AS k "
        "FROM speaker_cluster), "
        "p AS (SELECT id, user_id, row_number() OVER (PARTITION BY user_id ORDER BY id) AS k "
        "FROM speaker_profile) "
        "UPDATE speaker_cluster sc SET promoted_to_profile_id = p.id FROM c JOIN p "
        "ON p.user_id = c.user_id AND p.k = c.k / 50 WHERE sc.id = c.id AND c.k % 50 = 0",
    )
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}), "
        "c AS (SELECT id, user_id, row_number() OVER (PARTITION BY user_id ORDER BY id) - 1 AS k, "
        "count(*) OVER (PARTITION BY user_id) AS cnt FROM speaker_cluster) "
        "INSERT INTO speaker_cluster_member (uuid, cluster_id, speaker_id, confidence, created_at) "
        "SELECT gen_random_uuid(), c.id, sp.id, 0.8, CAST(:base AS timestamptz) "
        "FROM f JOIN c ON c.user_id = f.user_id AND c.k = f.rn % c.cnt "
        "JOIN speaker sp ON sp.media_file_id = f.id AND sp.name = 'SPEAKER_01' "
        "ORDER BY c.id, sp.id",
        base=BASE_TIME,
    )
    _exec(
        conn,
        "UPDATE speaker s SET cluster_id = m.cluster_id FROM speaker_cluster_member m "
        "WHERE m.speaker_id = s.id",
    )
    _exec(
        conn,
        "UPDATE speaker_cluster c SET member_count = m.n FROM (SELECT cluster_id, count(*) AS n "
        "FROM speaker_cluster_member GROUP BY cluster_id) m WHERE m.cluster_id = c.id",
    )


def _collections(
    conn: Connection, owners: list[tuple[int, int | None, int]], big: set[int]
) -> None:
    rows: list[tuple[int, int | None, int]] = []
    for uid, org, _files in owners:
        if org is not None:
            rows.append((uid, org, BIG_ORG_COLLECTIONS if uid in big else SMALL_COLLECTIONS))
        rows.append((uid, None, BIG_PERSONAL_COLLECTIONS if uid in big else SMALL_COLLECTIONS))
    _exec(
        conn,
        "INSERT INTO collection (uuid, name, user_id, organization_id, visibility) "
        "SELECT gen_random_uuid(), 'lib-' || o.uid || '-' || coalesce(o.org, 0) || '-' || k, "
        "o.uid, o.org, CASE WHEN o.org IS NOT NULL AND k % 10 = 0 THEN 'restricted' "
        "ELSE 'organization' END "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:orgs AS integer[]), "
        "CAST(:counts AS integer[])) AS o(uid, org, cnt) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS k",
        uids=[r[0] for r in rows],
        orgs=[r[1] for r in rows],
        counts=[r[2] for r in rows],
    )
    # Rank each file inside its owner's tenant, not among all the owner's files: the owner
    # rank skips every tenth value in a tenant (every tenth upload is personal), which left
    # one collection in ten of each tenant empty.
    _exec(
        conn,
        "WITH f AS (SELECT id, user_id, organization_id, "
        "row_number() OVER (PARTITION BY user_id, organization_id ORDER BY id) AS rn "
        f"FROM media_file WHERE storage_path LIKE '{_FILES}'), "
        "c AS (SELECT id, user_id, coalesce(organization_id, 0) AS org, "
        "row_number() OVER (PARTITION BY user_id, organization_id ORDER BY id) - 1 AS k, "
        "count(*) OVER (PARTITION BY user_id, organization_id) AS cnt "
        "FROM collection WHERE name LIKE 'lib-%') "
        "INSERT INTO collection_member (uuid, collection_id, media_file_id) "
        "SELECT gen_random_uuid(), c.id, f.id FROM f JOIN c ON c.user_id = f.user_id "
        "AND c.org = coalesce(f.organization_id, 0) AND c.k = f.rn % c.cnt ORDER BY f.id",
    )


def _groups_and_shares(
    conn: Connection, ids: dict[str, int], org_a: int, org_b: int
) -> dict[str, int]:
    heads = {org_a: ids["big-a"], org_b: ids["big-b"]}
    _exec(
        conn,
        "INSERT INTO user_group (uuid, name, owner_id, organization_id) "
        "SELECT gen_random_uuid(), 'lib-group-' || g, o.owner, o.org "
        "FROM unnest(CAST(:orgs AS integer[]), CAST(:owners AS integer[])) AS o(org, owner) "
        "CROSS JOIN generate_series(1, :n) AS g",
        orgs=list(heads),
        owners=list(heads.values()),
        n=GROUPS_PER_ORG,
    )
    members: list[tuple[int, int]] = []
    smalls: dict[int, list[int]] = {org_a: [], org_b: []}
    for i in range(SMALL_USERS):
        org = _small_org(i, org_a, org_b)
        if org is not None:
            smalls[org].append(ids[f"small-{i:03d}"])
            members.append((org, ids[f"small-{i:03d}"]))
    # The first directory users join a group of the organization they belong to.
    members += [(org_a if i % 2 == 0 else org_b, ids[f"dir-{i:05d}"]) for i in range(400)]
    _exec(
        conn,
        "WITH g AS (SELECT id, organization_id, "
        "row_number() OVER (PARTITION BY organization_id ORDER BY id) - 1 AS k "
        "FROM user_group WHERE name LIKE 'lib-group-%'), "
        # The ordinal counts inside each organization: one counted over both alternates
        # between them, so every member of one landed in the odd-numbered groups only.
        "m AS (SELECT org, uid, row_number() OVER (PARTITION BY org ORDER BY n) - 1 AS r "
        "FROM unnest(CAST(:orgs AS integer[]), CAST(:users AS integer[])) "
        "WITH ORDINALITY AS m(org, uid, n)) "
        "INSERT INTO user_group_member (uuid, group_id, user_id, role, source) "
        "SELECT gen_random_uuid(), g.id, m.uid, 'member', 'manual' FROM m "
        "JOIN g ON g.organization_id = m.org AND g.k = m.r % :n",
        orgs=[m[0] for m in members],
        users=[m[1] for m in members],
        n=GROUPS_PER_ORG,
    )
    for org, head in heads.items():
        _exec(
            conn,
            "WITH c AS (SELECT id, row_number() OVER (ORDER BY id) AS k FROM collection "
            "WHERE user_id = :head AND organization_id = :org), "
            "g AS (SELECT id, row_number() OVER (ORDER BY id) - 1 AS k FROM user_group "
            "WHERE organization_id = :org), "
            "s AS (SELECT u, row_number() OVER () - 1 AS k "
            "FROM unnest(CAST(:smalls AS integer[])) AS u) "
            "INSERT INTO collection_share (uuid, collection_id, shared_by_id, target_type, "
            "target_user_id, target_group_id, permission) "
            "SELECT gen_random_uuid(), c.id, :head, 'user', s.u, NULL, "
            "CASE WHEN c.k % 2 = 0 THEN 'editor' ELSE 'viewer' END "
            "FROM c JOIN s ON s.k = c.k % :nsmall WHERE c.k <= 20 "
            "UNION ALL "
            "SELECT gen_random_uuid(), c.id, :head, 'group', NULL, g.id, 'viewer' "
            "FROM c JOIN g ON g.k = c.k % :ngroups WHERE c.k BETWEEN 21 AND 30",
            head=head,
            org=org,
            smalls=smalls[org],
            nsmall=len(smalls[org]),
            ngroups=GROUPS_PER_ORG,
        )
    personal = [ids[f"small-{i:03d}"] for i in range(SMALL_USERS) if i % 3 == 2]
    _exec(
        conn,
        "WITH p AS (SELECT u, lead(u, 1, :first) OVER (ORDER BY n) AS nxt "
        "FROM unnest(CAST(:users AS integer[])) WITH ORDINALITY AS p(u, n)) "
        "INSERT INTO collection_share (uuid, collection_id, shared_by_id, target_type, "
        "target_user_id, permission) "
        "SELECT gen_random_uuid(), (SELECT min(c.id) FROM collection c "
        "WHERE c.user_id = p.u AND c.organization_id IS NULL), p.u, 'user', p.nxt, 'viewer' "
        "FROM p",
        users=personal,
        first=personal[0],
    )
    return {
        "group_a": int(
            conn.execute(
                text("SELECT min(id) FROM user_group WHERE organization_id = :o"), {"o": org_a}
            ).scalar_one()
        )
    }


def _tags(
    conn: Connection, owners: list[tuple[int, int | None, int]], org_a: int, org_b: int
) -> None:
    _exec(
        conn,
        "INSERT INTO tag (uuid, name, user_id, organization_id) "
        "SELECT gen_random_uuid(), 'lib-org-tag-' || k, NULL, o.org "
        "FROM unnest(CAST(:orgs AS integer[])) AS o(org) CROSS JOIN generate_series(1, :n) k "
        "UNION ALL "
        "SELECT gen_random_uuid(), 'lib-tag-' || k, o.uid, NULL "
        "FROM unnest(CAST(:uids AS integer[])) AS o(uid) CROSS JOIN generate_series(1, :p) k",
        orgs=[org_a, org_b],
        n=ORG_TAGS,
        uids=[o[0] for o in owners],
        p=PERSONAL_TAGS,
    )
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}), "
        "t AS (SELECT id, coalesce(organization_id, 0) AS org, coalesce(user_id, 0) AS uid, "
        "row_number() OVER (PARTITION BY organization_id, user_id ORDER BY id) - 1 AS k, "
        "count(*) OVER (PARTITION BY organization_id, user_id) AS cnt "
        "FROM tag WHERE name LIKE 'lib-%') "
        "INSERT INTO file_tag (uuid, media_file_id, tag_id) "
        "SELECT gen_random_uuid(), f.id, t.id FROM f CROSS JOIN generate_series(0, 1) AS j "
        "JOIN t ON t.org = coalesce(f.organization_id, 0) "
        "AND t.uid = CASE WHEN f.organization_id IS NULL THEN f.user_id ELSE 0 END "
        "AND t.k = (f.rn + j * 7) % t.cnt ORDER BY f.id, j",
    )


def _chat(conn: Connection, owners: list[tuple[int, int | None, int]], big: set[int]) -> None:
    _exec(
        conn,
        "INSERT INTO chat_conversation (uuid, user_id, organization_id, title, is_archived, "
        "last_message_at, created_at, updated_at) "
        "SELECT gen_random_uuid(), o.uid, o.org, 'lib chat ' || k, k % 10 = 0, "
        "CAST(:base AS timestamptz) + k * interval '1 hour', "
        "CAST(:base AS timestamptz) + k * interval '1 hour', "
        "CAST(:base AS timestamptz) + k * interval '1 hour' "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:orgs AS integer[]), "
        "CAST(:counts AS integer[])) AS o(uid, org, cnt) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS k ORDER BY k, o.uid",
        uids=[o[0] for o in owners],
        orgs=[o[1] for o in owners],
        counts=[
            CHAT_CONVERSATIONS_BIG if o[0] in big else CHAT_CONVERSATIONS_SMALL for o in owners
        ],
        base=BASE_TIME,
    )
    _exec(
        conn,
        "INSERT INTO chat_message (uuid, conversation_id, role, content, tokens_estimated, "
        "status, created_at) "
        "SELECT gen_random_uuid(), c.id, CASE WHEN m % 2 = 0 THEN 'user' ELSE 'assistant' END, "
        "'message ' || m || ' of a plan-library conversation', false, 'complete', "
        "c.created_at + m * interval '1 minute' "
        "FROM chat_conversation c CROSS JOIN generate_series(0, :last) AS m "
        "WHERE c.title LIKE 'lib chat %' ORDER BY c.id, m",
        last=CHAT_MESSAGES_PER_CONVERSATION - 1,
    )
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}), "
        "m AS (SELECT cm.id AS mid, c.user_id, "
        "row_number() OVER (PARTITION BY c.user_id ORDER BY cm.id) AS n "
        "FROM chat_message cm JOIN chat_conversation c ON c.id = cm.conversation_id "
        "WHERE cm.role = 'assistant') "
        "INSERT INTO chat_message_source (message_id, media_file_id, cited) "
        "SELECT m.mid, CASE WHEN (2 * m.n + j) % 100 = 0 THEN NULL ELSE f.id END, j = 0 "
        "FROM m CROSS JOIN generate_series(0, 1) AS j "
        "JOIN f ON f.user_id = m.user_id AND f.rn = 1 + (2 * m.n + j) % :files "
        "ORDER BY m.mid, j",
        files=SMALL_FILES,
    )


def _tasks(conn: Connection) -> None:
    # "Every second" counts in the owner's upload order: uploads interleave the owners, so
    # all of one owner's file ids share a parity and ``id % 2`` gave half the owners none.
    _exec(
        conn,
        f"WITH f AS ({_RANKED_FILES}) "
        "INSERT INTO task (id, user_id, media_file_id, task_type, status, progress, created_at, "
        "updated_at, completed_at, error_message) "
        "SELECT 'plan-lib-' || k.kind || '-' || m.id, m.user_id, m.id, k.kind, "
        "CASE m.status WHEN 'completed' THEN 'completed' WHEN 'processing' THEN 'in_progress' "
        "ELSE 'failed' END, CASE WHEN m.status = 'processing' THEN 0.5 ELSE 1.0 END, "
        "m.upload_time + k.after, m.upload_time + k.after, m.completed_at, "
        "CASE WHEN m.status = 'error' THEN 'plan-world failure' END "
        "FROM media_file m JOIN f ON f.id = m.id "
        "CROSS JOIN (VALUES ('transcription', interval '1 minute'), "
        "('summarization', interval '4 minutes')) AS k(kind, after) "
        "WHERE k.kind = 'transcription' OR (m.status = 'completed' AND f.rn % 2 = 0) "
        "ORDER BY m.id, k.kind DESC",
    )


def _sessions(conn: Connection, ids: dict[str, int], big: set[int]) -> None:
    plan: list[tuple[int, int, int]] = []
    for name, uid in ids.items():
        if uid in big:
            plan.append((uid, SESSIONS_BIG, ACTIVE_SESSIONS_BIG))
        elif name.startswith("small-"):
            plan.append((uid, SESSIONS_SMALL, ACTIVE_SESSIONS_SMALL))
        else:
            plan.append((uid, 1, 0))
    _exec(
        conn,
        "INSERT INTO refresh_token (user_id, token_hash, jti, expires_at, revoked_at, "
        "created_at, last_activity_at, absolute_expires_at, user_agent, ip_address) "
        "SELECT o.uid, encode(sha256(convert_to('plan-lib-' || o.uid || '-' || n, 'UTF8')), "
        "'hex'), gen_random_uuid()::text, "
        "CASE WHEN n <= o.active OR n % :expired_every <> 0 THEN CAST(:future AS timestamptz) "
        "ELSE t.at + interval '7 days' END, "
        "CASE WHEN n > o.active AND n % :expired_every <> 0 THEN t.at + interval '1 hour' END, "
        "t.at, t.at, CASE WHEN n <= o.active THEN CAST(:future AS timestamptz) "
        "ELSE t.at + interval '30 days' END, 'plan-world', '10.0.0.1' "
        "FROM unnest(CAST(:uids AS integer[]), CAST(:counts AS integer[]), "
        "CAST(:active AS integer[])) AS o(uid, cnt, active) "
        "CROSS JOIN LATERAL generate_series(1, o.cnt) AS n "
        "CROSS JOIN LATERAL (SELECT CAST(:base AS timestamptz) + n * interval '1 hour' AS at) t "
        "ORDER BY n, o.uid",
        uids=[p[0] for p in plan],
        counts=[p[1] for p in plan],
        active=[p[2] for p in plan],
        base=BASE_TIME,
        future=FUTURE_TIME,
        expired_every=EXPIRED_EVERY,
    )
    _exec(
        conn,
        "INSERT INTO user_mfa (uuid, user_id, totp_secret, totp_enabled, backup_codes) "
        "SELECT gen_random_uuid(), u.id, 'PLANWORLDTOTPSECRET', u.id % 2 = 0, "
        "CAST('[]' AS jsonb) FROM \"user\" u WHERE u.email LIKE :p AND u.id % 3 = 0",
        p=f"{_PREFIX}%",
    )


def _one(conn: Connection, sql: str, **params: Any) -> int:
    return int(conn.execute(text(sql), params).scalar_one())


def _library(conn: Connection) -> dict[str, Any]:
    """Build the library world (module docstring) and return its handle."""
    ids = _users(conn)
    org_a, org_b = _organizations(conn)
    _memberships(conn, ids, org_a, org_b)
    owners = _owners(ids, org_a, org_b)
    big = {ids["big-a"], ids["big-b"]}
    _media_files(conn, owners)
    _speakers(conn, owners, big)
    _identities(conn)
    _clusters(conn, owners, big)
    _collections(conn, owners, big)
    extra = _groups_and_shares(conn, ids, org_a, org_b)
    _tags(conn, owners, org_a, org_b)
    _chat(conn, owners, big)
    _tasks(conn)
    _sessions(conn, ids, big)
    big_a = ids["big-a"]
    member_a = ids["small-000"]
    return {
        "org_a": org_a,
        "org_b": org_b,
        "big_a": big_a,
        "big_b": ids["big-b"],
        "small_member_a": member_a,
        "small_member_b": ids["small-001"],
        "small_personal": ids["small-002"],
        "directory_a": ids["dir-00000"],
        "group_a": extra["group_a"],
        # An organization file of big_a sitting in a collection shared with ``small_member_a``.
        "shared_file_a": _one(
            conn,
            "SELECT min(m.media_file_id) FROM collection_member m "
            "JOIN collection_share s ON s.collection_id = m.collection_id "
            "WHERE s.target_user_id = :u AND s.shared_by_id = :o",
            u=member_a,
            o=big_a,
        ),
        "shared_collection_a": _one(
            conn,
            "SELECT min(collection_id) FROM collection_share "
            "WHERE target_user_id = :u AND shared_by_id = :o",
            u=member_a,
            o=big_a,
        ),
        "restricted_collection_a": _one(
            conn,
            "SELECT min(id) FROM collection WHERE organization_id = :org "
            "AND visibility = 'restricted' AND user_id = :o",
            org=org_a,
            o=big_a,
        ),
        # An organization file of big_a that only the organization route opens to a colleague:
        # in an unrestricted collection nobody shared.
        "org_file_a": _one(
            conn,
            "SELECT max(m.id) FROM media_file m "
            "JOIN collection_member cm ON cm.media_file_id = m.id "
            "JOIN collection c ON c.id = cm.collection_id "
            "WHERE m.user_id = :o AND m.organization_id = :org AND c.visibility = 'organization' "
            "AND NOT EXISTS (SELECT 1 FROM collection_share s WHERE s.collection_id = c.id)",
            o=big_a,
            org=org_a,
        ),
        # big_a's first promoted cluster (labelled too: every fiftieth is every tenth).
        "cluster_a": _one(
            conn,
            "SELECT min(id) FROM speaker_cluster WHERE user_id = :o "
            "AND promoted_to_profile_id IS NOT NULL",
            o=big_a,
        ),
        "conversation_a": _one(
            conn, "SELECT min(id) FROM chat_conversation WHERE user_id = :o", o=big_a
        ),
        # A segmented file of big_a that answers cite (its first file).
        "sourced_file_a": _one(
            conn,
            "SELECT min(s.media_file_id) FROM chat_message_source s "
            "JOIN media_file f ON f.id = s.media_file_id WHERE f.user_id = :o",
            o=big_a,
        ),
        "personal_file_big_a": _one(
            conn,
            "SELECT max(id) FROM media_file WHERE user_id = :o AND organization_id IS NULL",
            o=big_a,
        ),
    }


#: The shared library world. ``media_file``, ``speaker`` and ``transcript_segment`` foreign keys
#: are dropped for the load and re-added validated (``seed_cache.run_recipe``).
LIBRARY_SEED = Seed(_library, defer_foreign_keys=("media_file", "speaker", "transcript_segment"))


# --- reading the world's indexes ------------------------------------------------------------

_INDEXES_LED_BY = text(
    "SELECT i.relname FROM pg_index x "
    "JOIN pg_class i ON i.oid = x.indexrelid "
    "JOIN pg_class t ON t.oid = x.indrelid "
    "JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = current_schema() "
    "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = x.indkey[0] "
    "WHERE t.relname = :table AND a.attname = :column AND x.indisvalid "
    "ORDER BY 1"
)


def indexes_led_by(db: Any, table: str, column: str) -> set[str]:
    """The valid indexes of ``table`` whose first key column is ``column`` (fails on none).

    The migrated schema, not the models, decides index names (many were created by name in
    a revision or a post-upgrade module), so a test asks the database which indexes can serve
    a scope column instead of guessing a name the chain may have renamed.
    """
    found = {str(r[0]) for r in db.execute(_INDEXES_LED_BY, {"table": table, "column": column})}
    assert found, f"no index of {table} starts with {column}"
    return found


def index_names_read(plan: dict[str, Any]) -> set[str]:
    """Every index name a plan reads."""
    from app_plan import index_scans

    return {name for name, _table in index_scans(plan)}
