"""Parity scorers and gate helpers (issue #880): the regression gate for the v0.8.0 engine rewrite.

Three JSON schemas (``schema.py``) carry hypotheses, references and scores between the exporter,
the scorers and the gate. ASR metrics (WER, cpWER, WSER, word timing) live in ``asr_metrics.py``,
diarization metrics (DER, JER) in ``diar_metrics.py``; the CLIs are ``scripts/score_asr_parity.py``
and ``scripts/score_diar_parity.py``. Corpora (``make_corpora.py``) and hypothesis export feed them;
``scripts/parity_gate.py`` compares the scores against ``docs/benchmark-corpus/parity_thresholds.json``.

Scripts import this package as ``parity`` with ``scripts/`` on ``sys.path``.

NOTE for #572: ``pyannote.metrics`` is a separate, torch-free distribution but today it is only
installed as a dependency of ``pyannote.audio``. When #572 removes ``pyannote.audio`` it must move
to ``requirements-dev.txt`` explicitly, or these scorers (and the diarization gate) stop importing.
"""
