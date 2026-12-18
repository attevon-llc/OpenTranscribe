"""Parity scorers and gate helpers (issue #880): the regression gate for the v0.8.0 engine rewrite.

Three JSON schemas (``schema.py``) carry hypotheses, references and scores between the exporter,
the scorers and the gate. ASR metrics (WER, cpWER, WSER, word timing) live in ``asr_metrics.py``,
diarization metrics (DER, JER) in ``diar_metrics.py``; the CLIs are ``scripts/bench/score_asr_parity.py``
and ``scripts/bench/score_diar_parity.py``. Corpora (``make_corpora.py``) and hypothesis export feed them;
``scripts/bench/parity_gate.py`` compares the scores against ``docs/results/benchmark-corpus/parity_thresholds.json``.

Scripts import this package as ``parity`` with ``scripts/`` on ``sys.path``.

``pyannote.metrics`` is a separate, torch-free scoring distribution. ``pyannote.audio`` is gone, so
it is pinned directly in ``backend/requirements-test.txt`` (with ``meeteval``), which the venv and
the gate's test image both install; no runtime requirements file carries it.
"""
