"""The one catalog of local ASR models (Whisper and Parakeet) a deployment can download and select.

Stdlib only, on purpose: ``schemas/media.py`` (the per-file model validator), the ASR provider
catalog, the discovery scan and the ``/asr-settings/local-model/set`` allow-list all read it,
and none of them may pay for an import of
``app.services.asr`` (which pulls in every cloud provider) or of a model library.

Sizes are the sum of the files each entry's ``files`` selects, measured from the Hugging Face
file-metadata API on 2026-10-15 (``HfApi.model_info(repo, files_metadata=True)``). Each entry
carries the Hub ``revision`` it is downloaded at; the file hashes are not kept here, they are the
manifest set's (``engine/models/manifest.toml``). The engine's model descriptors
(``engine/config/models.gen.json``) are generated from this module by
``scripts/generate-engine-model-catalog.py``. VRAM figures
are float16 inference *hints* carried over from the earlier hand-typed provider catalog; they
have not been measured here, so a UI must label them as estimates.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal
from typing import NamedTuple

# The Whisper/CT2 file allow-list, equal to the ``allow_patterns`` of faster-whisper 1.2.1's
# ``faster_whisper.utils.download_model`` (the package is not installed in the backend).
WHISPER_CT2_FILES: tuple[str, ...] = (
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
)

PARAKEET_V2_FILES: tuple[str, ...] = ("model.safetensors", "vocab.txt")
PARAKEET_V3_FILES: tuple[str, ...] = ("model.safetensors", "parakeet_vocab.json")
# NVIDIA publishes the 110M model only as a `.nemo`; the engine converts it at provisioning.
PARAKEET_110M_FILES: tuple[str, ...] = ("parakeet-tdt_ctc-110m.nemo", "README.md")

# Whether the catalog offers Parakeet TDT-CTC 110M. Offered since its measurement on 2026-12-08:
# the encoder matches NeMo's reference (worst relative L2 below 1e-4, RTX 3080 Ti), AMI dev pooled
# WER is 28.34 % (Parakeet 0.6B v2: 27.19 %; Whisper small 30.20 %) and its word-time offset is the
# row's `timing_offset_ms`. The engine serves it from `[models.parakeet-tdt-ctc-110m]` once its model
# set is accepted and provisioned (`engine/models/manifest.toml`); setting this False removes it from
# every list again, after which the descriptors (`scripts/generate-engine-model-catalog.py --write`)
# and the pipeline docs (`scripts/generate-pipeline-docs.py --write`) are regenerated.
PARAKEET_110M_OFFERED = True

# The light Whisper models the engine's native runtime serves, by catalog id. Each model's pinned
# checkpoint is a manifest set the engine's own exporter converts (`engine/models/manifest.toml`); a
# row gets its `native_source` and `engine_served`, and so is offered, only when its id is listed
# here. Measured on AMI dev (18 meetings, 9.67 h, beam 5, 2026-12-08, RTX 3080 Ti), pooled WER
# against large-v3-turbo's 27.84 %: small 30.20 %, base 31.56 %, tiny 34.55 %. The `.en` builds are
# not offered: small.en (30.68 %) and base.en (31.61 %) are worse than the multilingual build of the
# same size, and tiny.en (33.41 %) gains 1.14 points but its word starts are looser (within 100 ms
# 50.1 % against 57.3 %). distil-large-v3 is not offered yet: its measurement
# has not finished. Turning a model on is adding its id to this set, then regenerating the
# descriptors (`scripts/generate-engine-model-catalog.py --write`) and the pipeline docs
# (`scripts/generate-pipeline-docs.py --write`).
LIGHT_WHISPER_OFFERED: frozenset[str] = frozenset({"small", "base", "tiny"})

# The files faster-whisper cannot load a model without (a subset of WHISPER_CT2_FILES).
WHISPER_CT2_REQUIRED: tuple[str, ...] = ("config.json", "model.bin")

LanguageSupport = Literal["multilingual", "english_only", "english_optimized"]
Family = Literal["whisper", "parakeet"]
Tier = Literal["default", "light", "restricted"]

# The tasks a model can be the recommended pick for, in the order a UI lists them. ``live`` is
# reserved for the live-streaming wave and is not a value yet.
RECOMMENDED_TASKS: tuple[str, ...] = ("speed", "multilingual", "translation", "light_gpu", "cpu")
PROFILES: tuple[str, ...] = ("self_hosted", "hosted")

# The named language set of the engine descriptors for every multilingual Whisper build.
WHISPER_LANGUAGES = "whisper-99"
WHISPER_LANGUAGE_COUNT = 99

# The 25 languages of NVIDIA's model card for Parakeet TDT 0.6B v3.
PARAKEET_V3_LANGUAGES: tuple[str, ...] = (
    "bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr", "hr", "hu", "it",
    "lt", "lv", "mt", "nl", "pl", "pt", "ro", "ru", "sk", "sl", "sv", "uk",
)  # fmt: skip

# The spike-measured bias of Parakeet word times; to be replaced by the benchmark value.
PARAKEET_TIMING_OFFSET_MS = -40

_MIT_URL = "https://huggingface.co/openai/whisper-{}"
_PARAKEET_URL = "https://huggingface.co/nvidia/parakeet-tdt-0.6b-{}"


@dataclass(frozen=True)
class LocalAsrModel:
    """One downloadable local ASR model.

    Attributes:
        id: What is stored in ``asr.local_model`` and sent by the UI (never changes).
        repo_id: Hugging Face repository holding the weights the runtime loads.
        display_name: Human label.
        approx_bytes: Sum of the ``files`` in the repository.
        vram_hint_gb: Hint for float16 inference, not a measurement.
        language_support: ``multilingual``, ``english_only`` or ``english_optimized``.
        supports_translation: Whether the model can translate to English.
        is_default: Whether this is the model a fresh deployment uses.
        family: ``whisper`` or ``parakeet``.
        engine_id: The key of the engine's profiles and of the manifest set.
        runtimes: Engine runtimes that can serve it (``ct2``, ``native``, ``scriptrs``).
        tier: ``default``, ``light`` or ``restricted``.
        languages: A named set (``whisper-99``) or an explicit tuple of codes.
        tasks: ``transcribe``, and ``translate`` only where the weights support it.
        timestamp_grid_ms: Resolution of the model's timestamps.
        timing_offset_ms: The per-model constant bias of word times.
        word_normaliser: ``none`` or ``crisperwhisper``.
        revision: The Hub commit the files are downloaded at.
        files: ``fnmatch`` allow-list of the repository files the runtime needs.
        licence_id: SPDX id of the weights' licence.
        commercial_use: Whether the licence allows commercial use.
        acceptance_required: Whether the operator must accept the licence first.
        licence_url: Where the licence text is.
        licence_sha256: The licence version an acceptance must name: the sha256 of the licence
            file the manifest set pins (``[sets.<engine_id>.acceptance]``). Empty unless
            ``acceptance_required``; ``scripts/generate-engine-model-catalog.py --check`` keeps it
            equal to the manifest.
        vram_weights_mb: Size of the weights in memory, in MB (a hint).
        engine_served: Whether the engine serves it (its config has a ``[models.<engine_id>]``
            table), which requires a manifest set: its own, or ``<engine_id>-native`` for a
            model the native runtime serves.
        native_source: The Hugging Face ``(repository, revision)`` the engine's native runtime
            exports its weights from (``ot-engine models export-whisper``); ``None`` when the
            native runtime does not serve the model. Its manifest set is
            ``<engine_id>-native``.
        recommended_for: The tasks (:data:`RECOMMENDED_TASKS`) this model is the one recommended
            pick for. Provisional until the milestone-2 measurements confirm them; never set on a
            ``restricted`` model.
    """

    id: str
    repo_id: str
    display_name: str
    approx_bytes: int
    vram_hint_gb: float
    language_support: LanguageSupport
    supports_translation: bool
    family: Family
    engine_id: str
    runtimes: tuple[str, ...]
    tier: Tier
    languages: str | tuple[str, ...]
    tasks: tuple[str, ...]
    timestamp_grid_ms: int
    timing_offset_ms: int
    word_normaliser: str
    revision: str
    files: tuple[str, ...]
    licence_id: str
    commercial_use: bool
    acceptance_required: bool
    licence_url: str
    vram_weights_mb: int
    licence_sha256: str = ""
    is_default: bool = False
    engine_served: bool = False
    native_source: tuple[str, str] | None = None
    recommended_for: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a recommendation that names an unknown task or sits on a restricted model."""
        unknown = set(self.recommended_for) - set(RECOMMENDED_TASKS)
        if unknown:
            raise ValueError(f"{self.id}: unknown recommended task(s) {sorted(unknown)}")
        if self.recommended_for and not self.commercial_use:
            raise ValueError(f"{self.id}: a non-commercial model is never a recommended pick")

    @property
    def required_files(self) -> tuple[str, ...]:
        """Files a snapshot must hold, by exact name, for the model to count as downloaded."""
        return WHISPER_CT2_REQUIRED if self.family == "whisper" else self.files

    @property
    def language_count(self) -> int:
        """How many languages the model transcribes (what the UI shows)."""
        if isinstance(self.languages, str):
            return WHISPER_LANGUAGE_COUNT
        return len(self.languages)

    @property
    def english_only(self) -> bool:
        """Whether the model only transcribes English (forces ``language = en``)."""
        return self.language_support == "english_only"


