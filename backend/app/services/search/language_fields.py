"""The bounded set of languages that get their own analyzed chunk field (#1076 SQ-M / SQ-L).

One language per field: ``content_<lang>`` is filled only for documents whose ``language`` is
that language, so no document is analysed by an analyzer for a language it is not written in
(Elastic's multilingual guide, https://www.elastic.co/guide/en/elasticsearch/guide/current/one-lang-fields.html).
The analyzers are OpenSearch's built-in language analyzers, which need no plugin
(https://docs.opensearch.org/latest/analyzers/language-analyzers/index/); Chinese, Japanese and
Korean share the built-in ``cjk`` bigram analyzer.

This module is the ONE definition. The index mapping, the ``chunk_derived_fields_v1`` pipeline
script (``derived_fields.py``) and, in SQ-L, the query-side field selection all read it, so the
set cannot differ between what is mapped, what is written and what is queried.
"""

from __future__ import annotations

from typing import Any

#: The UI's 12 locales minus ``en``, which ``content`` itself serves.
SEARCH_LANGUAGE_FIELDS: tuple[str, ...] = (
    "ar",
    "de",
    "es",
    "fr",
    "it",
    "ja",
    "ko",
    "nl",
    "pt",
    "ru",
    "zh",
)

#: Built-in OpenSearch analyzer per language code.
LANGUAGE_ANALYZERS: dict[str, str] = {
    "ar": "arabic",
    "de": "german",
    "es": "spanish",
    "fr": "french",
    "it": "italian",
    "ja": "cjk",
    "ko": "cjk",
    "nl": "dutch",
    "pt": "portuguese",
    "ru": "russian",
    "zh": "cjk",
}


def content_field(language: str) -> str:
    """The field name that holds the text of documents written in ``language``."""
    return f"content_{language}"


def language_field_properties() -> dict[str, dict[str, Any]]:
    """The mapping fragment: one analyzed ``text`` field per language of the bounded set."""
    return {
        content_field(lang): {"type": "text", "analyzer": LANGUAGE_ANALYZERS[lang]}
        for lang in SEARCH_LANGUAGE_FIELDS
    }
