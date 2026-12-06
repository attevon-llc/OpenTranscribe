"""Summary masking detects through the engine at the interactive class and fails closed.

It used to refuse a request-thread model build (``no_model_load``) and let a worker opt in to
one (``allow_model_load``). With the models in the engine there is nothing to build here: the
same call masks when the engine serves PII and raises ``SummaryMaskingUnavailableError`` when
it does not, on any thread.
"""

from __future__ import annotations

import pytest

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from app.engine_client._gen import engine_pb2 as pb
from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
from app.services.redaction.summary_redaction import mask_summary
from app.services.redaction.summary_redaction import mask_summary_leaf
from tests.fixtures.fake_text_engine import install_no_engine


def _cfg():
    return EffectiveRedactionConfig(
        enabled=True,
        enabled_categories={"pii"},
        pii_entities=set(redaction_defaults.REDACTION_PII_ENTITIES),
    )


def test_summary_masking_fails_closed_without_an_engine(monkeypatch):
    install_no_engine(monkeypatch)
    with pytest.raises(SummaryMaskingUnavailableError):
        mask_summary_leaf("call 555-867-5309", _cfg())
    with pytest.raises(SummaryMaskingUnavailableError):
        mask_summary({"overview": "call 555-867-5309"}, _cfg())


def test_summary_masking_masks_each_leaf_through_the_engine(fake_text_engine):
    masked = mask_summary(
        {"overview": "call 555-867-5309", "points": ["Talia Yarrow agreed"]}, _cfg()
    )

    assert masked == {"overview": "call [PHONE]", "points": ["[NAME] agreed"]}
    assert fake_text_engine.pii_texts == ["call 555-867-5309", "Talia Yarrow agreed"]
    assert len(fake_text_engine.pii_requests) == 2, "one call per leaf, never batched"
    assert {r.priority for r, _ in fake_text_engine.pii_requests} == {pb.PRIORITY_INTERACTIVE}