def _whisper(
    model_id: str,
    repo_id: str,
    display_name: str,
    approx_bytes: int,
    vram_hint_gb: float,
    language_support: LanguageSupport,
    supports_translation: bool,
    revision: str,
    tier: Tier,
    is_default: bool = False,
    native_source: tuple[str, str] | None = None,
    recommended_for: tuple[str, ...] = (),
    licence_url: str | None = None,
) -> LocalAsrModel:
    """Build a Whisper/CT2 entry; CrisperWhisper alone overrides the licence and normaliser.

    A ``native_source`` adds the engine's ``native`` runtime, which exports its weights from that
    Hugging Face checkpoint; the engine serves exactly those Whisper models (``engine_served``).
    """
    crisper = model_id == "nyrahealth/faster_CrisperWhisper"
    return LocalAsrModel(
        id=model_id,
        repo_id=repo_id,
        display_name=display_name,
        approx_bytes=approx_bytes,
        vram_hint_gb=vram_hint_gb,
        language_support=language_support,
        supports_translation=supports_translation,
        family="whisper",
        engine_id="whisper-" + ("crisperwhisper" if crisper else model_id),
        runtimes=("ct2", "native") if native_source else ("ct2",),
        tier=tier,
        languages=("en",) if language_support == "english_only" else WHISPER_LANGUAGES,
        tasks=("transcribe", "translate") if supports_translation else ("transcribe",),
        timestamp_grid_ms=20,
        timing_offset_ms=0,
        word_normaliser="crisperwhisper" if crisper else "none",
        revision=revision,
        files=WHISPER_CT2_FILES,
        licence_id="CC-BY-NC-4.0" if crisper else "MIT",
        commercial_use=not crisper,
        acceptance_required=False,
        licence_url=licence_url
        or (
            "https://huggingface.co/nyrahealth/CrisperWhisper"
            if crisper
            else _MIT_URL.format(repo_id.rsplit("whisper-", 1)[-1])
        ),
        vram_weights_mb=approx_bytes // 1_000_000,
        is_default=is_default,
        engine_served=native_source is not None,
        native_source=native_source,
        recommended_for=recommended_for,
    )


