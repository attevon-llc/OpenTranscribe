"""Speaker bank keys (plan A.4.3): what changes a key_id, what must not, and the pinned policy."""

from __future__ import annotations

import copy
import hashlib
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import keys
from speaker_bank.errors import BankError

# sha256 of each released policy's canonical bytes. Editing a released policy changes its digest
# and fails test_released_policy_bytes_are_pinned: add a new policy_version instead of editing.
PINNED_POLICY_DIGESTS = {
    1: {
        "turn": "f05d3492d78dae68f4e45230ec1895c955500a61b9b1b04a7c67ec10f81c8ea2",
        "speaker_reference": "e2732880b15d0c109e10466f57e106ff03701dc84446e4f1b9aa215e7149d044",
        "speaker_system": "1f4b9f3829dcdf8325c503287b4e18c4f820fa46f36e13dbaf8f320d392eb8ca",
        "speaker_embed": "fd7a2378e44f61220e8f02743ef238cab0406d81494842ec0a9d8dd7e1e0f7a7",
        "chunk": "5c9dcc225bfc665028125734b4077a34676e5168dd2e5572fe65acf17573ebf3",
    }
}


def _digest(version, name):
    return hashlib.sha256(keys.canonical_bytes(keys.POLICIES[version][name])).hexdigest()


_WEIGHTS = {"pytorch_model.bin": "a" * 64}


def _identity(**over):
    identity = {
        "producer": "reference",
        "kind": "turn",
        "embedding_model": keys.model_ref(
            "wespeaker-voxceleb-resnet34-LM",
            "pyannote/wespeaker-voxceleb-resnet34-LM",
            "r1",
            _WEIGHTS,
        ),
        "segmentation": keys.reference_segmentation("ot-speaker-bank-labels/v1"),
        "policy": keys.make_policy("turn", normalisation="l2", math="fp32", execution="cpu"),
    }
    identity.update(over)
    return identity


def _doc(identity=None, **provenance):
    return keys.key_document(
        identity or _identity(), stages_available=["vectors"], provenance=provenance
    )


def test_key_id_is_sixteen_hex_of_the_identity_hash():
    key_id = keys.key_id(_identity())
    assert len(key_id) == 16
    int(key_id, 16)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda i: i.update(producer="v070-native"),
        lambda i: i.update(kind="speaker"),
        lambda i: i["embedding_model"]["weights_sha256"].update({"pytorch_model.bin": "b" * 64}),
        lambda i: i["segmentation"].update(kind="model"),
        lambda i: i["policy"].update(min_turn_s=2.0),
        lambda i: i["policy"].update(normalisation="none"),
    ],
    ids=["producer", "kind", "weights", "segmentation", "policy-field", "normalisation"],
)
def test_key_id_changes_with_every_identity_field(mutate):
    base = _identity()
    changed = copy.deepcopy(base)
    mutate(changed)
    assert keys.key_id(changed) != keys.key_id(base)


def test_key_id_ignores_provenance():
    first = _doc(code_commit="aaaa", host="h1", created_utc="2026-12-05T00:00:00Z")
    second = _doc(code_commit="bbbb", host="h2", gpu="A6000", created_utc="2027-01-01T00:00:00Z")
    assert first["key_id"] == second["key_id"]


def test_key_id_does_not_depend_on_dict_order():
    identity = _identity()
    reordered = dict(reversed(list(identity.items())))
    assert keys.key_id(identity) == keys.key_id(reordered)


def test_released_policy_bytes_are_pinned():
    for version, names in PINNED_POLICY_DIGESTS.items():
        for name, digest in names.items():
            assert _digest(version, name) == digest, (
                f"policy {name!r} v{version} changed: add policy_version {version + 1} "
                "instead of editing a released policy"
            )
    assert set(keys.POLICIES) == set(PINNED_POLICY_DIGESTS), "pin every released policy version"


def test_make_policy_carries_the_version_and_runtime_choices():
    policy = keys.make_policy(
        "chunk", normalisation="none", math="tf32", execution="cuda", step_s=1.0
    )
    assert policy["policy_version"] == keys.POLICY_VERSION
    assert (policy["normalisation"], policy["math"], policy["execution"]) == (
        "none",
        "tf32",
        "cuda",
    )
    assert policy["step_s"] == 1.0


def test_validate_rejects_a_key_id_that_is_not_the_hash():
    doc = _doc()
    doc["key_id"] = "0" * 16
    with pytest.raises(BankError, match="not the hash"):
        keys.validate_key_document(doc)


def test_validate_accepts_what_key_document_builds():
    assert keys.validate_key_document(_doc(code_commit="abc"))["identity"]["kind"] == "turn"


def test_model_needs_a_weights_digest():
    with pytest.raises(BankError, match="sha256"):
        keys.model_ref("m", "repo", "rev", {})
    with pytest.raises(BankError, match="sha256"):
        keys.model_ref("m", "repo", "rev", {"w.bin": "short"})


def test_unknown_provenance_field_is_refused():
    with pytest.raises(BankError, match="provenance"):
        _doc(favourite_colour="blue")


def test_the_bank_package_never_uses_pickle():
    banned = ("import pickle", "from pickle", "allow_pickle=True", "cPickle", "torch.load(")
    offenders = [
        f"{path.relative_to(_SCRIPTS)}: {needle}"
        for path in (_SCRIPTS / "speaker_bank").rglob("*.py")
        for needle in banned
        if needle in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
