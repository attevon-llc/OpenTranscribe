"""A restricted (non-commercial) model downloads only after its licence id is echoed back (D4)."""

from __future__ import annotations

import pytest

from app.core import local_asr_catalog as catalog
from app.core.exceptions import InvalidInputError
from app.services.local_models import licence_acknowledgement as ack

CRISPER = "nyrahealth/faster_CrisperWhisper"


def _model(model_id: str) -> catalog.LocalAsrModel:
    found = catalog.get(model_id)
    assert found is not None
    return found


@pytest.mark.parametrize("sent", [None, "", "MIT", "cc-by-nc-4.0"])
def test_a_restricted_model_without_the_matching_licence_id_is_a_400(sent):
    with pytest.raises(InvalidInputError) as err:
        ack.require_acknowledged(_model(CRISPER), sent)
    assert err.value.status_code == 400
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "licence_not_acknowledged"


def test_the_exact_licence_id_lets_it_through():
    entry = _model(CRISPER)
    assert ack.require_acknowledged(entry, "CC-BY-NC-4.0") is entry


@pytest.mark.parametrize(
    "model_id", [m.id for m in catalog.LOCAL_ASR_MODELS if m.tier != "restricted"]
)
def test_a_commercially_usable_model_needs_no_acknowledgement(model_id):
    entry = _model(model_id)
    assert ack.requires_acknowledgement(entry) is False
    assert ack.require_acknowledged(entry, None) is entry


def test_only_crisperwhisper_is_restricted_today():
    assert [m.id for m in catalog.LOCAL_ASR_MODELS if ack.requires_acknowledgement(m)] == [CRISPER]