def _parakeet(
    version: str,
    approx_bytes: int,
    revision: str,
    languages: tuple[str, ...],
    files: tuple[str, ...],
    engine_served: bool = False,
    recommended_for: tuple[str, ...] = (),
) -> LocalAsrModel:
    return LocalAsrModel(
        id=f"parakeet-tdt-0.6b-{version}",
        repo_id=f"avencera/parakeet-tdt-0.6b-{version}-cuda",
        display_name=f"Parakeet TDT 0.6B {version}",
        approx_bytes=approx_bytes,
        vram_hint_gb=4,
        language_support="multilingual" if len(languages) > 1 else "english_only",
        supports_translation=False,
        family="parakeet",
        engine_id=f"parakeet-tdt-0_6b-{version}",
        runtimes=("scriptrs",),
        tier="default",
        languages=languages,
        tasks=("transcribe",),
        timestamp_grid_ms=80,
        timing_offset_ms=PARAKEET_TIMING_OFFSET_MS,
        word_normaliser="none",
        revision=revision,
        files=files,
        licence_id="CC-BY-4.0",
        commercial_use=True,
        acceptance_required=False,
        licence_url=_PARAKEET_URL.format(version),
        vram_weights_mb=approx_bytes // 1_000_000,
        engine_served=engine_served,
        recommended_for=recommended_for,
    )


