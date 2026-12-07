"""Functional tests for the search **ops** routes (``endpoints/search.py``).

Four routes that ``scripts/audit-route-coverage.py`` listed as referenced by no
test at all: ``POST /reindex``, ``POST /reindex/stop``, ``GET /reindex/status``
and ``GET /index-health``. They are the admin Search panel's back end, and the
buttons an operator presses when search looks broken. (``GET``/``POST /models``
were deleted on purpose in 3e1740cf1: a model change is a tenant move now, see
``search_spaces.py``.)

**Nothing here starts a real reindex.** The side-effecting seam,
``reindex_transcripts_task`` (a full re-embed of every transcript), is replaced
with a small recording stand-in, so what is asserted is the *dispatch contract*:
which user the work is attributed to and which files it names. A real run
against the dev stack would re-embed the live corpus.

OpenSearch is substituted too, in the two ``index-health`` tests that need a
determinate answer: the handler's job is to report per-index status keyed by the
**alias** the rest of the app uses, and asserting that requires knowing what the
cluster said. The unsubstituted contract test alongside them runs against
whatever cluster is configured, including none.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import status

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v4

REINDEX = "/api/search/reindex"
REINDEX_STOP = "/api/search/reindex/stop"
REINDEX_STATUS = "/api/search/reindex/status"
INDEX_HEALTH = "/api/search/index-health"

#: The four indices ``get_index_health`` probes, in the order it lists them.
EXPECTED_INDICES = (
    get_speaker_index(),
    settings.OPENSEARCH_TRANSCRIPT_INDEX,
    get_speaker_index_v4(),
    settings.OPENSEARCH_CHUNKS_INDEX,
)


class _RecordingTask:
    """Stand-in for a Celery task that records dispatches instead of queueing them.

    A real object rather than a ``Mock`` on purpose: the assertions below are
    ordinary equality checks against ``dispatches``, so they read as behaviour and
    the ``mock-only`` detector has nothing to flag.
    """

    def __init__(self) -> None:
        self.task_id = "stand-in-reindex-id"
        self.dispatches: list[dict] = []

    def delay(self, **kwargs) -> SimpleNamespace:
        self.dispatches.append(kwargs)
        return SimpleNamespace(id=self.task_id)


class _StandInRedis:
    """The four operations the reindex lock/cancel/fan-out keys use, backed by a dict."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def setex(self, key: str, _ttl: int, value: str) -> None:
        self.store[key] = value

    def delete(self, *keys: str) -> int:
        return sum(1 for key in keys if self.store.pop(key, None) is not None)

    def zrem(self, *_args: object) -> int:
        return 0


class _StandInCat:
    def __init__(self, aliases: dict[str, str], docs: dict[str, int]) -> None:
        self._aliases = aliases
        self._docs = docs

    def aliases(self, **_kwargs) -> list[dict[str, str]]:
        return [{"alias": a, "index": i} for a, i in self._aliases.items()]

    def indices(self, *, index: str, **_kwargs) -> list[dict[str, str]]:
        wanted = set(index.split(","))
        return [{"index": n, "docs.count": str(c)} for n, c in self._docs.items() if n in wanted]


@pytest.fixture
def reindex_task(standin_redis):
    """Replace the reindex task at its import site with a recorder.

    Takes ``standin_redis`` because a dispatch now also **writes** — it records
    the fan-out's ``{owner: task id}`` mapping so ``POST /reindex/stop`` can
    cancel the whole run (#691). Without the stand-in that write would land in
    whatever Redis the test environment is pointed at, i.e. the dev stack's.
    """
    del standin_redis  # requested for its patching, read through the endpoint
    recorder = _RecordingTask()
    with patch("app.tasks.reindex_task.reindex_transcripts_task", recorder):
        yield recorder


def _coordinator_id(user_id: int) -> str:
    """The task id ``_PerOwnerRecordingTask`` hands that owner's coordinator."""
    return f"coordinator-for-{user_id}"


