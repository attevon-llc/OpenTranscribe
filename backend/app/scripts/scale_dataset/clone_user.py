"""Stream a whole library: orgs and users first, then one batch per user (plan 7.3).

Order is fixed (users, then each user's tags, collections and files), so :class:`IdCursor` hands
out the same ids in a count pass and in the write pass. ``count_ids`` sizes the id reservation
arithmetically from the bundle's per-file shape; a unit test pins it equal to what ``stream``
actually takes.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from typing import Any

from app.scripts.scale_dataset.bundle import SeedBundle
from app.scripts.scale_dataset.clone_file import FileOut
from app.scripts.scale_dataset.clone_file import Row
from app.scripts.scale_dataset.clone_file import UserScope
from app.scripts.scale_dataset.clone_file import clone_file
from app.scripts.scale_dataset.ids import IdCursor
from app.scripts.scale_dataset.ids import clone_uuid
from app.scripts.scale_dataset.ids import user_email
from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.population import UserPlan
from app.scripts.scale_dataset.population import rng
from app.scripts.scale_dataset.roster import RosterCollector
from app.services.tags.tag_service import normalize_tag_name


@dataclass(frozen=True)
class Context:
    """Everything a build is a function of."""

    dataset: str
    pop: Population
    bundle: SeedBundle
    users: int
    orgs: int
    password_hash: str
    active_bots: int

    def pick(self, n: int, k: int) -> int:
        """Index of the seed file cloned as user ``n``'s ``k``-th file."""
        return rng(self.dataset, "pick", n, k).randrange(len(self.bundle))

    def org_index(self, n: int) -> int | None:
        """0-based organization of user ``n``, or None when the dataset has no organizations."""
        return (n - 1) % self.orgs if self.orgs else None

    def collection_pick(self, n: int, k: int, collections: int) -> int | None:
        """Which of the user's collections file ``k`` joins (half the files join one)."""
        if collections == 0:
            return None
        r = rng(self.dataset, "collpick", n, k)
        return r.randrange(collections) if r.random() < 0.5 else None

    def share_target(self, n: int, i: int) -> int | None:
        """The other user collection ``i`` of user ``n`` is shared with."""
        if self.users < 2:
            return None
        t = rng(self.dataset, "share", n, i).randrange(1, self.users)
        return t + 1 if t >= n else t


@dataclass
class Batch:
    """Rows and search documents of one unit of the stream, ready for the writers."""

    rows: dict[str, list[Row]] = field(default_factory=dict)
    docs: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)

    def add(self, table: str, row: Row) -> None:
        """Append one row."""
        self.rows.setdefault(table, []).append(row)

    def merge(self, out: FileOut) -> None:
        """Absorb one cloned file."""
        for table, rows in out.rows.items():
            self.rows.setdefault(table, []).extend(rows)
        self.docs.extend(out.docs)
        self.files.append(out.record)

    def size(self) -> int:
        """Total rows plus documents."""
        return sum(map(len, self.rows.values())) + len(self.docs)


def count_ids(ctx: Context) -> dict[str, int]:
    """Ids to reserve per table, from plans and the bundle shape alone (no text work)."""
    shape = ctx.bundle.manifest["shape"]
    c = dict.fromkeys(
        (
            "organization",
            "organization_membership",
            "user",
            "tag",
            "collection",
            "media_file",
            "speaker",
            "transcript_segment",
            "file_tag",
            "collection_member",
            "collection_share",
            "comment",
        ),
        0,
    )
    c["organization"] = ctx.orgs
    c["organization_membership"] = ctx.users if ctx.orgs else 0
    c["user"] = ctx.users
    c["tag"] = ctx.orgs * len(
        ctx.pop.vocabulary
    )  # an organization's tags are shared by its members
    for n in range(1, ctx.users + 1):
        up = ctx.pop.plan_user(ctx.dataset, n)
        c["collection"] += up.collections
        c["collection_share"] += sum(
            ctx.share_target(n, i) is not None for i in range(up.shared_collections)
        )
        used: set[int] = set()
        for k in range(1, up.files + 1):
            fp = ctx.pop.plan_file(ctx.dataset, n, k)
            spk, seg, _ = shape[ctx.pick(n, k)]
            c["media_file"] += 1
            c["speaker"] += spk
            c["transcript_segment"] += seg
            c["file_tag"] += len(fp.tags)
            c["comment"] += fp.comments
            c["collection_member"] += ctx.collection_pick(n, k, up.collections) is not None
            used.update(fp.tags)
        if not ctx.orgs:
            c["tag"] += len(used)
    return c


