"""One cell of the clustering swap: stored chunk embeddings, put through one clustering.

A *cell* pairs embeddings (a ``chunk`` key set of the bank, from any producer) with a clustering:

* ``pyannote``: the PyAnnote fork's own ``VBxClustering`` (``pyannote/audio/pipelines/clustering.py``,
  ``__call__`` lines 939-1050 of ``pyannote_audio-4.0.5.dev18``) on the CPU, with community-1's
  PLDA and parameters (``config.yaml``: threshold 0.6, Fa 0.07, Fb 0.8). Its two AHC primitives can
  be swapped for the variants of plan rows W-4 and W-5 (:mod:`speaker_bank.centroid_ahc`); every
  other step is the fork's code.
* ``rust``: the engine's speakrs clustering, run by the ``diar_bank cluster`` example
  on the same stored file.

Both return ``hard_clusters [chunks, 3]``; :func:`turns_from_clusters` turns them into speaker
turns with the fork's own reconstruction so a cell can be scored for DER like any other system.
"""

from __future__ import annotations

import contextlib
import subprocess
import types
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np

from speaker_bank import store
from speaker_bank.centroid_ahc import DTYPES, RULES, centroid_linkage, flat_cut
from speaker_bank.errors import BankError

THRESHOLD, FA, FB = 0.6, 0.07, 0.8  # community-1 config.yaml, params.clustering
CHUNK_S = 10.0
# segmentation-3.0 receptive field (frame duration and step, seconds)
FRAME_DURATION_S, FRAME_STEP_S = 0.0619375, 0.016875
INACTIVE = -2  # what SpeakerDiarization.apply writes for a speaker silent in a chunk
RUST_TIMEOUT_S = 3600
DEFAULT_RUST_COMMAND = (
    'cargo run -q --release -p ot-engine-diar --features cpu --example diar_bank -- cluster'
)


@dataclass(frozen=True, slots=True)
class CellSpec:
    """``engine[:rule[:dtype]]``, e.g. ``pyannote``, ``pyannote:root-height``, ``pyannote:scipy:f32``."""

    engine: str
    rule: str = 'scipy'
    dtype: str = 'f64'

    @property
    def label(self) -> str:
        """Return the short cell name, omitting the default rule and dtype."""
        if self.engine == 'rust':
            return 'rust'
        return self.engine if (self.rule, self.dtype) == ('scipy', 'f64') else str(self)

    def __str__(self) -> str:
        """Return the ``engine:rule:dtype`` form that ``parse_cell`` accepts."""
        return f'{self.engine}:{self.rule}:{self.dtype}'


def parse_cell(text: str) -> CellSpec:
    """Parse ``engine[:rule[:dtype]]`` into a validated ``CellSpec``."""
    engine, *rest = text.split(':')
    if engine not in ('pyannote', 'rust') or len(rest) > 2:
        raise BankError(f'bad cell {text!r}: expected pyannote[:rule[:dtype]] or rust')
    if engine == 'rust' and rest:
        raise BankError('the rust cell takes no rule or dtype: it runs speakrs as built')
    rule = rest[0] if rest else 'scipy'
    dtype = rest[1] if len(rest) > 1 else 'f64'
    if rule not in RULES or dtype not in DTYPES:
        raise BankError(f'bad cell {text!r}: rule one of {RULES}, dtype one of {tuple(DTYPES)}')
    return CellSpec(engine, rule, dtype)


@dataclass(slots=True)
class Artifacts:
    """The stored stage arrays of one recording's ``chunk`` key (``path`` is the bank file)."""

    path: Path
    embeddings: np.ndarray
    segmentation: np.ndarray
    chunk_start_s: np.ndarray
    stored: dict[str, np.ndarray]

    @property
    def active(self) -> np.ndarray:
        """``[chunks, speakers]``: the local speaker is on in at least one frame of the chunk."""
        return np.asarray(self.segmentation.sum(axis=1) > 0)

    @property
    def step_s(self) -> float:
        """Return the median spacing between chunk starts in seconds, or 1.0 for a single chunk."""
        return float(np.median(np.diff(self.chunk_start_s))) if len(self.chunk_start_s) > 1 else 1.0


