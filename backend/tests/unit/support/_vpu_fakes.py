# mypy: disable-error-code="arg-type"
"""Stand-ins for the voiceprint upgrade tests: a fake OpenSearch, a fake engine, real Postgres.

Every phase module opens its sessions through ``services/voiceprint_upgrade/_db``; the tests swap
that for :class:`ScopeTracker` over the savepointed ``db_session``, so each slow-call stub can
report the open-scope depth (the session-lifetime rule) while the rows stay real.

``World`` seeds files, speakers, segments and profiles with plain SQL and keeps the uuids the
fakes need. The fake OpenSearch holds documents per CONCRETE index name: ``speakers_v4`` is the
legacy source, ``speakers_v5`` the target.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from sqlalchemy import text

from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.engine_client import embed as embed_mod
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineError
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import embed_file
from app.services.voiceprint_upgrade import embed_phase
from app.services.voiceprint_upgrade import fingerprint
from app.services.voiceprint_upgrade import notify
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.vocab import LegacyKind
from tests.unit.support._session_lifetime_trackers import ScopeTracker

REV = SPEAKER_EMBEDDING_MODEL.model_revision or "unpinned"
SOURCE = get_speaker_index_v4()
V5 = get_speaker_index_v5()


def unit_vector(seed: str, dim: int = 256) -> list[float]:
    """A deterministic unit vector per seed."""
    digest = hashlib.sha256(seed.encode()).digest()
    raw = [((digest[i % len(digest)] + i) % 17) - 8.0 for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


class FakeIndices:
    """``indices.exists`` / ``indices.delete`` over the fake's index names."""

    def __init__(self, owner: FakeOpenSearch):
        self.owner = owner
        #: Index names whose delete silently does nothing (a failed delete).
        self.undeletable: set[str] = set()

    def exists(self, index: str) -> bool:
        return index in self.owner.docs

    def delete(self, index: str) -> dict:
        self.owner.tracker.observe("opensearch.indices.delete")
        if index not in self.undeletable:
            self.owner.docs.pop(index, None)
        return {"acknowledged": True}


class FakeOpenSearch:
    """Documents per concrete index; ``mget``, ``search`` (composite), ``bulk`` delete."""

    def __init__(self, tracker: ScopeTracker):
        self.docs: dict[str, dict[str, dict[str, Any]]] = {SOURCE: {}, V5: {}}
        self.tracker = tracker
        #: Called after every ``bulk`` that indexes: the P3 race hook.
        self.after_write: list[Any] = []
        self.indices = FakeIndices(self)

    def mget(self, index: str, body: dict, _source: bool = True) -> dict:
        self.tracker.observe("opensearch.mget")
        held = self.docs.get(index, {})
        return {"docs": [{"_id": i, "found": i in held} for i in body["ids"]]}

    def search(self, index: str, body: dict) -> dict:
        self.tracker.observe("opensearch.search")
        composite = body["aggs"]["speakers"]["composite"]
        after = (composite.get("after") or {}).get("speaker_id", -1)
        ids = sorted(
            {
                int(d["speaker_id"])
                for d in self.docs.get(index, {}).values()
                if "document_type" not in d
            }
        )
        page = [i for i in ids if i > after][: composite["size"]]
        buckets = [{"key": {"speaker_id": i}, "doc_count": 1} for i in page]
        agg: dict[str, Any] = {"buckets": buckets}
        if page:
            agg["after_key"] = {"speaker_id": page[-1]}
        return {"aggregations": {"speakers": agg}}

    def bulk(self, body: list, refresh: bool = False) -> dict:
        self.tracker.observe("opensearch.bulk")
        for action in body:
            if "delete" in action:
                self.docs.get(action["delete"]["_index"], {}).pop(action["delete"]["_id"], None)
        return {"errors": False, "items": []}

    def write(self, docs: list[dict], *, model_revision: str | None = None) -> dict:
        """Stand-in for ``bulk_add_speaker_embeddings_v4`` (it writes to v5 by uuid)."""
        self.tracker.observe("opensearch.bulk_write")
        items = []
        for doc in docs:
            self.docs[V5][doc["speaker_uuid"]] = dict(doc)
            items.append({"index": {"_id": doc["speaker_uuid"], "status": 201}})
        for hook in self.after_write:
            hook()
        return {"errors": False, "items": items}


