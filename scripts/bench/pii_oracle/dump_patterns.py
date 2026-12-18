r"""Oracle for ot-pii: v0.7.0's whole Presidio analyzer, spaCy NER included (CPU).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/pii_oracle/dump_patterns.py [--sets pii300,adv,gliner,b3,b3v070,e21,nemo500]

Builds the analyzer exactly as the app did (v0.7.0's ``_build_analyzer(use_gliner=False)``,
frozen in ``v070_analyzer.py``)
and, for every 2,000-character chunk (``_MAX_CHARS``, cut as ``detect_pii`` cuts), records:

* ``tokens``: ``[idx, len, lemma, filtered]`` per spaCy token, ``filtered`` being
  ``vocab[lemma].is_stop or vocab[lemma].is_punct`` (what ``NlpArtifacts.set_keywords`` asks);
  ``keywords``: Presidio's keyword list, which the Rust side recomputes and checks;
* ``ents``: ``[label, start_char, end_char]`` of ``doc.ents``, spaCy's own labels, before
  ``SpacyNlpEngine`` maps them;
* ``results``: ``[entity, start, end, score, recognizer, score bits]`` of the **full** analyzer,
  kept to the entities the app maps (``_ENTITY_MAP``) that a ported recognizer returns, in
  Presidio's order. ``SpacyRecognizer`` is ported, so PERSON, LOCATION, ORGANIZATION and NRP
  are in; DATE_TIME is not (``_ENTITY_MAP`` drops it, and ``DateRecognizer`` shares it).

**Scope proof.** A second analyzer with every non-ported recognizer removed runs on the same NLP
artifacts; the script fails unless its output equals the filtered full output on every chunk.
Duplicate removal is per entity type and the enhancer per result, so a dropped recognizer can
only matter through an entity type it shares, and the proof would catch one that does.

The ``gliner`` set runs ``_build_analyzer(use_gliner=True)`` with ``gliner_fake.FakeGliner`` in
place of the model (the engine ports the model), over in-house texts long enough for GLiNER's
chunker; its rows also carry ``labels``, every label the fake was asked for.

With ``--gliner real`` the sets run through ``_build_analyzer(use_gliner=True)`` with the real
``knowledgator/gliner-pii-base-v1.0`` (``gliner_real.py``: pinned revision, CPU, FP32, the
supported entities sorted so the prompt is the one ot-pii builds). Each set goes to
``<work>/gliner-real/<set>.json``, whatever its tier, with ``calls``: every ``predict_entities``
call of the chunk (text, then ``[start, end, label, score, score bits]`` per span); the sha256
lines go to ``engine/crates/ot-engine-text/tests/fixtures/gliner_real.sha256``.

``summary.json`` times the app's own call, ``analyzer.analyze(text, language="en")`` (spaCy and
every recognizer), per set: the Python side of the throughput comparison.

The email check calls ``tldextract.extract``, which fetches the live Public Suffix List when it
can; it is pinned here to tldextract's bundled snapshot, the list ot-pii carries.

In-house sets (``pii300``, ``adv``, and the single-function vectors) are written with their text
to ``engine/crates/ot-pii/tests/fixtures/``. Third-party sets (``b3``, ``b3v070``, ``e21``,
``nemo500``) go to ``<work>/pii-patterns/`` and only their sha256 is committed
(``tests/fixtures/third_party.sha256``).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / 'scripts' / 'bench' / 'model_parity'))

FIXTURES = REPO / 'engine' / 'crates' / 'ot-pii' / 'tests' / 'fixtures'
PORTED = (
    'CreditCardRecognizer',
    'UsBankRecognizer',
    'UsSsnRecognizer',
    'EmailRecognizer',
    'IbanRecognizer',
    'IpRecognizer',
    'PhoneRecognizer',
    'PatternRecognizer',
    'SpacyRecognizer',
    'GLiNERRecognizer',
)
IN_HOUSE = ('pii300', 'adv', 'gliner')
REVISION_PIN = '61726e0ad791dcab3e29339bbec3ad42ded65641'
V070_HYP = Path('benchmark') / 'results' / 'v080' / 'baseline3' / 'v070-app' / 'hyp'


def _bootstrap() -> None:
    import oracle_common as oc

    oc.bootstrap_app()
    import tldextract

    snapshot_only = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
    vars(tldextract)['extract'] = snapshot_only  # the email recognizer calls tldextract.extract


def _v070_turns() -> list[dict[str, str]]:
    """Speaker turns of the v0.7.0 app's baseline-3 transcripts (words joined per speaker run)."""
    from parity_common import main_checkout

    hyp = main_checkout() / V070_HYP
    if not hyp.is_dir():
        raise SystemExit(f'{hyp} missing: the v0.7.0 baseline-3 run has not been recorded')
    units = []
    for path in sorted(hyp.glob('*.json')):
        doc = json.loads(path.read_text(encoding='utf-8'))
        run: list[str] = []
        speaker = None
        turn = 0
        for word in doc['words'] + [{'w': '', 'speaker': None}]:
            if word['speaker'] != speaker and run:
                units.append({'id': f'b3v070-{path.stem}#{turn}', 'text': ''.join(run).strip()})
                turn += 1
                run = []
            speaker = word['speaker']
            run.append(word['w'])
    return units