def load_artifacts(layout: store.Layout, key_id: str, dataset: str, recording_id: str) -> Artifacts:
    """Load the stored embeddings, segmentation and chunk times of one recording."""
    path = layout.recording_file(key_id, dataset, recording_id, 'safetensors')
    if not path.is_file():
        raise BankError(f'{path} is missing: key {key_id} has no {dataset}/{recording_id}')
    tensors, _ = store.read_tensors(path)
    for name in ('embeddings', 'segmentation_u8', 'chunk_start_s'):
        if name not in tensors:
            raise BankError(f'{path}: not a chunk key set, tensor {name!r} is missing')
    stored = {k: v for k, v in tensors.items() if k not in ('embeddings', 'segmentation_u8')}
    return Artifacts(
        path, tensors['embeddings'], tensors['segmentation_u8'], tensors['chunk_start_s'], stored
    )


@dataclass(slots=True)
class CellOutput:
    """The clustering a cell produced: hard cluster ids and, where available, the AHC labels."""

    hard_clusters: np.ndarray
    ahc: np.ndarray | None = None


def _plda_files(plda_dir: Path) -> tuple[Path, Path]:
    transform, plda = plda_dir / 'xvec_transform.npz', plda_dir / 'plda.npz'
    for path in (transform, plda):
        if not path.is_file():
            raise BankError(f'{path} is missing: pass --plda-dir (community-1 snapshot plda/)')
    return transform, plda


@contextlib.contextmanager
def _ahc_primitives(
    module: Any, rule: str, dtype: str, seen: dict[str, np.ndarray]
) -> Iterator[None]:
    """Swap the fork's ``linkage`` and ``fcluster`` names for the W-4/W-5 variants, then restore.

    ``VBxClustering.__call__`` reads both as module globals, so replacing them is the only change
    to a run that otherwise executes the fork's code unmodified. ``fcluster`` records the labels
    it returns so the caller can compare the AHC stage itself.
    """
    real_linkage, real_fcluster = module.linkage, module.fcluster

    def linkage(condensed: np.ndarray, method: str = 'single') -> np.ndarray:
        if method != 'centroid':
            raise BankError(f'the fork asked for linkage {method!r}, expected centroid')
        if dtype == 'f64' and rule == 'scipy':
            return np.asarray(real_linkage(condensed, method=method))
        return np.asarray(centroid_linkage(condensed, DTYPES[dtype]))

    def fcluster(dendrogram: np.ndarray, t: float, criterion: str = 'distance') -> np.ndarray:
        if criterion != 'distance':
            raise BankError(f'the fork asked for criterion {criterion!r}, expected distance')
        labels = flat_cut(dendrogram, t, rule)
        seen['ahc'] = labels
        return np.asarray(labels + 1)

    module.linkage, module.fcluster = linkage, fcluster
    try:
        yield
    finally:
        module.linkage, module.fcluster = real_linkage, real_fcluster


def _sliding_segmentation(art: Artifacts) -> Any:
    from pyannote.core import SlidingWindow, SlidingWindowFeature

    window = SlidingWindow(start=float(art.chunk_start_s[0]), duration=CHUNK_S, step=art.step_s)
    return SlidingWindowFeature(art.segmentation.astype(np.float32), window)


