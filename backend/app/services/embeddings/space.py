"""Identity of a vector space: the key that names it and the fingerprint that proves it (#978).

``docs/design/v080_search_phase2_plan.md`` section 10.3. Two vectors may be compared only when
they came from the same model, revision, window, dtype class and tokenizer, so those are what
the ``space_key`` (a name an index and an alias carry) and the ``fingerprint`` (a hash a served
model is checked against) are made of. ``EmbeddingSpec.provider`` is deliberately NOT part of
it: the parity gate (``parity.py``) exists precisely so that ``opensearch`` and ``remote``
produce the same vectors, and switching between them must not read as a new space.

``tokenizer_sha256`` and a pinned ``revision`` are unknown for a model embedded inside
OpenSearch (ML Commons). An identity that does not know them is the *unpinned* side of
:meth:`SpaceIdentity.matches`: it constrains what it knows, and the parity check covers the
rest.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from dataclasses import dataclass
from typing import Any

from .types import EmbeddingSpec

DTYPE_FP32 = "fp32"
DTYPE_FP16 = "fp16"
DTYPE_CLASSES = (DTYPE_FP32, DTYPE_FP16)

_SHA_CHARS = 8
_SLUG_MAX = 40
_NON_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class SpaceIdentity:
    """Everything that makes two embedding vectors comparable.

    Attributes:
        model: Hugging Face repo id.
        revision: Commit sha, ``None`` when unpinned.
        dimension: Vector width.
        window_tokens: Tokens embedded per text, special tokens included.
        space_type: ``cosinesimil``.
        tokenizer_sha256: Hash of the tokenizer file, ``None`` when not known.
        dtype_class: ``fp32`` or ``fp16``; half precision is a different space unless the
            parity floor says otherwise (M-SM0 measures it).
    """

    model: str
    revision: str | None
    dimension: int
    window_tokens: int
    space_type: str
    tokenizer_sha256: str | None
    dtype_class: str

    def canonical_json(self) -> str:
        """The one serialisation the hash is taken over (sorted keys, no whitespace)."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    def fingerprint(self) -> str:
        """Full sha256 hex of :meth:`canonical_json`."""
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()

    def space_key(self) -> str:
        """``<model-slug>-<dim>-w<window>-<sha8>``: lowercase, ``[a-z0-9-]``, alias-safe."""
        return (
            f"{model_slug(self.model)}-{self.dimension}-w{self.window_tokens}-"
            f"{self.fingerprint()[:_SHA_CHARS]}"
        )

    def matches(self, served: SpaceIdentity) -> bool:
        """Whether ``served`` produces this space's vectors.

        An unknown (``None``) revision or tokenizer hash on THIS side is not compared; a known
        one must be equal. The reverse is a mismatch: an index pinned to a revision is never
        queried by a server that cannot say which revision it runs.
        """
        for name in ("model", "dimension", "window_tokens", "space_type", "dtype_class"):
            if getattr(self, name) != getattr(served, name):
                return False
        return all(
            getattr(self, name) is None or getattr(self, name) == getattr(served, name)
            for name in ("revision", "tokenizer_sha256")
        )

    def meta_keys(self) -> dict[str, Any]:
        """What ``_meta.embedding`` gains beside the ``EmbeddingSpec`` fields."""
        return {
            "space_key": self.space_key(),
            "fingerprint": self.fingerprint(),
            "tokenizer_sha256": self.tokenizer_sha256,
            "dtype_class": self.dtype_class,
        }


def model_slug(model: str) -> str:
    """``sentence-transformers/all-MiniLM-L6-v2`` -> ``all-minilm-l6-v2`` (bounded length)."""
    name = model.rsplit("/", 1)[-1].lower()
    return _NON_SLUG.sub("-", name).strip("-")[:_SLUG_MAX].strip("-") or "model"


def dtype_class_of(served_dtype: str | None) -> str:
    """Map a server's dtype string (TEI ``model_dtype``: ``float16``, ``float32``) to a class.

    Anything that is not half precision is ``fp32``; a half-precision name is ``fp16``.
    """
    return DTYPE_FP16 if served_dtype and "16" in served_dtype else DTYPE_FP32


def identity_for(
    spec: EmbeddingSpec,
    *,
    tokenizer_sha256: str | None = None,
    dtype_class: str = DTYPE_FP32,
) -> SpaceIdentity:
    """The identity of the space ``spec`` defines (the provider name is dropped).

    Raises:
        ValueError: ``dtype_class`` is not ``fp32`` or ``fp16``.
    """
    if dtype_class not in DTYPE_CLASSES:
        raise ValueError(f"dtype_class must be one of {DTYPE_CLASSES}, got {dtype_class!r}")
    return SpaceIdentity(
        model=spec.model,
        revision=spec.revision,
        dimension=spec.dimension,
        window_tokens=spec.window_tokens,
        space_type=spec.space_type,
        tokenizer_sha256=tokenizer_sha256,
        dtype_class=dtype_class,
    )


def identity_from_meta(meta: dict[str, Any] | None) -> SpaceIdentity | None:
    """Read an index's ``_meta.embedding`` back into an identity.

    An index written before SM-A has the ``EmbeddingSpec`` fields but no tokenizer hash or
    dtype class: it reads as an unpinned ``fp32`` identity. ``None`` when there is no usable
    block at all.
    """
    block = (meta or {}).get("embedding")
    if not isinstance(block, dict):
        return None
    try:
        return SpaceIdentity(
            model=block["model"],
            revision=block.get("revision"),
            dimension=int(block["dimension"]),
            window_tokens=int(block["window_tokens"]),
            space_type=block["space_type"],
            tokenizer_sha256=block.get("tokenizer_sha256"),
            dtype_class=block.get("dtype_class", DTYPE_FP32),
        )
    except (KeyError, TypeError, ValueError):
        return None