class _PerOwnerRecordingTask:
    """A recorder that gives each owner a DISTINCT coordinator task id.

    ``_RecordingTask`` returns one id for every dispatch, which cannot show that a
    cancel flag names *that owner's* run rather than any run at all — and naming
    the run is the whole mechanism that lets a queued coordinator honour a stop
    instead of clearing it on entry (#691).
    """

    def __init__(self) -> None:
        self.dispatches: list[dict] = []

    def delay(self, **kwargs) -> SimpleNamespace:
        self.dispatches.append(kwargs)
        return SimpleNamespace(id=_coordinator_id(kwargs["user_id"]))


@pytest.fixture
def fanout_reindex_task(standin_redis):
    """``reindex_task``, but with per-owner task ids. See ``_PerOwnerRecordingTask``."""
    del standin_redis  # requested for its patching, read through the endpoint
    recorder = _PerOwnerRecordingTask()
    with patch("app.tasks.reindex_task.reindex_transcripts_task", recorder):
        yield recorder


def _indexable_media_file(db_session, owner_id: int, label: str):
    """One COMPLETED file with a transcript segment — i.e. one the sweep can index.

    The segment is not decoration: the pending-only survey filters on
    ``EXISTS (transcript_segment)``, because a completed file with nothing to
    chunk would otherwise report as forever pending.
    """
    import uuid as _uuid

    from app.models.media import FileStatus
    from app.models.media import MediaFile
    from app.models.media import TranscriptSegment

    suffix = str(_uuid.uuid4())[:8]
    media = MediaFile(
        uuid=str(_uuid.uuid4()),
        user_id=owner_id,
        filename=f"{label}_{suffix}.wav",
        storage_path=f"{label}/{suffix}.wav",
        file_size=1024,
        content_type="audio/wav",
        status=FileStatus.COMPLETED,
    )
    db_session.add(media)
    db_session.flush()

    db_session.add(
        TranscriptSegment(
            media_file_id=media.id,
            start_time=0.0,
            end_time=1.5,
            text=f"segment for {label}",
        )
    )
    db_session.flush()
    return media


@pytest.fixture
def two_owner_corpus(db_session, admin_user):
    """Two accounts, each owning an indexable COMPLETED file.

    The second account is the user a caller-scoped reindex skips — the whole of
    issues #437 and #627. Both files carry a transcript segment so they are
    visible to the pending-only survey as well as to the whole-corpus fan-out.

    ``dispatch_reindex_for_every_owner`` and ``reindex_scope`` open their **own**
    ``session_scope``, which under the savepoint harness cannot see uncommitted
    fixture rows, so the scope is pointed at ``db_session``. That is what makes
    the rows observable at all; it stands in for no behaviour under test.
    """
    import uuid as _uuid

    from app.core.security import get_password_hash
    from app.models.user import User

    suffix = str(_uuid.uuid4())[:8]
    owner = User(
        email=f"otherowner_{suffix}@example.com",
        full_name="Other Owner",
        hashed_password=get_password_hash("otherpass"),
        is_active=True,
        role="user",
    )
    db_session.add(owner)
    db_session.flush()

    other_media = _indexable_media_file(db_session, owner.id, "other")
    admin_media = _indexable_media_file(db_session, admin_user.id, "admin")

    @contextmanager
    def _savepoint_scope():
        yield db_session

    with patch("app.db.session_utils.session_scope", _savepoint_scope):
        yield SimpleNamespace(
            owner_id=owner.id,
            file_uuid=other_media.uuid,
            admin_file_uuid=admin_media.uuid,
        )


def _completed_file_uuids(db_session) -> set[str]:
    """Every COMPLETED file UUID the survey could possibly consider.

    A superset of the indexable set (it does not require a segment), which is
    exactly what a test wanting "the whole corpus already has chunks" needs.
    """
    from app.models.media import FileStatus
    from app.models.media import MediaFile

    return {
        str(row[0])
        for row in db_session.query(MediaFile.uuid)
        .filter(MediaFile.status == FileStatus.COMPLETED)
        .all()
    }