class _Light(NamedTuple):
    """One light Whisper model: its CTranslate2 build and the checkpoint the engine exports."""

    id: str
    display_name: str
    ct2_bytes: int
    vram_hint_gb: float
    multilingual: bool
    ct2_revision: str
    native_revision: str
    recommended_for: tuple[str, ...] = ()


# The native checkpoint is `openai/whisper-<id>` at the Hub `sha` of its main branch on 2026-12-08;
# the manifest set `whisper-<id>-native` pins the same commit and the hashes of its files.
_LIGHT_WHISPER: tuple[_Light, ...] = (
    _Light(
        "small",
        "Small",
        486_212_372,
        2,
        True,
        "536b0662742c02347bc0e980a01041f333bce120",
        "973afd24965f72e36ca33b3055d56a652f456b4d",
        ("light_gpu", "cpu"),
    ),
    _Light(
        "small.en",
        "Small (English)",
        486_098_798,
        2,
        False,
        "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
        "e8727524f962ee844a7319d92be39ac1bd25655a",
    ),
    _Light(
        "base",
        "Base",
        147_882_941,
        1,
        True,
        "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        "e37978b90ca9030d5170a5c07aadb050351a65bb",
    ),
    _Light(
        "base.en",
        "Base (English)",
        147_769_510,
        1,
        False,
        "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
        "911407f4214e0e1d82085af863093ec0b66f9cd6",
    ),
    _Light(
        "tiny",
        "Tiny",
        78_203_619,
        1,
        True,
        "d90ca5fe260221311c53c58e660288d3deb8d356",
        "169d4a4341b33bc18d8881c4b69c2e104e1cc0af",
    ),
    _Light(
        "tiny.en",
        "Tiny (English)",
        78_090_594,
        1,
        False,
        "0d3d19a32d3338f10357c0889762bd8d64bbdeba",
        "87c7102498dcde7456f24cfd30239ca606ed9063",
    ),
)

# distil-large-v3 is English-only (a 2-layer decoder distilled from large-v3), MIT, ~1.5 GB in FP16:
# the same weight class as large-v3-turbo, so it is a speed alternative rather than a small-card
# model and sits in the `default` tier.
_DISTIL_LARGE_V3 = (
    "Systran/faster-distil-whisper-large-v3",
    "c3058b475261292e64a0412df1d2681c06260fab",
    ("distil-whisper/distil-large-v3", "8d451f7dd78e428d06b6b2f4ee2b2b43f24932f5"),
)