def set_units(name: str) -> list[dict[str, str]]:
    """Return the text units of the named input set."""
    import adversarial

    if name == 'adv':
        return cast(list[dict[str, str]], adversarial.texts())
    if name == 'b3v070':
        return _v070_turns()
    import oracle_pii_units as units

    if name == 'gliner':
        import gliner_fake

        return cast(list[dict[str, str]], gliner_fake.texts(units.set_units('pii300')[1]))

    return cast(list[dict[str, str]], units.set_units(name)[1])


def chunks(units: list[dict[str, str]], size: int) -> list[dict[str, Any]]:
    """Cut ``units`` into chunks of ``size`` characters."""
    import oracle_common as oc

    return cast(list[dict[str, Any]], oc.chunked(units, size))


def _row(result: Any) -> list[Any]:
    """Return ``[entity, start, end, score, recognizer, score bits]`` for one result.

    The IEEE bits make the score comparison independent of any JSON float parser.
    """
    meta = result.recognition_metadata or {}
    score = float(result.score)
    bits = struct.pack('>d', score).hex()
    return [result.entity_type, result.start, result.end, score, meta.get('recognizer_name'), bits]


def _tokens(nlp: Any, artifacts: Any) -> list[list[Any]]:
    vocab = nlp.vocab
    return [
        [t.idx, len(t), lemma, bool(vocab[lemma].is_stop or vocab[lemma].is_punct)]
        for t, lemma in zip(artifacts.tokens, artifacts.lemmas, strict=True)
    ]


def _ents(artifacts: Any) -> list[list[Any]]:
    return [[e.label_, e.start_char, e.end_char] for e in artifacts.tokens.ents]


def _ported(build: Any) -> tuple[Any, set[str]]:
    """``build()`` with every non-ported recognizer removed, and the entities to keep."""
    import v070_analyzer

    ported = build()
    for rec in list(ported.registry.recognizers):
        if rec.name not in PORTED:
            ported.registry.remove_recognizer(rec.name)
    returned = {e for r in ported.registry.recognizers for e in r.supported_entities}
    return ported, returned & set(v070_analyzer.ENTITY_MAP)


def _chunk_row(
    full: Any,
    ported: Any,
    kept_entities: set[str],
    chunk: dict[str, Any],
    extra: Callable[[], dict[str, Any]] = dict,
    entities: list[str] | None = None,
) -> dict[str, Any]:
    """Build one chunk's record.

    It holds the full analyzer's kept rows, checked against the ported-only analyzer on the same
    NLP artifacts (the scope proof); ``extra()`` adds fields read after the analysis, before
    ``results``. ``entities`` is what the ported analyzer is asked for: the real GLiNER's prompt
    lists every entity the analyzer supports, so the scope proof must ask the ported analyzer for
    the full analyzer's entities, or GLiNER would see another prompt.
    """
    artifacts = full.nlp_engine.process_text(chunk['text'], 'en')
    got = [
        _row(r) for r in full.analyze(text=chunk['text'], language='en', nlp_artifacts=artifacts)
    ]
    got = [r for r in got if r[0] in kept_entities]
    alone = ported.analyze(
        text=chunk['text'], language='en', nlp_artifacts=artifacts, entities=entities
    )
    if [r for r in map(_row, alone) if r[0] in kept_entities] != got:
        raise SystemExit(f'scope proof failed on {chunk["id"]}')
    return {
        'id': chunk['id'],
        'text': chunk['text'],
        'tokens': _tokens(full.nlp_engine.nlp['en'], artifacts),
        'keywords': list(artifacts.keywords),
        'ents': _ents(artifacts),
        **extra(),
        'results': got,
    }


