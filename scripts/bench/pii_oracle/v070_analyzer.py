"""v0.7.0's PII analyzer, frozen: the oracle the engine's Presidio port is measured against.

Until v0.8.0 the app built this analyzer in ``backend/app/services/redaction/detectors/
pii_presidio.py`` (``_build_analyzer``). The app now calls the engine (``Text.DetectPii``)
and no longer imports Presidio, so the definition the parity oracles reproduce lives here,
copied from that file at its last revision (git: ``release/v0.8.0`` before RF-R1), with only
the GPU device choice dropped (the oracles run on the CPU). Do not "improve" it: it is a
measurement target, and every change to it changes what parity means.

Needs ``presidio-analyzer`` 2.2.366, ``en_core_web_sm`` 3.8.0 and, for GLiNER, ``gliner``
0.2.30 in the interpreter that runs the oracle (the pinned v0.7.0 image, scripts/bench/run-in-v070.sh;
the app's requirements no longer carry them).
"""

from __future__ import annotations

from typing import Any

#: Characters per ``analyze()`` call: the app analysed a segment in pieces of this size.
MAX_CHARS = 2000

#: The GLiNER model ``pii_use_gliner`` named.
GLINER_MODEL = 'knowledgator/gliner-pii-base-v1.0'

#: Presidio entity type -> the app's entity label (``pii_engine._ENTITY_MAP``, unchanged).
ENTITY_MAP = {
    'PERSON': 'NAME',
    'EMAIL_ADDRESS': 'EMAIL',
    'PHONE_NUMBER': 'PHONE',
    'US_SSN': 'SSN',
    'CREDIT_CARD': 'CREDIT_CARD',
    'IBAN_CODE': 'IBAN',
    'IP_ADDRESS': 'IP_ADDRESS',
    'US_BANK_NUMBER': 'BANK_ACCOUNT',
    'LOCATION': 'LOCATION',
    'GPE': 'LOCATION',
    'ADDRESS': 'ADDRESS',
    'ORGANIZATION': 'ORGANIZATION',
    'ORG': 'ORGANIZATION',
    'NRP': 'NAME',
}


def build_analyzer(use_gliner: bool) -> Any:
    """Build the Presidio ``AnalyzerEngine`` exactly as v0.7.0 did (CPU).

    Args:
        use_gliner: Register ``GLiNERRecognizer`` with the app's mapping and options.

    Returns:
        The analyzer.
    """
    from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp_conf = {
        'nlp_engine_name': 'spacy',
        'models': [{'lang_code': 'en', 'model_name': 'en_core_web_sm'}],
    }
    nlp_engine = NlpEngineProvider(nlp_configuration=nlp_conf).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=['en'])

    ssn = PatternRecognizer(
        supported_entity='US_SSN',
        patterns=[
            Pattern(name='ssn-dashed', regex=r'\b\d{3}-\d{2}-\d{4}\b', score=0.85),
            Pattern(name='ssn-spaced', regex=r'\b\d{3} \d{2} \d{4}\b', score=0.6),
        ],
        context=['ssn', 'social security', 'social security number'],
    )
    analyzer.registry.add_recognizer(ssn)

    if not use_gliner:
        return analyzer
    from presidio_analyzer.predefined_recognizers import GLiNERRecognizer

    gliner = GLiNERRecognizer(
        model_name=GLINER_MODEL,
        entity_mapping={
            'person': 'PERSON',
            'name': 'PERSON',
            'organization': 'ORGANIZATION',
            'address': 'ADDRESS',
            'location': 'LOCATION',
        },
        flat_ner=False,
        multi_label=True,
        map_location='cpu',
    )
    analyzer.registry.add_recognizer(gliner)
    return analyzer