def light_whisper_rows(offered: Collection[str]) -> tuple[LocalAsrModel, ...]:
    """The light Whisper rows, with the engine's native runtime on the offered ones.

    Args:
        offered: The catalog ids the engine serves (:data:`LIGHT_WHISPER_OFFERED`): each such row
            gets its ``native_source`` and ``engine_served``.

    Returns:
        The rows in listing order. A row not in ``offered`` is a CTranslate2-only row the engine
        does not serve: it stays in the catalog so it has an engine descriptor (a class can
        point the engine's Whisper slot at it) but :func:`offered_models` omits it.
    """
    rows = [
        _whisper(
            m.id,
            f"Systran/faster-whisper-{m.id}",
            m.display_name,
            m.ct2_bytes,
            m.vram_hint_gb,
            "multilingual" if m.multilingual else "english_only",
            m.multilingual,
            m.ct2_revision,
            "light",
            native_source=(
                (f"openai/whisper-{m.id}", m.native_revision) if m.id in offered else None
            ),
            recommended_for=m.recommended_for,
        )
        for m in _LIGHT_WHISPER
    ]
    repo_id, revision, native = _DISTIL_LARGE_V3
    rows.insert(
        0,
        _whisper(
            "distil-large-v3",
            repo_id,
            "Distil Large V3 (English)",
            1_516_479_628,
            4,
            "english_only",
            False,
            revision,
            "default",
            native_source=native if "distil-large-v3" in offered else None,
            licence_url="https://huggingface.co/distil-whisper/distil-large-v3",
        ),
    )
    return tuple(rows)


# Order is the order the UI lists them and the provider catalog serves them: the default first,
# then by size descending, then the English-only and legacy builds, then Parakeet. Revisions are
# the Hub ``sha`` of each repository's main branch on 2026-12-05 (metadata API, no weights).
_STANDING_ASR_MODELS: tuple[LocalAsrModel, ...] = (
    _whisper(
        "large-v3-turbo",
        "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "Large V3 Turbo",
        1_621_665_983,
        6,
        "english_optimized",
        False,
        "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
        "default",
        True,
        native_source=(
            "openai/whisper-large-v3-turbo",
            "41f01f3fe87f28c78e2fbf8b568835947dd65ed9",
        ),
        recommended_for=("multilingual",),
    ),
    _whisper(
        "large-v3",
        "Systran/faster-whisper-large-v3",
        "Large V3",
        3_090_835_702,
        10,
        "multilingual",
        True,
        "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        "default",
        recommended_for=("translation",),
    ),
    _whisper(
        "large-v2",
        "Systran/faster-whisper-large-v2",
        "Large V2",
        3_089_578_858,
        10,
        "multilingual",
        True,
        "f0fe81560cb8b68660e564f55dd99207059c092e",
        "default",
    ),
    _whisper(
        "large-v1",
        "Systran/faster-whisper-large-v1",
        "Large V1",
        3_089_578_414,
        10,
        "multilingual",
        True,
        "b07c8d4be0be90092aa01a29c975077acb8d15c9",
        "default",
    ),
    _whisper(
        "medium",
        "Systran/faster-whisper-medium",
        "Medium",
        1_530_571_735,
        5,
        "multilingual",
        True,
        "08e178d48790749d25932bbc082711ddcfdfbc4f",
        "default",
    ),
    _whisper(
        "medium.en",
        "Systran/faster-whisper-medium.en",
        "Medium (English)",
        1_530_457_748,
        5,
        "english_only",
        False,
        "a29b04bd15381511a9af671baec01072039215e3",
        "default",
    ),
    *light_whisper_rows(LIGHT_WHISPER_OFFERED),
    # The CTranslate2 build is the only CrisperWhisper variant faster-whisper can load; the
    # PyTorch checkpoint nyrahealth/CrisperWhisper has no model.bin. It is a large-v3-sized
    # model, so the old catalog's "~3 GB VRAM" was almost certainly wrong; 10 is a hint to
    # be measured.
    _whisper(
        "nyrahealth/faster_CrisperWhisper",
        "nyrahealth/faster_CrisperWhisper",
        "CrisperWhisper (English)",
        3_091_111_230,
        10,
        "english_only",
        False,
        "6a042898d09e64133d76ef09b8bb25440debaa17",
        "restricted",
    ),
    _parakeet(
        "v3",
        2_508_444_512 + 151_122,
        "01ffcdb65d1e0087f4f12bbe87f5413f9b429626",
        PARAKEET_V3_LANGUAGES,
        PARAKEET_V3_FILES,
        # The engine serves both on scriptrs (models.parakeet-tdt-0_6b-v{3,2}).
        engine_served=True,
        recommended_for=("speed",),
    ),
    _parakeet(
        "v2",
        2_471_715_672 + 9_384,
        "ff259a9006fcd3fe19077ec5b76165c7703a7245",
        ("en",),
        PARAKEET_V2_FILES,
        engine_served=True,
    ),
)