def _head(
    ctx: Context, cursor: IdCursor, user_ids: dict[int, int]
) -> tuple[Batch, list[dict[int, int]]]:
    """Organizations, memberships, every user (so shares can name any user) and org tags.

    An organization's tags are unique per organization (``uq_tag_org_name``) and shared by its
    members, so they are written once here, owned by the organization's first member.
    """
    b = Batch()
    org_ids = []
    for i in range(ctx.orgs):
        oid = cursor.take("organization")
        org_ids.append(oid)
        b.add(
            "organization",
            (
                oid,
                clone_uuid(ctx.dataset, "organization", "-", i),
                f"{ctx.dataset} org {i + 1}",
                f"{ctx.dataset}-org-{i + 1}",
                True,
            ),
        )
    window_start = ctx.pop.anchor - timedelta(days=ctx.pop.window_days + 30)
    created = _naive(window_start)
    for n in range(1, ctx.users + 1):
        uid = cursor.take("user")
        user_ids[n] = uid
        stamp = _naive(window_start)
        b.add(
            "user",
            (
                uid,
                clone_uuid(ctx.dataset, "user", "-", n),
                user_email(ctx.dataset, n),
                ctx.password_hash,
                f"{ctx.dataset} bot {n}",
                True,
                False,
                False,
                "user",
                "local",
                False,
                False,
                True,
                stamp,
                stamp,
            ),
        )
        oi = ctx.org_index(n)
        if oi is not None:
            role = "org:admin" if n <= ctx.orgs else "org:member"
            b.add(
                "organization_membership",
                (cursor.take("organization_membership"), org_ids[oi], uid, role),
            )
    org_tags: list[dict[int, int]] = []
    for i, oid in enumerate(org_ids):
        tags: dict[int, int] = {}
        for idx, name in enumerate(ctx.pop.vocabulary):
            tid = cursor.take("tag")
            tags[idx] = tid
            b.add(
                "tag",
                (
                    tid,
                    clone_uuid(ctx.dataset, "tag", "org", f"{i}.{idx}"),
                    name,
                    normalize_tag_name(name),
                    user_ids[i + 1],
                    oid,
                    "manual",
                    created,
                ),
            )
        org_tags.append(tags)
    return b, org_tags


def _naive(ts: datetime) -> datetime:
    return ts.replace(tzinfo=None)


def stream(
    ctx: Context, cursor: IdCursor, roster: RosterCollector | None = None
) -> Iterator[Batch]:
    """Yield the head batch, then one batch per user, building ids from ``cursor``."""
    user_ids: dict[int, int] = {}
    head, org_tags = _head(ctx, cursor, user_ids)
    org_ids = [r[0] for r in head.rows.get("organization", [])]
    yield head
    for n in range(1, ctx.users + 1):
        yield _user_batch(ctx, cursor, n, user_ids, org_ids, org_tags, roster)


def _audience(ctx: Context, n: int, up: UserPlan, pick: int | None) -> tuple[int, ...]:
    """The users (by number) the collection holding a file is shared with; none for a loose file."""
    if pick is None or pick >= up.shared_collections:
        return ()
    target = ctx.share_target(n, pick)
    return () if target is None else (target,)


def _user_batch(
    ctx: Context,
    cursor: IdCursor,
    n: int,
    user_ids: dict[int, int],
    org_ids: list[int],
    org_tags: list[dict[int, int]],
    roster: RosterCollector | None,
) -> Batch:
    pop, ds = ctx.pop, ctx.dataset
    up: UserPlan = pop.plan_user(ds, n)
    oi = ctx.org_index(n)
    org = org_ids[oi] if oi is not None else None
    created = _naive(pop.anchor - timedelta(days=pop.window_days))
    plans = [pop.plan_file(ds, n, k) for k in range(1, up.files + 1)]
    b = Batch()

    tag_ids: dict[int, int] = {}
    if oi is not None:
        tag_ids = org_tags[oi]
    else:
        for idx in sorted({t for p in plans for t in p.tags}):
            tid = cursor.take("tag")
            tag_ids[idx] = tid
            name = pop.vocabulary[idx]
            b.add(
                "tag",
                (
                    tid,
                    clone_uuid(ds, "tag", "-", f"{n}.{idx}"),
                    name,
                    normalize_tag_name(name),
                    user_ids[n],
                    None,
                    "manual",
                    created,
                ),
            )

    coll_ids: list[int] = []
    shares: dict[int, list[int]] = {}
    for i in range(up.collections):
        cid = cursor.take("collection")
        coll_ids.append(cid)
        # Unique across an organization's members (uq_collection_org_name), so the owner is in it.
        cname = f"{pop.vocabulary[(n + i) % len(pop.vocabulary)].title()} collection {n}-{i + 1}"
        b.add(
            "collection",
            (
                cid,
                clone_uuid(ds, "collection", "-", f"{n}.{i}"),
                cname,
                user_ids[n],
                org,
                created,
                created,
            ),
        )
        target = ctx.share_target(n, i) if i < up.shared_collections else None
        if target is not None:
            shares[cid] = [user_ids[target]]
            b.add(
                "collection_share",
                (
                    cursor.take("collection_share"),
                    clone_uuid(ds, "collection_share", "-", f"{n}.{i}"),
                    cid,
                    user_ids[n],
                    "user",
                    user_ids[target],
                    "viewer",
                    created,
                ),
            )
            if roster is not None:
                roster.note_share(target, str(clone_uuid(ds, "collection", "-", f"{n}.{i}")))

    scope = UserScope(n, user_ids[n], org, tag_ids, coll_ids, shares)
    names = dict(enumerate(pop.vocabulary))
    for k, fp in enumerate(plans, start=1):
        out = clone_file(
            pop,
            ds,
            ctx.bundle.get(ctx.pick(n, k)),
            scope,
            k,
            fp,
            cursor,
            tag_names=names,
            collection_pick=ctx.collection_pick(n, k, up.collections),
        )
        b.merge(out)
        if roster is not None:
            roster.note_file(
                n,
                out.record["file_uuid"],
                out.record["canary"],
                _audience(ctx, n, up, ctx.collection_pick(n, k, up.collections)),
            )
    return b