@dataclass
class FakeEngine:
    """Answers ``Embed`` with a unit vector per item; quality per speaker uuid if set."""

    tracker: ScopeTracker
    #: Per speaker uuid; ``None`` sends no quality figure (one window). Default 0.9.
    quality: dict[str, float | None] = field(default_factory=dict)
    model_revision: str = REV
    error: EngineError | None = None
    calls: list[pb.EmbedRequest] = field(default_factory=list)

    def embed(self, request: pb.EmbedRequest, *, timeout_s: float) -> pb.EmbedResponse:
        """Stand-in for ``EngineClient.embed`` (``embed_mod.get_client`` returns this)."""
        self.tracker.observe("engine.embed")
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        vectors = []
        for item in request.items:
            vec = pb.EmbedVector(
                item_id=item.item_id,
                vector=unit_vector(item.item_id),
                windows_used=len(item.windows),
            )
            quality = self.quality.get(item.item_id, 0.9)
            if quality is not None:
                vec.quality = quality
            vectors.append(vec)
        return pb.EmbedResponse(
            vectors=vectors,
            provenance=pb.Provenance(
                diarization_provider="ot-engine/speakrs",
                diarization_model=self.model_revision,
                engine_version="0.8.0",
                embedding_math="fp32",
            ),
        )


@dataclass
class World:
    """Seeded rows and the fakes around them."""

    db: Any
    user_id: int
    tracker: ScopeTracker
    os: FakeOpenSearch
    engine: FakeEngine
    media_present: set[str] = field(default_factory=set)
    notified: list[tuple[str, dict]] = field(default_factory=list)

    def file(self, consent: str = "unspecified", with_media: bool = True) -> int:
        row = self.db.execute(
            text(
                "INSERT INTO media_file (user_id, filename, storage_path, file_size, "
                "content_type, status, voiceprint_consent) VALUES (:u, 'f.wav', "
                "'vpu/' || gen_random_uuid(), 1, 'audio/wav', 'completed', :c) "
                "RETURNING id, storage_path"
            ),
            {"u": self.user_id, "c": consent},
        ).one()
        if with_media:
            self.media_present.add(str(row[1]))
        return int(row[0])

    def profile(self, name: str = "Pat") -> int:
        return int(
            self.db.execute(
                text(
                    "INSERT INTO speaker_profile (uuid, user_id, name) "
                    "VALUES (gen_random_uuid(), :u, :n) RETURNING id"
                ),
                {"u": self.user_id, "n": name},
            ).scalar_one()
        )

    def speaker(
        self,
        file_id: int,
        *,
        display_name: str | None = None,
        profile_id: int | None = None,
        identity_source: str | None = None,
        speech: tuple[tuple[float, float], ...] = ((0.0, 4.0), (10.0, 16.0)),
        in_source: bool = True,
    ) -> tuple[int, str]:
        sid, suuid = self.db.execute(
            text(
                "INSERT INTO speaker (user_id, media_file_id, name, display_name, profile_id, "
                "identity_source) VALUES (:u, :f, 'SPEAKER_' || gen_random_uuid(), :d, :p, :s) "
                "RETURNING id, uuid"
            ),
            {
                "u": self.user_id,
                "f": file_id,
                "d": display_name,
                "p": profile_id,
                "s": identity_source,
            },
        ).one()
        for start, end in speech:
            self.db.execute(
                text(
                    "INSERT INTO transcript_segment (media_file_id, speaker_id, start_time, "
                    "end_time, text) VALUES (:f, :s, :a, :b, 'words ' || gen_random_uuid())"
                ),
                {"f": file_id, "s": sid, "a": start, "b": end},
            )
        if in_source:
            self.os.docs[SOURCE][str(suuid)] = {"speaker_id": int(sid), "speaker_uuid": str(suuid)}
        return int(sid), str(suuid)

    def run(self):
        run, _ = repo.create_run_if_absent(self.db, LegacyKind.V4, SOURCE)
        return run

    def reload(self, run):
        return repo.get_run(self.db, run.uuid)

    def items(self, run) -> dict[int, tuple[str, str | None]]:
        rows = self.db.execute(
            text(
                "SELECT speaker_id, status, reason FROM voiceprint_upgrade_item WHERE run_id = :r"
            ),
            {"r": run.id},
        ).all()
        return {int(s): (str(st), r) for s, st, r in rows}

    def reviews(self) -> list[tuple[int, str, int | None, float | None]]:
        rows = self.db.execute(
            text(
                "SELECT speaker_id, reason, candidate_profile_id, confidence "
                "FROM speaker_identity_review ORDER BY id"
            )
        ).all()
        return [(int(s), str(r), c, f) for s, r, c, f in rows]