class _StandInIndexedFiles:
    """OpenSearch stand-in reporting a fixed set of files as already chunked.

    The pending-only survey asks the cluster which files hold chunk-plane
    documents. Against the real cluster that answer depends on whatever the dev
    stack happens to hold, so the two tests that need a determinate pending set
    state it instead.
    """

    def __init__(self, indexed: set[str]) -> None:
        self.indexed = indexed
        self.bodies: list[dict] = []
        self.indices = SimpleNamespace(exists=lambda **_kwargs: True)

    def search(self, *, index: str, body: dict) -> dict:
        self.bodies.append(body)
        return {
            "aggregations": {
                "indexed_files": {"buckets": [{"key": u} for u in sorted(self.indexed)]}
            }
        }


@pytest.fixture
def standin_redis():
    """Point every reindex lock/cancel/fan-out reader at one in-memory store.

    One patch target now covers all of them: ``_running_reindex_run_id`` and
    ``services/search/reindex_cancel`` both import ``get_redis`` **inside** their
    function bodies precisely so a single ``app.core.redis`` patch reaches them.
    (``search.py`` no longer binds the name at module scope; it used to, and the
    fixture needed two targets.)
    """
    fake = _StandInRedis()
    with patch("app.core.redis.get_request_redis", return_value=fake):
        yield fake


# POST /reindex — dispatch contract and the pending-only guard
# ---------------------------------------------------------------------------
def test_reindex_all_fans_out_to_every_owner_not_only_the_caller(
    client, admin_token_headers, admin_user, reindex_task, two_owner_corpus
):
    """The #627 fix: "Reindex all" must reach every account, not the admin's own.

    ``reindex_transcripts_task`` filters ``MediaFile.user_id == user_id``, so the
    single ``delay(user_id=current_user.id)`` this endpoint used to issue repaired
    the calling admin's files and left every other user's exactly as they were —
    no error, no warning, and a success toast. That is not a race: it is what the
    documented "Reindex all" button did on every multi-user deployment.
    """
    response = client.post(REINDEX, headers=admin_token_headers, json=None)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["status"] == "started"

    dispatched_for = {d["user_id"] for d in reindex_task.dispatches}
    assert two_owner_corpus.owner_id in dispatched_for
    assert admin_user.id in dispatched_for
    # A whole-corpus run names no files: each owner's coordinator takes their all.
    assert all(d["file_uuids"] is None for d in reindex_task.dispatches)
    assert body["reindex_users"] == len(dispatched_for)
    # The panel's progress stream and POST /reindex/stop are keyed to the caller.
    assert body["task_id"] == reindex_task.task_id
    assert str(admin_user.id) in body["reindex_task_ids"]


