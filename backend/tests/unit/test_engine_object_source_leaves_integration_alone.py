"""The autouse ``object_presign`` stub must not stand in front of a live engine.

A fake signature is refused by the real engine's fetch of the object, which shows as "Unable to
access the uploaded file" in the one integration test that hands the engine a stored object
(``test_external_asr_engine_diarization``). Run in an isolated pytest so the marker is the only
variable.
"""

import pytest

from app.engine_client import media
from app.services.storage.minio_service import get_internal_presigned_url as real_signer

_PROBE = """
import pytest
from app.engine_client import media
from app.services.storage.minio_service import get_internal_presigned_url as real_signer


def test_unmarked_is_stubbed():
    assert media.get_internal_presigned_url is not real_signer


@pytest.mark.integration
def test_integration_marked_keeps_the_real_signer():
    assert media.get_internal_presigned_url is real_signer
"""


def test_only_an_integration_marked_test_keeps_the_real_signer(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    # This test runs under the stub itself, and the inner session shares the module: put the real
    # signer back so the inner tests see what production has.
    monkeypatch.setattr(media, "get_internal_presigned_url", real_signer)
    pytester.makeini("[pytest]\nmarkers =\n    integration: a live-stack test\n")
    pytester.makeconftest("pytest_plugins = ['fixtures.engine_object_source']")
    pytester.makepyfile(test_probe=_PROBE)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:playwright")

    result.assert_outcomes(passed=2)
