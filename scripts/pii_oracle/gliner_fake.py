"""A deterministic stand-in for the GLiNER model, for parity of everything around it.

The GLiNER model itself is lane RF-E4. What Presidio's ``GLiNERRecognizer`` does around the
model (the label list, the 250/50 character chunker, the overlap de-duplication, the entity
mapping and filter) and what the analyzer then does with its results (context, threshold,
``remove_duplicates`` against spaCy's and the pattern recognizers' results) is ot-pii's job, so
the oracle runs the app's own ``_build_analyzer(use_gliner=True)`` with this fake in place of
``GLiNER.from_pretrained``. ``engine/crates/ot-pii/tests/common/fake_gliner.rs`` implements the
same rules; the two must agree exactly.

Rules, over the text in code points (ASCII classes only, so both languages see the same words):

* a *word* is a maximal run of ``A-Z``/``a-z``; it is *capitalized* when it starts with ``A-Z``
  and has at least two letters;
* ``person``: every capitalized word, score ``0.3 + (len % 7) / 10`` when that reaches the
  threshold;
* ``organization``: every capitalized word of five letters or more, score 0.6;
* ``name``: two capitalized words with exactly one space between them, both together, score 0.9;
* ``PHONE_NUMBER``: every maximal run of seven or more ``0-9``, score 0.95;

each only when its label was asked for, sorted by ``(start, end, label)`` so the label order
(which is hash order in Presidio, see ``analyse_gliner`` in ``dump_patterns.py``) never shows.
"""

from __future__ import annotations

from typing import Any
from unittest import mock

SEPARATORS = (' ', '\n', '  ')
GROUP = 12
# Three capitalized words in a row give two overlapping ``name`` spans that neither contains:
# only GLiNER's chunk merge (more than half of the shorter overlaps) drops one of them, so the
# set fails if that step is skipped.
TRIPLES = ('Jo Alexandria Li', 'Bo Montgomery Ty', 'Al Kensington Ox', 'Ed Wolverhampton Yu')


def _runs(text: str, member: Any) -> list[tuple[int, int]]:
    out = []
    start = None
    for i, ch in enumerate(text + '\0'):
        if member(ch):
            if start is None:
                start = i
        elif start is not None:
            out.append((start, i))
            start = None
    return out


def _letter(ch: str) -> bool:
    return 'A' <= ch <= 'Z' or 'a' <= ch <= 'z'


def _digit(ch: str) -> bool:
    return '0' <= ch <= '9'


def predict(text: str, labels: list[str], threshold: float) -> list[dict[str, Any]]:
    """The fake's predictions, as ``GLiNER.predict_entities`` returns them."""
    wanted = set(labels)
    found: list[tuple[int, int, str, float]] = []
    words = [(s, e) for s, e in _runs(text, _letter) if e - s >= 2 and 'A' <= text[s] <= 'Z']
    for s, e in words:
        score = 0.3 + ((e - s) % 7) / 10
        if 'person' in wanted and score >= threshold:
            found.append((s, e, 'person', score))
        if 'organization' in wanted and e - s >= 5:
            found.append((s, e, 'organization', 0.6))
    for (s1, e1), (s2, e2) in zip(words, words[1:], strict=False):
        if 'name' in wanted and text[e1:s2] == ' ':
            found.append((s1, e2, 'name', 0.9))
    for s, e in _runs(text, _digit):
        if 'PHONE_NUMBER' in wanted and e - s >= 7:
            found.append((s, e, 'PHONE_NUMBER', 0.95))
    found.sort(key=lambda f: (f[0], f[1], f[2]))
    return [
        {'start': s, 'end': e, 'text': text[s:e], 'label': label, 'score': score}
        for s, e, label, score in found
    ]


class FakeGliner:
    """``GLiNER`` with only ``predict_entities``.

    It remembers every label and every ``(flat_ner, threshold, multi_label)`` it was asked with.
    """

    def __init__(self) -> None:
        """Start with no labels or options seen."""
        self.labels: set[str] = set()
        self.options: set[tuple[bool, float, bool]] = set()

    def predict_entities(
        self,
        text: str,
        labels: list[str],
        flat_ner: bool = True,
        threshold: float = 0.5,
        multi_label: bool = False,
    ) -> list[dict[str, Any]]:
        """Record the labels and options, then return the fake model's entities."""
        self.labels.update(labels)
        self.options.add((flat_ner, threshold, multi_label))
        return predict(text, labels, threshold)


def texts(sentences: list[dict[str, str]]) -> list[dict[str, str]]:
    """Build in-house texts long enough for the 250-character chunker.

    PII-300 sentences go in groups of twelve, joined by a space, a newline or two spaces in turn,
    with a sentence naming one of ``TRIPLES`` after the sixth.
    """
    out = []
    for g in range(0, len(sentences), GROUP):
        n = g // GROUP
        sep = SEPARATORS[n % len(SEPARATORS)]
        group = [s['text'] for s in sentences[g : g + GROUP]]
        group.insert(6, f'{TRIPLES[n % len(TRIPLES)]} called again.')
        out.append({'id': f'gliner-{n}', 'text': sep.join(group)})
    return out


# ``GlinerConfig::app()`` in engine/crates/ot-pii/src/gliner.rs: what the app's recognizer asks.
APP_OPTIONS = {(False, 0.30, True)}


def analyzer() -> tuple[Any, FakeGliner]:
    """The app's analyzer with GLiNER on, the model replaced by the fake (never loaded)."""
    from presidio_analyzer.predefined_recognizers import GLiNERRecognizer

    from app.services.redaction.detectors import pii_presidio

    fake = FakeGliner()

    def attach_fake(recognizer: Any) -> None:
        recognizer.gliner = fake

    # ``EntityRecognizer.__init__`` calls ``load()``, which would fetch the real model.
    with mock.patch.object(GLiNERRecognizer, 'load', attach_fake):
        built = pii_presidio._build_analyzer(use_gliner=True)
    found = [r for r in built.registry.recognizers if isinstance(r, GLiNERRecognizer)]
    if len(found) != 1 or found[0].gliner is not fake:
        raise SystemExit('the app did not register GLiNERRecognizer')
    return built, fake