# NVIDIA's Parakeet TDT-CTC 110M, the English light model of the Parakeet family, run on its TDT
# head. The CC-BY-4.0 card says that downloading the model accepts the licence, so the set carries
# an acceptance (engine/models/manifest.toml); `licence_sha256` is that card's sha256. It is the
# pick for no task: each task has one pick and the light-GPU one is a Whisper model.
PARAKEET_110M = LocalAsrModel(
    id="parakeet-tdt-ctc-110m",
    repo_id="nvidia/parakeet-tdt_ctc-110m",
    display_name="Parakeet TDT-CTC 110M (English)",
    approx_bytes=459_243_520 + 10_120,
    vram_hint_gb=1,
    language_support="english_only",
    supports_translation=False,
    family="parakeet",
    engine_id="parakeet-tdt-ctc-110m",
    runtimes=("scriptrs",),
    tier="light",
    languages=("en",),
    tasks=("transcribe",),
    timestamp_grid_ms=80,
    # Measured 2026-12-08 on an RTX A6000 by the engine's job path (`asr_file`, AMI dev, 18
    # meetings, 9.67 h, scored with scripts/score_asr_parity.py): words start +0.106 s late
    # (signed median) at offset 0, so -100 ms (rounded; v2, measured the same way, is -40).
    timing_offset_ms=-100,
    word_normaliser="none",
    revision="431a349f3051ab85c22b9b7a2741b5fe77065665",
    files=PARAKEET_110M_FILES,
    licence_id="CC-BY-4.0",
    commercial_use=True,
    acceptance_required=True,
    licence_url="https://huggingface.co/nvidia/parakeet-tdt_ctc-110m",
    licence_sha256="b3b64ddb87cc162ebba6f1cbdc5770d036615c845703622a12a2eb1c6792114a",
    vram_weights_mb=230,
    engine_served=True,
)

LOCAL_ASR_MODELS: tuple[LocalAsrModel, ...] = (
    *_STANDING_ASR_MODELS,
    *((PARAKEET_110M,) if PARAKEET_110M_OFFERED else ()),
)


def offered_models(profile: str) -> tuple[LocalAsrModel, ...]:
    """The models a deployment profile may list, download, select and run.

    Only models the engine serves (``engine_served``) are offered: the engine is the only local
    runtime, so a row it does not serve could be downloaded and chosen but never run. The other
    rows stay in the catalog for the engine descriptors and for reading what older installs
    stored (:func:`served_model_id`). ``self_hosted`` then offers every served model, restricted
    ones included (the operator downloads those themselves and sees the licence). ``hosted``
    offers only commercially usable models that return word times.

    Raises:
        ValueError: ``profile`` is not one of :data:`PROFILES`; an unknown name is never read as
            the open profile.
    """
    if profile not in PROFILES:
        raise ValueError(f"unknown catalog profile {profile!r}; expected one of {PROFILES}")
    served = tuple(m for m in LOCAL_ASR_MODELS if m.engine_served)
    if profile == "self_hosted":
        return served
    return tuple(m for m in served if m.commercial_use and m.timestamp_grid_ms > 0)