def python_cell(art: Artifacts, spec: CellSpec, plda_dir: Path) -> CellOutput:
    """Cluster the stored embeddings with the fork's ``VBxClustering`` (CPU only)."""
    import pyannote.audio.pipelines.clustering as fork
    from pyannote.audio.core.plda import PLDA
    from pyannote.audio.pipelines.utils.diarization import set_num_speakers

    transform, plda = _plda_files(plda_dir)
    clustering = fork.VBxClustering(PLDA(transform, plda))
    clustering.instantiate({'threshold': THRESHOLD, 'Fa': FA, 'Fb': FB})
    # No speaker count is ever given; the fork's pipeline turns "none" into (1, inf) with
    # set_num_speakers before it calls the clustering, and VBxClustering compares against them.
    num_clusters, min_clusters, max_clusters = set_num_speakers()
    seen: dict[str, np.ndarray] = {}
    with _ahc_primitives(fork, spec.rule, spec.dtype, seen):
        hard, _, _ = clustering(
            art.embeddings,
            segmentations=_sliding_segmentation(art),
            num_clusters=num_clusters,
            min_clusters=min_clusters,
            max_clusters=max_clusters,
        )
    hard = np.asarray(hard, dtype=np.int32)
    hard[~art.active] = INACTIVE
    return CellOutput(hard, seen.get('ahc'))


def rust_cell(art: Artifacts, command: str, work_dir: Path) -> CellOutput:
    """Run ``<command> --artifacts <bank file> --out <file>`` and read ``hard_clusters`` back.

    The command is the ``diar_bank cluster`` example; the bank's own safetensors file
    is its input, so Rust reads exactly the bytes Python reads.
    """
    out = work_dir / f'{art.path.stem}.rust.safetensors'
    argv = [*command.split(), '--artifacts', str(art.path), '--out', str(out)]
    try:
        subprocess.run(argv, check=True, timeout=RUST_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BankError(f'rust clustering failed: {" ".join(argv)}: {exc}') from exc
    tensors, _ = store.read_tensors(out)
    if 'hard_clusters' not in tensors:
        raise BankError(f'{out}: the rust cluster command wrote no hard_clusters tensor')
    hard = tensors['hard_clusters'].astype(np.int32)
    if hard.shape != art.active.shape:
        raise BankError(f'{out}: hard_clusters {hard.shape}, expected {art.active.shape}')
    hard[~art.active] = INACTIVE
    return CellOutput(hard)


def run_cell(
    art: Artifacts, spec: CellSpec, plda_dir: Path, rust_command: str, work_dir: Path
) -> CellOutput:
    """Run the cell ``spec`` over ``art`` with the Rust engine or the PyAnnote path."""
    if spec.engine == 'rust':
        return rust_cell(art, rust_command, work_dir)
    return python_cell(art, spec, plda_dir)


def turns_from_clusters(
    art: Artifacts, hard_clusters: np.ndarray
) -> list[tuple[float, float, str]]:
    """Exclusive speaker turns, rebuilt the way ``SpeakerDiarization.apply`` rebuilds them.

    Runs the fork's own ``speaker_count``, ``reconstruct`` and ``to_annotation`` over the stored
    binarised segmentation (powerset: ``segmentation_u8`` is already binary), capping the count at
    one speaker per frame as the app's exclusive diarization does.
    """
    from pyannote.audio.pipelines.speaker_diarization import SpeakerDiarization
    from pyannote.audio.pipelines.utils.diarization import SpeakerDiarizationMixin as Mixin
    from pyannote.core import SlidingWindow

    segmentation = _sliding_segmentation(art)
    frames = SlidingWindow(start=0.0, duration=FRAME_DURATION_S, step=FRAME_STEP_S)
    count = Mixin.speaker_count(segmentation, frames, warm_up=(0.0, 0.0))
    count.data = np.minimum(count.data, 1).astype(np.int8)
    clusters = hard_clusters.copy()
    clusters[~art.active] = INACTIVE
    stand_in = types.SimpleNamespace(to_diarization=Mixin.to_diarization)
    reconstruct = cast(Any, SpeakerDiarization.reconstruct)
    discrete = reconstruct(stand_in, segmentation, clusters, count)
    annotation = Mixin.to_annotation(discrete, min_duration_on=0.0, min_duration_off=0.0)
    return [
        (float(seg.start), float(seg.end), f'SPEAKER_{int(label):02d}')
        for seg, _, label in annotation.itertracks(yield_label=True)
    ]