def install(monkeypatch, db_session, user_id: int) -> World:
    """Swap every slow seam of the upgrade for a fake; return the world to seed."""
    tracker = ScopeTracker(db_session)
    fake_os = FakeOpenSearch(tracker)
    engine = FakeEngine(tracker)
    world = World(db_session, user_id, tracker, fake_os, engine)
    monkeypatch.setattr(_db, "session_scope", tracker.scope)
    monkeypatch.setattr(source_index, "client", lambda: fake_os)
    monkeypatch.setattr(embed_file, "_default_writer", fake_os.write)
    monkeypatch.setattr(embed_mod, "get_client", lambda: engine)

    def object_exists(path: str) -> int | None:
        tracker.observe("minio.stat")
        return 1 if path in world.media_present else None

    monkeypatch.setattr(embed_phase.objects_minio_service, "object_exists_and_size", object_exists)
    monkeypatch.setattr(
        fingerprint,
        "_v5_meta",
        lambda: {"model_revision": REV, "math": "fp32", "engine_version": "0.8.0"},
    )
    monkeypatch.setattr(fingerprint, "update_speaker_index_meta", lambda updates: dict(updates))
    monkeypatch.setattr(
        notify,
        "notify_migration_admin",
        lambda uid, event, payload: world.notified.append((event, payload)),
    )
    return world


def drive(world: World, run, *, until: str | None = None, max_steps: int = 200) -> list:
    """Run steps (no Celery) until the phase named ``until`` is reached or the chain ends."""
    from app.services.voiceprint_upgrade.runner import run_one_step

    outcomes: list[Any] = []
    for _ in range(max_steps):
        current = world.reload(run)
        if until is not None and current.phase == until:
            return outcomes
        outcome = run_one_step(run.uuid)
        outcomes.append(outcome)
        if outcome.countdown is None:
            return outcomes
    raise AssertionError(f"the run did not reach {until} in {max_steps} steps")


@dataclass
class IdentityFakes:
    """Stand-ins for the aggregate rebuild and the profile kNN (OpenSearch I/O only)."""

    reconciled: list[Any] = field(default_factory=list)
    #: speaker uuid -> the matches ``msearch_profile_knn_batch`` returns (raw cosine).
    knn: dict[str, list[dict]] = field(default_factory=dict)
    #: The ``accessible_profile_ids`` each kNN call was given (None = owner's own profiles).
    accessible: list[set[int] | None] = field(default_factory=list)


def install_identity_fakes(world: World, monkeypatch) -> IdentityFakes:
    from app.services.voiceprint_upgrade import catchup
    from app.services.voiceprint_upgrade import rebuild
    from app.services.voiceprint_upgrade import rematch

    fakes = IdentityFakes()

    def reconcile(db, impact):
        # Stands in for a successful rebuild: each named profile gets its v5 document.
        fakes.reconciled.append(impact)
        if impact.profile_ids:
            rows = db.execute(
                text("SELECT uuid FROM speaker_profile WHERE id = ANY(CAST(:ids AS integer[]))"),
                {"ids": sorted(impact.profile_ids)},
            ).all()
            for (profile_uuid,) in rows:
                world.os.docs[V5].setdefault(
                    f"profile_{profile_uuid}",
                    {"document_type": "profile", "embedding": unit_vector(str(profile_uuid))},
                )
        return []

    def vectors(ids, *, strict=False):
        world.tracker.observe("opensearch.mget_vectors")
        held = world.os.docs[V5]
        return {i: held[i]["embedding"] for i in ids if i in held and "embedding" in held[i]}

    def knn(
        embeddings, user_id, threshold, k, organization_id, strict, accessible_profile_ids=None
    ):
        world.tracker.observe("opensearch.msearch")
        fakes.accessible.append(accessible_profile_ids)
        allowed = accessible_profile_ids
        return {
            u: [
                m
                for m in fakes.knn.get(u, [])
                if m["similarity"] >= threshold and (allowed is None or m["profile_id"] in allowed)
            ]
            for u in embeddings
        }

    monkeypatch.setattr(rebuild, "reconcile_speaker_impact", reconcile)
    monkeypatch.setattr(rematch, "get_speaker_embeddings_batch", vectors)
    monkeypatch.setattr(rematch, "msearch_profile_knn_batch", knn)
    monkeypatch.setattr(catchup, "get_speaker_embeddings_batch", vectors)
    monkeypatch.setattr(catchup, "msearch_profile_knn_batch", knn)
    return fakes