def test_pending_only_reindex_surveys_every_owner_not_only_the_caller(
    client, admin_token_headers, db_session, reindex_task, two_owner_corpus
):
    """The pending sweep was caller-scoped in both halves, and both are fixed.

    The Postgres query filtered ``user_id == current_user.id`` and the OpenSearch
    aggregation carried a ``{"term": {"user_id": ...}}`` beside the chunk-plane
    clause, so an admin repairing "files without chunks" could not even see
    another account's unindexed files. Here the whole corpus is declared indexed
    EXCEPT one file owned by somebody else: the only correct dispatch names that
    owner and that file.
    """
    already_indexed = _completed_file_uuids(db_session) - {two_owner_corpus.file_uuid}
    opensearch = _StandInIndexedFiles(already_indexed)

    with patch("app.services.opensearch_service.opensearch_client", opensearch):
        response = client.post(
            REINDEX, headers=admin_token_headers, params={"pending_only": True}, json=None
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "started"
    assert reindex_task.dispatches == [
        {"user_id": two_owner_corpus.owner_id, "file_uuids": [two_owner_corpus.file_uuid]}
    ]


def test_pending_only_reindex_dispatches_nothing_when_the_corpus_is_fully_indexed(
    client, admin_token_headers, db_session, reindex_task, two_owner_corpus
):
    """The guard: nothing pending anywhere means ``no_pending`` and no task at all.

    Dropping it would queue an empty full reindex on every panel visit — and now
    one per owner rather than one for the caller. The message is asserted exactly
    because the sibling ``no_pending`` answer ("No completed files found to
    index.") means something different, and a corpus-wide sweep that reported the
    empty-deployment message would be hiding a survey that saw nothing.
    """
    opensearch = _StandInIndexedFiles(_completed_file_uuids(db_session))

    with patch("app.services.opensearch_service.opensearch_client", opensearch):
        response = client.post(
            REINDEX, headers=admin_token_headers, params={"pending_only": True}, json=None
        )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["status"] == "no_pending"
    assert body["message"] == "All files are already indexed."
    assert body["task_id"] is None
    assert reindex_task.dispatches == []

    # ...and the survey that produced that answer asked about the whole index.
    # It used to AND in `{"term": {"user_id": <caller>}}` beside the chunk-plane
    # clause, so "all files are already indexed" only ever meant the caller's.
    [agg_body] = opensearch.bodies
    caller_scoped = [
        f for f in agg_body["query"]["bool"]["filter"] if "user_id" in f.get("term", {})
    ]
    assert caller_scoped == [], "the pending survey is still scoped to one account"


def test_a_named_file_is_reindexed_by_the_account_that_owns_it(
    client, admin_token_headers, admin_user, reindex_task, two_owner_corpus
):
    """Naming another user's file used to queue a coordinator that skipped it.

    ``file_uuids`` went straight to ``delay(user_id=current_user.id, ...)``, and
    the coordinator's owner filter then matched none of them — a run that reported
    started, did nothing, and said so nowhere. Each named file now goes to its own
    owner's coordinator.
    """
    response = client.post(
        REINDEX,
        headers=admin_token_headers,
        json=[two_owner_corpus.file_uuid, two_owner_corpus.admin_file_uuid],
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "started"
    assert sorted(reindex_task.dispatches, key=lambda d: d["user_id"]) == sorted(
        [
            {"user_id": admin_user.id, "file_uuids": [two_owner_corpus.admin_file_uuid]},
            {"user_id": two_owner_corpus.owner_id, "file_uuids": [two_owner_corpus.file_uuid]},
        ],
        key=lambda d: d["user_id"],
    )


def test_reindex_of_an_unresolvable_file_uuid_queues_nothing(
    client, admin_token_headers, reindex_task, two_owner_corpus
):
    """A UUID that names no completed file cannot be re-indexed, so say so.

    It previously dispatched a coordinator for the caller that found zero files
    and reported ``started``. Answering ``no_pending`` is what distinguishes a
    typo from a queued repair.
    """
    response = client.post(
        REINDEX, headers=admin_token_headers, json=["11111111-1111-4111-8111-111111111111"]
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["status"] == "no_pending"
    assert body["task_id"] is None
    assert reindex_task.dispatches == []


def test_reindex_is_refused_for_a_plain_user(
    client, user_token_headers, reindex_task, two_owner_corpus
):
    """The admin gate is what makes a corpus-wide reindex legitimate (#627).

    Fanning out across every owner without it would let any account queue a
    re-embed of the entire deployment's transcripts — a scoping bug traded for a
    privilege one. The corpus fixture is present so a dropped gate shows up as
    dispatches for *other* owners, not merely a wrong status code.
    """
    response = client.post(REINDEX, headers=user_token_headers, json=None)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert reindex_task.dispatches == []


def test_reindex_requires_authentication(client, reindex_task):
    assert client.post(REINDEX, json=None).status_code == status.HTTP_401_UNAUTHORIZED
    assert reindex_task.dispatches == []


# ---------------------------------------------------------------------------
# POST /reindex/stop — the flag, and the "nothing running" answer
# ---------------------------------------------------------------------------
def test_stop_reports_not_running_when_no_lock_is_held(
    client, admin_token_headers, admin_user, standin_redis
):
    """No lock, no cancel flag — a stop request must not create one out of thin air.

    A stray ``reindex_cancel`` key would abort the *next* legitimate reindex after
    its first file.
    """
    response = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "not_running"
    assert f"reindex_cancel:{admin_user.id}" not in standin_redis.store


def test_stop_sets_the_cancel_flag_for_the_calling_admin(
    client, admin_token_headers, admin_user, standin_redis
):
    """With the lock held the flag is written, keyed by the caller's own id."""
    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "1"

    response = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "stop_requested"
    assert standin_redis.store[f"reindex_cancel:{admin_user.id}"] == "1"


def test_stop_is_refused_for_a_plain_user(client, user_token_headers, standin_redis):
    response = client.post(REINDEX_STOP, headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert standin_redis.store == {}


# ---------------------------------------------------------------------------
# POST /reindex/stop — cancelling the FAN-OUT, not just the caller's share (#691)
# ---------------------------------------------------------------------------
def test_stopping_a_two_owner_fanout_cancels_both_owners(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """The defect, end to end: start corpus-wide, then stop, and mean it.

    ``POST /reindex`` dispatches one coordinator per owner (#627); ``stop`` wrote
    a single ``reindex_cancel:{caller}`` flag and each coordinator reads the flag
    for the *file's* owner, so the other owners re-embedded their whole accounts
    with no way to intervene short of restarting workers. Both routes are
    admin-gated, so this was never an authorization gap — start and stop simply
    disagreed about scope.
    """
    started = client.post(REINDEX, headers=admin_token_headers, json=None)
    assert started.status_code == status.HTTP_200_OK
    dispatched_for = {d["user_id"] for d in fanout_reindex_task.dispatches}
    other_id = two_owner_corpus.owner_id
    assert {admin_user.id, other_id} <= dispatched_for

    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "held"
    standin_redis.store[f"reindex_lock:{other_id}"] = "held"

    stopped = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert stopped.status_code == status.HTTP_200_OK
    body = stopped.json()
    assert body["status"] == "stop_requested"
    # Every owner the fan-out dispatched, not merely the two the fixture created:
    # the corpus is whatever the database holds, and all of it was queued.
    assert body["stopped_users"] == len(dispatched_for)
    assert standin_redis.store[f"reindex_cancel:{admin_user.id}"] == _coordinator_id(admin_user.id)
    assert standin_redis.store[f"reindex_cancel:{other_id}"] == _coordinator_id(other_id)


def test_a_queued_owners_coordinator_is_flagged_though_it_holds_no_lock(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """The realistic shape: one worker, so only the caller's coordinator is running.

    The fan-out dispatches the caller first, so owners B..N sit in the broker
    queue holding no ``reindex_lock``. Flagging only the owners *currently*
    executing would leave exactly those coordinators to start later and re-embed
    the corpus — the original defect, one step further along.
    """
    client.post(REINDEX, headers=admin_token_headers, json=None)
    dispatched_for = {d["user_id"] for d in fanout_reindex_task.dispatches}
    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "held"

    stopped = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert stopped.json()["stopped_users"] == len(dispatched_for)
    other_id = two_owner_corpus.owner_id
    assert other_id in dispatched_for
    assert f"reindex_lock:{other_id}" not in standin_redis.store
    assert standin_redis.store[f"reindex_cancel:{other_id}"] == _coordinator_id(other_id)


def test_stopping_a_single_owner_run_still_cancels_that_owner(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """The control. Without it, a fix that flags every account in the deployment —
    or one that flags nothing at all and passes on an empty two-owner store —
    would be indistinguishable from a working one.

    Naming only the admin's own file resolves to a one-owner scope, so exactly one
    coordinator is dispatched and exactly one flag must be written.
    """
    started = client.post(
        REINDEX, headers=admin_token_headers, json=[two_owner_corpus.admin_file_uuid]
    )
    assert started.json()["reindex_users"] == 1

    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "held"
    stopped = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert stopped.json()["stopped_users"] == 1
    assert standin_redis.store[f"reindex_cancel:{admin_user.id}"] == _coordinator_id(admin_user.id)
    assert f"reindex_cancel:{two_owner_corpus.owner_id}" not in standin_redis.store


def test_a_stop_leaves_another_admins_concurrent_fanout_untouched(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """The record is per triggering admin, so two runs cancel independently.

    A deployment-wide cancel flag would be simpler and would take this second run
    down with the first — an admin repairing search would silently abort a
    colleague's re-embed.
    """
    other_admin_id = 90001
    other_admin_owner_id = 90002
    standin_redis.store[f"reindex_fanout:{other_admin_id}"] = (
        f'{{"{other_admin_owner_id}": "coordinator-for-{other_admin_owner_id}"}}'
    )

    client.post(REINDEX, headers=admin_token_headers, json=None)
    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "held"
    client.post(REINDEX_STOP, headers=admin_token_headers)

    # The caller's own run IS cancelled — otherwise "left the other one alone"
    # would be satisfied by a stop that cancelled nothing at all.
    other_id = two_owner_corpus.owner_id
    assert standin_redis.store[f"reindex_cancel:{other_id}"] == _coordinator_id(other_id)
    assert f"reindex_cancel:{other_admin_owner_id}" not in standin_redis.store
    assert f"reindex_fanout:{other_admin_id}" in standin_redis.store


def test_a_stop_is_still_possible_once_the_callers_own_coordinator_has_finished(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """An admin who owns few files finishes first while the fan-out runs on.

    ``not_running`` was derived from the caller's lock alone, so the button went
    dead precisely when the rest of the corpus still needed stopping.
    """
    client.post(REINDEX, headers=admin_token_headers, json=None)
    other_id = two_owner_corpus.owner_id
    standin_redis.store[f"reindex_lock:{other_id}"] = "held"

    stopped = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert stopped.json()["status"] == "stop_requested"
    assert standin_redis.store[f"reindex_cancel:{other_id}"] == _coordinator_id(other_id)


def test_a_finished_fanout_reports_not_running_and_writes_no_flags(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """Every coordinator has released its lock: there is nothing left to stop.

    A stray ``reindex_cancel`` key written here would be read by whichever run
    started next — which is the staleness the run-naming exists to survive, but
    inventing one is still wrong.
    """
    client.post(REINDEX, headers=admin_token_headers, json=None)

    stopped = client.post(REINDEX_STOP, headers=admin_token_headers)

    assert stopped.json()["status"] == "not_running"
    assert f"reindex_cancel:{admin_user.id}" not in standin_redis.store
    assert f"reindex_cancel:{two_owner_corpus.owner_id}" not in standin_redis.store


def test_the_fanout_record_is_consumed_by_the_stop_that_cancels_it(
    client, admin_token_headers, admin_user, fanout_reindex_task, two_owner_corpus, standin_redis
):
    """A record that outlives its cancellation re-flags owners on the next stop.

    The dispatch writing it at all is half of the fix — ``stop`` had nothing to
    enumerate before, which is why #627 documented the gap rather than closing it.
    """
    client.post(REINDEX, headers=admin_token_headers, json=None)
    assert f"reindex_fanout:{admin_user.id}" in standin_redis.store

    standin_redis.store[f"reindex_lock:{admin_user.id}"] = "held"
    client.post(REINDEX_STOP, headers=admin_token_headers)

    assert f"reindex_fanout:{admin_user.id}" not in standin_redis.store


def test_stop_requires_authentication(client, standin_redis):
    assert client.post(REINDEX_STOP).status_code == status.HTTP_401_UNAUTHORIZED
    assert standin_redis.store == {}


# ---------------------------------------------------------------------------
# GET /reindex/status — a user-level read, distinct from the admin verbs
# ---------------------------------------------------------------------------
def test_reindex_status_reports_an_idle_empty_account(client, user_token_headers, standin_redis):
    """A user with no indexable files: zero counts, not in progress, model named.

    Note the privilege asymmetry this pins — *reading* status is
    ``get_current_active_user`` while stopping and starting are admin-only, so a
    plain user seeing 200 here is correct and must not be "tightened".
    """
    response = client.get(REINDEX_STATUS, headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total_files"] == 0
    assert body["pending_files"] == 0
    assert body["in_progress"] is False
    assert body["stop_requested"] is False
    assert body["current_model"] in OPENSEARCH_EMBEDDING_MODELS
    assert isinstance(body["current_dimension"], int)


def test_reindex_status_reports_the_chunking_in_force_and_what_the_index_was_built_with(
    client, user_token_headers, standin_redis
):
    """#1384: the settings page shows the chunk values, where each came from, and any gap.

    No rebuild has run in the test database, so nothing is recorded about the live index and
    no difference is claimed (a missing record is not a mismatch).
    """
    body = client.get(REINDEX_STATUS, headers=user_token_headers).json()

    chunking = body["chunking"]
    assert chunking["current"]["target_words"]["value"] == settings.SEARCH_CHUNK_TARGET_WORDS
    assert chunking["current"]["overlap_words"]["value"] == settings.SEARCH_CHUNK_OVERLAP_WORDS
    assert chunking["current"]["target_words"]["source"] in {"default", "environment"}
    assert chunking["built_with"] is None
    assert chunking["differs"] == []


def test_reindex_status_reflects_a_held_lock_and_a_pending_stop(
    client, user_token_headers, normal_user, standin_redis
):
    """``in_progress`` and ``stop_requested`` are derived from the flags, not constants.

    Hardcoding either one makes the panel offer "Start" during a live reindex, or
    show a stop request that was never made.
    """
    standin_redis.store[f"reindex_lock:{normal_user.id}"] = "1"
    standin_redis.store[f"reindex_cancel:{normal_user.id}"] = "1"

    response = client.get(REINDEX_STATUS, headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["in_progress"] is True
    assert body["stop_requested"] is True


def test_reindex_status_requires_authentication(client):
    assert client.get(REINDEX_STATUS).status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# GET /index-health
# ---------------------------------------------------------------------------
def test_index_health_answers_for_every_probed_index(client, user_token_headers):
    """The contract, against whatever cluster is configured (including none).

    Every probed index must appear with the same three keys and an integer count —
    the panel indexes into all four unconditionally, so a missing key is a render
    error rather than a red badge.
    """
    response = client.get(INDEX_HEALTH, headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert set(body) == set(EXPECTED_INDICES)
    for entry in body.values():
        assert set(entry) == {"status", "doc_count", "error"}
        assert isinstance(entry["doc_count"], int)


def test_index_health_is_red_everywhere_without_a_client(client, user_token_headers):
    """No OpenSearch client is reported as red with a reason, never as green.

    Failing open here is the dangerous direction: the operator would see four green
    badges on a deployment whose search is entirely down.
    """
    with patch("app.services.opensearch_service.opensearch_client", None):
        response = client.get(INDEX_HEALTH, headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert [e["status"] for e in body.values()] == ["red"] * len(EXPECTED_INDICES)
    assert [e["error"] for e in body.values()] == ["OpenSearch client not initialized"] * len(
        EXPECTED_INDICES
    )


def test_index_health_keys_an_aliased_index_by_its_alias(client, admin_token_headers):
    """Doc counts arrive keyed by the concrete index but must be reported per alias.

    Admin headers: instance-wide counts are only reported to admins (other users get
    their own document counts — ``test_owner_listing_tenancy.py``).

    The speaker indices are aliases; keying the response by the concrete name would
    leave the panel looking up a key that is not there and reporting "missing" for a
    perfectly healthy index. Substituting the cluster is the only way to know what it
    said — hence the stand-in.
    """
    alias = EXPECTED_INDICES[0]
    concrete = f"{alias}-000001"
    standin = SimpleNamespace(
        cat=_StandInCat(
            aliases={alias: concrete},
            docs={concrete: 7, **{name: 0 for name in EXPECTED_INDICES[1:]}},
        )
    )

    with patch("app.services.opensearch_service.opensearch_client", standin):
        response = client.get(INDEX_HEALTH, headers=admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body[alias] == {"status": "green", "doc_count": 7, "error": None}
    assert body[EXPECTED_INDICES[1]]["status"] == "green"


def test_index_health_requires_authentication(client):
    assert client.get(INDEX_HEALTH).status_code == status.HTTP_401_UNAUTHORIZED