def analyse(names: list[str]) -> dict[str, Any]:
    """Analyse the named input sets with the full and the ported-only analyzers."""
    import v070_analyzer

    def plain() -> Any:
        return v070_analyzer.build_analyzer(use_gliner=False)

    full = plain()
    ported, kept_entities = _ported(plain)
    spacy_nlp = full.nlp_engine.nlp['en']
    mapping = full.nlp_engine.ner_model_configuration.model_to_presidio_entity_mapping
    labels = spacy_nlp.get_pipe('ner').labels
    scope = {
        'ported': [r.name for r in ported.registry.recognizers],
        'kept_entities': sorted(kept_entities),
        'spacy_labels_to_kept': {
            label: mapping[label] for label in labels if mapping.get(label) in kept_entities
        },
    }
    out: dict[str, Any] = {'scope': scope, 'sets': {}, 'timing': {}}
    for name in names:
        if name == 'gliner':
            out['sets'][name], out['timing'][name] = analyse_gliner()
            continue
        rows = []
        app_seconds = 0.0
        for chunk in chunks(set_units(name), v070_analyzer.MAX_CHARS):
            started = time.perf_counter()
            full.analyze(text=chunk['text'], language='en')
            app_seconds += time.perf_counter() - started
            rows.append(_chunk_row(full, ported, kept_entities, chunk))
        out['sets'][name] = rows
        out['timing'][name] = {
            'chunks': len(rows),
            'chars': sum(len(r['text']) for r in rows),
            'seconds_app_analyze': round(app_seconds, 4),
        }
    return out


def analyse_gliner() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The ``gliner`` set: the app's analyzer with GLiNER on, the fake model in its place.

    ``GLiNERRecognizer`` asks the model for its mapping's labels plus every entity the analyzer
    supports that the mapping does not name, in ``AnalyzerEngine.get_supported_entities`` order,
    which is ``list(set(...))``: string-hash order, different in every process. The fake's output
    does not depend on that order; the real model's may.
    """
    import gliner_fake
    import v070_analyzer

    full, fake = gliner_fake.analyzer()
    ported, kept_entities = _ported(lambda: gliner_fake.analyzer()[0])
    rows = []
    for chunk in chunks(set_units('gliner'), v070_analyzer.MAX_CHARS):
        fake.labels.clear()
        rows.append(
            _chunk_row(full, ported, kept_entities, chunk, lambda: {'labels': sorted(fake.labels)})
        )
    if fake.options != gliner_fake.APP_OPTIONS:
        raise SystemExit(f'GLiNER was called with {fake.options}, not {gliner_fake.APP_OPTIONS}')
    timing = {'chunks': len(rows), 'chars': sum(len(r['text']) for r in rows)}
    return rows, timing


def analyse_real(names: list[str]) -> dict[str, Any]:
    """Every set in ``names`` through the app's analyzer with the real GLiNER (module docs)."""
    import gliner_real
    import v070_analyzer

    model = gliner_real.load()
    out: dict[str, Any] = {'sets': {}, 'timing': {}}
    with gliner_real.sorted_entities():
        full = gliner_real.analyzer(model)
        ported, kept_entities = _ported(lambda: gliner_real.analyzer(model))
        supported = full.get_supported_entities('en')
        for name in names:
            rows = []
            app_seconds = 0.0
            for chunk in chunks(set_units(name), v070_analyzer.MAX_CHARS):
                first = len(model.calls)
                started = time.perf_counter()
                full.analyze(text=chunk['text'], language='en')
                app_seconds += time.perf_counter() - started
                calls = model.calls[first:]

                def recorded(calls: list[list[Any]] = calls) -> dict[str, Any]:
                    return {'calls': calls}

                rows.append(_chunk_row(full, ported, kept_entities, chunk, recorded, supported))
            out['sets'][name] = rows
            out['timing'][name] = {
                'chunks': len(rows),
                'chars': sum(len(r['text']) for r in rows),
                'model_calls': sum(len(r['calls']) for r in rows),
                'seconds_app_analyze': round(app_seconds, 4),
            }
    if model.options != gliner_real.APP_OPTIONS:
        raise SystemExit(f'GLiNER was called with {model.options}, not {gliner_real.APP_OPTIONS}')
    out['labels'] = model.labels
    return out


