"""``submit_import`` answers an unparseable file with one fixed sentence, never exception text."""

import pytest

from app.core.exceptions import UnprocessableInputError
from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.submit import submit_import


def _never_enqueue(*_args):
    raise AssertionError("a rejected file must not be queued")


def test_an_unparseable_file_is_refused_with_the_fixed_sentence():
    request = ImportRequest(format="srt", filename="x.srt")
    with pytest.raises(UnprocessableInputError) as refused:
        submit_import(
            data=b"\xff\xfe not text",
            request=request,
            user_id=1,
            organization_id=None,
            enqueue=_never_enqueue,
        )
    assert refused.value.message == "The file is not a valid transcript of that format."
