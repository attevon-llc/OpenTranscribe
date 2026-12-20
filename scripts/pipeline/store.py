"""The scheduler's result store backed by ``cache.py``: content keys, PASS records, reuse.

An adapter only: the key is ``cache.compute_key`` (the Bazel action-cache model,
https://bazel.build/remote/caching) and the records are ``cache.Store``; nothing here hashes.
A leg gets no key, and so is neither reused nor recorded, in ``check`` mode, on a dirty tree,
for a hook group, when it is ``cacheable = false`` or ``inputs = "none"``, and for
``inputs = "S"`` until the release build has written the image ids of
``.release/<version>/legs.tsv``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import override

from . import cache, runner
from .model import Leg
from .scheduler import ResultStore

LOG = logging.getLogger('ot-pipeline')
#: ``legs.toml`` inputs class -> ``cache.compute_key`` level (S is L1 plus the image ids).
_LEVEL = {'L1': 'L1', 'L2': 'L2', 'S': 'L1'}


class CacheStore(ResultStore):
    """Looks up and records leg verdicts in the content-keyed result store."""

    def __init__(
        self,
        repo: Path,
        store: cache.Store,
        *,
        mode: str,
        run_dir: Path,
        version: str,
        reuse: bool = True,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        """Key legs of ``repo`` for a ``mode`` run writing ``run_dir``; ``reuse=False`` never looks up."""
        self.repo = repo
        self.store = store
        self.mode = mode
        self.run_dir = run_dir
        self.version = version
        self.reuse = reuse
        self.environ = environ
        self._trees: dict[str, tuple[str, str]] = {}

    def _images(self, leg: Leg) -> str | None:
        legs_tsv = self.repo / '.release' / self.version / 'legs.tsv'
        try:
            return cache.images_of(legs_tsv)
        except (OSError, ValueError) as exc:
            LOG.info('leg %s: no key, the built images are unknown (%s)', leg.id, exc)
            return None

    @override
    def key(self, leg: Leg, command: str) -> str | None:
        """The leg's content key, or None when no key may describe what it runs."""
        if self.mode == 'check' or leg.group or not leg.cacheable or leg.inputs not in _LEVEL:
            return None
        extra = ''
        if leg.inputs == 'S':
            images = self._images(leg)
            if images is None:
                return None
            extra = images
        try:
            k = cache.compute_key(
                self.repo,
                leg.id,
                command,
                level=_LEVEL[leg.inputs],
                globs=leg.input_globs,
                env_classes=[] if leg.env_class == 'none' else [leg.env_class],
                extra=extra,
                store=self.store,
                environ=self.environ,
            )
        except cache.DirtyTreeError:
            return None
        self._trees[k.key] = (k.tree, leg.id)
        return k.key

    @override
    def lookup(self, key: str) -> str | None:
        """The run dir of an earlier PASS of ``key``; always None without reuse."""
        if not self.reuse:
            return None
        rec = self.store.lookup(key)
        return (str(rec.get('run_dir', '')) or None) if rec else None

    @override
    def record(self, key: str, result: runner.LegResult) -> None:
        """Record a PASS of ``key`` when the tree is still the one the key was computed on."""
        tree, leg_id = self._trees[key]
        try:
            cache.record_pass(
                self.repo,
                self.store,
                key=key,
                tree=tree,
                leg=leg_id,
                verdict=str(result.verdict),
                run_dir=str(self.run_dir),
                log=str(self.run_dir / f'{leg_id}.log'),
                wall_s=result.wall_s,
            )
        except cache.DirtyTreeError as exc:
            # The PASS proved some other tree than the key's: it is not recorded, never reused.
            LOG.warning('leg %s: PASS not recorded: %s', leg_id, exc)