def validators() -> dict[str, Any]:
    """Run each predefined validator over the adversarial inputs and record the outcomes."""
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer,
        EmailRecognizer,
        IbanRecognizer,
        UsSsnRecognizer,
    )

    def outcome(fn: Any, value: str) -> Any:
        try:
            return fn(value)
        except ValueError:
            return 'ValueError'

    def ip_ok(value: str) -> bool:
        try:
            ipaddress.ip_interface(value)
        except ValueError:
            return False
        return True

    import adversarial

    cc, ib, ss, em = CreditCardRecognizer(), IbanRecognizer(), UsSsnRecognizer(), EmailRecognizer()
    inputs = adversarial.validator_inputs()
    return {
        'luhn': [[v, outcome(cc.validate_result, v)] for v in inputs['luhn']],
        'iban': [[v, outcome(ib.validate_result, v)] for v in inputs['iban']],
        'ssn_invalid': [[v, ss.invalidate_result(v)] for v in inputs['ssn']],
        'ip_interface': [[v, ip_ok(v)] for v in inputs['ip']],
        'email': [[v, em.validate_result(v)] for v in inputs['email']],
    }


def phones() -> list[dict[str, Any]]:
    """Parse the adversarial phone inputs with phonenumbers in each region and record the results."""
    import adversarial
    import phonenumbers

    regions = ('US', 'GB', 'DE', 'FR', 'IL', 'IN', 'CA', 'BR')
    out = []
    for text in adversarial.phone_inputs():
        out.append(
            {
                'text': text,
                'matches': {
                    region: [
                        [m.start, m.end]
                        for m in phonenumbers.PhoneNumberMatcher(text, region, leniency=1)
                    ]
                    for region in regions
                },
            }
        )
    return out


def _write(path: Path, data: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = (json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    path.write_bytes(blob)
    return hashlib.sha256(blob).hexdigest()


def main() -> int:
    """Dump the pattern-recognizer, validator and phone oracle outputs."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    parser.add_argument('--sets', default='pii300,adv,gliner,b3,b3v070,e21,nemo500')
    parser.add_argument('--work', type=Path, default=None, help='third-party output directory')
    parser.add_argument(
        '--gliner',
        choices=('fake', 'real'),
        default='fake',
        help='real: every set through the analyzer with the real GLiNER model (module docs)',
    )
    parser.add_argument('--threads', type=int, default=4, help='torch CPU threads (shared host)')
    args = parser.parse_args()
    os.environ.setdefault('CUDA_VISIBLE_DEVICES', '')
    _bootstrap()
    import oracle_common as oc

    work = args.work or (oc.work_dir() / 'pii-patterns')
    names = [s for s in args.sets.split(',') if s]
    if args.gliner == 'real':
        return main_real(names, oc.work_dir() / 'gliner-real', args.threads)
    result = analyse(names)
    summary = {'scope': result['scope'], 'timing': result['timing'], 'versions': oc.versions()}
    manifest = []
    for name, rows in result['sets'].items():
        if name in IN_HOUSE:
            _write(FIXTURES / f'golden_{name}.json', rows)
        else:
            digest = _write(work / f'{name}.json', rows)
            manifest.append(f'{digest}  {name}.json')
    if manifest:
        (FIXTURES / 'third_party.sha256').write_text('\n'.join(sorted(manifest)) + '\n')
    _write(FIXTURES / 'validators.json', validators())
    _write(FIXTURES / 'phone.json', phones())
    _write(work / 'summary.json', summary)
    print(json.dumps(summary, indent=1))
    return 0


def main_real(names: list[str], work: Path, threads: int) -> int:
    """``--gliner real``: the sets, their manifest and the timing summary."""
    import oracle_common as oc

    oc.set_threads(threads)
    result = analyse_real([n for n in names if n != 'gliner'])
    lines = [f'{_write(work / f"{n}.json", rows)}  {n}.json' for n, rows in result['sets'].items()]
    manifest = REPO / 'engine/crates/ot-engine-text/tests/fixtures/gliner_real.sha256'
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('\n'.join(sorted(lines)) + '\n')
    summary = {
        'labels': result['labels'],
        'timing': result['timing'],
        'model': {'repo': 'knowledgator/gliner-pii-base-v1.0', 'revision': REVISION_PIN},
        'versions': oc.versions(),
    }
    _write(work / 'summary.json', summary)
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