LOCAL_ASR_MODEL_IDS: frozenset[str] = frozenset(m.id for m in LOCAL_ASR_MODELS)

#: The model a fresh deployment uses, and what a stored name the engine does not serve runs as.
DEFAULT_MODEL_ID: str = next(m.id for m in LOCAL_ASR_MODELS if m.is_default)

_BY_ID: dict[str, LocalAsrModel] = {m.id: m for m in LOCAL_ASR_MODELS}

ALIASES: dict[str, str] = {
    "crisperwhisper": "nyrahealth/faster_CrisperWhisper",
    "faster_crisperwhisper": "nyrahealth/faster_CrisperWhisper",
    "nyrahealth/CrisperWhisper": "nyrahealth/faster_CrisperWhisper",
}


def get(model_id: str) -> LocalAsrModel | None:
    """Return the catalog entry for an exact id, or ``None``."""
    return _BY_ID.get(model_id)


def canonical_id(name: str) -> str | None:
    """Resolve a name to a catalog id, applying :data:`ALIASES`.

    Args:
        name: A catalog id or a known alias.

    Returns:
        The catalog id, or ``None`` when the name is not in the catalog. Repository ids that
        are not catalog entries are never accepted.
    """
    resolved = ALIASES.get(name, name)
    return resolved if resolved in _BY_ID else None


def find(name: str) -> LocalAsrModel | None:
    """Return the entry a name designates: a catalog id, an alias or an engine id, else ``None``."""
    canonical = canonical_id(name)
    if canonical is not None:
        return _BY_ID[canonical]
    return next((m for m in LOCAL_ASR_MODELS if m.engine_id == name), None)


def served_model_id(name: str) -> str:
    """The catalog id a stored model name runs as: itself when the engine serves it, else the default.

    For a value saved before the engine became the only runtime (an admin default, a per-file
    request replayed by a retry, an env value): a name the engine does not serve, or that is not
    in the catalog at all, would otherwise be sent to the engine, which reruns it on its own
    model or, for a per-file choice, refuses the job. Reading it as :data:`DEFAULT_MODEL_ID`
    makes what the UI shows and what the engine is asked for the same model.

    Args:
        name: A catalog id, alias or engine id.

    Returns:
        The served catalog id ``name`` designates, else :data:`DEFAULT_MODEL_ID`.
    """
    entry = find(name)
    return entry.id if entry is not None and entry.engine_served else DEFAULT_MODEL_ID


def provider_model_dicts() -> list[dict]:
    """Return the entries the ASR provider catalog serves as ``local.models``.

    The descriptions are fixed text built from the catalog's hints, so the provider catalog
    and the Settings model library cannot disagree about a model.
    """
    return [
        {
            "id": m.id,
            "display_name": m.display_name,
            "description": (
                f"~{m.vram_hint_gb:g} GB VRAM (estimate)" + (", default" if m.is_default else "")
            ),
            "price_per_min_batch": 0,
            "supports_diarization": True,
            "supports_translation": m.supports_translation,
            "language_support": m.language_support,
            "approx_bytes": m.approx_bytes,
            "vram_hint_gb": m.vram_hint_gb,
            "family": m.family,
            "language_count": m.language_count,
            "timestamp_grid_ms": m.timestamp_grid_ms,
            "licence_id": m.licence_id,
            "commercial_use": m.commercial_use,
            "recommended_for": list(m.recommended_for),
            **({"languages": 1} if m.language_support == "english_only" else {}),
            **({"is_default": True} if m.is_default else {}),
        }
        for m in LOCAL_ASR_MODELS
    ]
