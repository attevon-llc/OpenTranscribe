"""The NVIDIA streaming models the live engine can run, with the licence each one needs accepted.

Stdlib only, like ``local_asr_catalog``. The engine serves one of these model sets for the
``nvidia_streaming`` live engine (``[live.streaming]`` in ``engine/config/defaults.toml``, whichever
is installed); each is published under a licence of its own, so the engine's model manifest
(``engine/models/manifest.toml``) gives each set an ``[acceptance]`` table and the engine serves
the set only once that licence version is accepted. The facts here repeat the manifest's for the
model settings page (licence shown, acceptance recorded); ``tests/unit/local_models/test_live_streaming_catalog.py``
keeps them equal to the manifest.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StreamingModel:
    """One NVIDIA streaming model set.

    Attributes:
        id: The manifest set name; also what an acceptance record names (``model_id``).
        display_name: Human label.
        repo_id: The Hugging Face repository the set is pulled from.
        revision: The Hub commit the set is pinned at.
        approx_bytes: Sum of the files the set downloads (the ``.nemo`` checkpoint and its card).
        multilingual: Whether the model transcribes more than English.
        licence_id: The acceptance's licence id, as the manifest and every record write it.
        licence_name: The licence's name, for people.
        licence_url: Where the licence text is.
        licence_sha256: The licence version an acceptance must name: the sha256 of the model card
            the set pins.
        model_card_url: The model card on the Hub.
    """

    id: str
    display_name: str
    repo_id: str
    revision: str
    approx_bytes: int
    multilingual: bool
    licence_id: str
    licence_name: str
    licence_url: str
    licence_sha256: str
    model_card_url: str
    acceptance_required: bool = True

    @property
    def engine_id(self) -> str:
        """The engine's name for the set (the manifest set name)."""
        return self.id


STREAMING_MODELS: tuple[StreamingModel, ...] = (
    StreamingModel(
        id="nemotron-speech-streaming-en-0_6b",
        display_name="Nemotron Speech Streaming EN 0.6B",
        repo_id="nvidia/nemotron-speech-streaming-en-0.6b",
        revision="ebe59e5a817142986528bbbee5dba8db7b38ed50",
        approx_bytes=2_473_041_920 + 25_987,
        multilingual=False,
        licence_id="nvidia-open-model-license",
        licence_name="NVIDIA Open Model License",
        licence_url=(
            "https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/"
        ),
        licence_sha256="7701f4b2f1c16542c8ceb2b3a61dd144032898c17f4dc9cc1bbecda6972edec8",
        model_card_url="https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b",
    ),
    StreamingModel(
        id="nemotron-3_5-asr-streaming-0_6b",
        display_name="Nemotron 3.5 ASR Streaming 0.6B",
        repo_id="nvidia/nemotron-3.5-asr-streaming-0.6b",
        revision="ea30d66debe3740a08b573244286791d423d6b3e",
        approx_bytes=2_368_284_501 + 54_239,
        multilingual=True,
        licence_id="openmdw-1.1",
        licence_name="OpenMDW-1.1",
        licence_url="https://openmdw.ai/license/1-1/",
        licence_sha256="a3344caadf796c084c6b90a9fa5978068fd45e3a019790bebe50489bb3c0f7b7",
        model_card_url="https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b",
    ),
)

_BY_ID: dict[str, StreamingModel] = {m.id: m for m in STREAMING_MODELS}


def get(model_id: str) -> StreamingModel | None:
    """The streaming model with this set name, or ``None``."""
    return _BY_ID.get(model_id)
