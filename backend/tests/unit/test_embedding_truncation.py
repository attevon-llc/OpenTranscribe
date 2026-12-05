"""An app-side provider must see exactly the window OpenSearch embeds (#1232, plan 2.4).

OpenSearch's catalog MiniLM truncates at 128 tokens, ``[CLS]`` and ``[SEP]`` included
(``ingest_artifacts/sizing.py``). TEI truncates at the model's own maximum and
sentence-transformers at ``max_seq_length`` (256), so without a client-side cut every chunk
longer than ~92 words embeds a different text and the 0.9999 parity check fails for most of the
corpus. These tests build a small WordPiece tokenizer with the BERT pipeline in-process, so they
need no model download.
"""

from __future__ import annotations

import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordPiece
from tokenizers.normalizers import BertNormalizer
from tokenizers.pre_tokenizers import BertPreTokenizer
from tokenizers.processors import TemplateProcessing

from app.services.embeddings.truncation import WindowTruncator
from app.services.ingest_artifacts.sizing import EMBEDDING_MAX_WORDPIECES

_WORDS = [
    "the",
    "team",
    "agreed",
    "to",
    "ship",
    "pricing",
    "update",
    "next",
    "week",
    "and",
    "budget",
    "review",
    "un",
    "##bel",
    "##iev",
    "##able",
    ",",
    ".",
]


def _bert_like_tokenizer() -> Tokenizer:
    vocab = {"[PAD]": 0, "[UNK]": 1, "[CLS]": 2, "[SEP]": 3}
    for word in _WORDS:
        vocab.setdefault(word, len(vocab))
    tokenizer = Tokenizer(WordPiece(vocab, unk_token="[UNK]", max_input_chars_per_word=100))
    tokenizer.normalizer = BertNormalizer(lowercase=True)
    tokenizer.pre_tokenizer = BertPreTokenizer()
    tokenizer.post_processor = TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 2), ("[SEP]", 3)]
    )
    return tokenizer


def _opensearch_window_ids(tokenizer: Tokenizer, text: str, window: int) -> list[int]:
    """What the deployed model embeds: the text truncated to ``window`` tokens."""
    windowed = Tokenizer.from_str(tokenizer.to_str())
    windowed.enable_truncation(max_length=window)
    return list(windowed.encode(text).ids)


def _long_text(tail: str) -> str:
    body = " ".join(["The team agreed to ship the pricing update next week."] * 30)
    return f"{body} {tail}"


@pytest.fixture
def tokenizer() -> Tokenizer:
    return _bert_like_tokenizer()


def test_long_text_becomes_its_window_prefix(tokenizer: Tokenizer) -> None:
    truncator = WindowTruncator(tokenizer, EMBEDDING_MAX_WORDPIECES)
    text = _long_text("and budget review.")

    sent = truncator.truncate(text)

    assert len(tokenizer.encode(text).ids) > EMBEDDING_MAX_WORDPIECES
    assert list(tokenizer.encode(sent).ids) == _opensearch_window_ids(
        tokenizer, text, EMBEDDING_MAX_WORDPIECES
    )


def test_texts_differing_only_past_the_window_send_the_same_input(
    tokenizer: Tokenizer,
) -> None:
    truncator = WindowTruncator(tokenizer, EMBEDDING_MAX_WORDPIECES)
    first, second = _long_text("budget review."), _long_text("pricing update.")

    assert truncator.truncate(first) == truncator.truncate(second)
    # Control: without the cut the provider input differs, so the assertion above has teeth.
    assert first != second


def test_short_text_is_sent_unchanged(tokenizer: Tokenizer) -> None:
    truncator = WindowTruncator(tokenizer, EMBEDDING_MAX_WORDPIECES)
    text = "The team agreed to ship the pricing update."

    assert truncator.truncate(text) == text


def test_a_cut_inside_a_word_re_encodes_to_the_same_pieces(tokenizer: Tokenizer) -> None:
    """Decode-then-re-encode idempotency at a mid-word boundary (plan 2.4 [verify])."""
    window = 9  # [CLS] + 7 content pieces + [SEP]: ends on "##bel"
    truncator = WindowTruncator(tokenizer, window)
    text = "the team agreed to un unbelievable review"  # cut lands inside "unbelievable"

    sent = truncator.truncate(text)

    assert sent == "the team agreed to un unbel"
    assert list(tokenizer.encode(sent).ids) == _opensearch_window_ids(tokenizer, text, window)


def test_window_smaller_than_the_special_tokens_is_refused(tokenizer: Tokenizer) -> None:
    with pytest.raises(ValueError, match="window"):
        WindowTruncator(tokenizer, 2)


def _padded_like_minilm(tokenizer: Tokenizer) -> Tokenizer:
    """The shape of all-MiniLM-L6-v2's ``tokenizer.json``: fixed padding and truncation at 128.

    ``Tokenizer.from_pretrained`` keeps both, so every encoding is 128 ids long. A truncator
    that counts those ids sees every text as over budget and cuts at a padding offset (0, 0).
    """
    padded = Tokenizer.from_str(tokenizer.to_str())
    padded.enable_padding(length=128, pad_id=0, pad_token="[PAD]")
    padded.enable_truncation(max_length=128)
    return padded


def test_a_padded_model_tokenizer_keeps_a_real_length_text_intact(tokenizer: Tokenizer) -> None:
    """#1232 E1: TEI got ``""`` for every input because the model's padding reached the cut."""
    truncator = WindowTruncator(_padded_like_minilm(tokenizer), EMBEDDING_MAX_WORDPIECES)
    text = "The team agreed to ship the pricing update next week, and budget review."

    assert truncator.truncate(text) == text


def test_a_padded_model_tokenizer_still_cuts_to_the_opensearch_window(
    tokenizer: Tokenizer,
) -> None:
    padded = _padded_like_minilm(tokenizer)
    truncator = WindowTruncator(padded, EMBEDDING_MAX_WORDPIECES)
    text = _long_text("and budget review.")

    sent = truncator.truncate(text)

    assert sent
    assert list(tokenizer.encode(sent).ids) == _opensearch_window_ids(
        tokenizer, text, EMBEDDING_MAX_WORDPIECES
    )
    # The caller's tokenizer keeps its own settings; the truncator works on a copy.
    assert padded.padding is not None
    assert padded.truncation is not None
