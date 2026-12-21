"""The B-doc and B-legacy upgrade variants judge the scenario's own compose project (D-050, F2).

``upgrade-variants.sh`` defaulted ``UV_PROJECT`` to the stock ``opentranscribe``, so in the
namespaced B-v0.6.0 hop (project ``ot-reltest-b-v060``) "project name unchanged" failed once per
variant, and the volume and removed-service checks read the wrong project and passed vacuously.
"""

from __future__ import annotations

import pytest

from tests.unit.support._upgrade_variants_shell import run_variants

pytestmark = pytest.mark.unit


def test_the_variants_judge_the_scenarios_own_project(tmp_path):
    done = run_variants(
        tmp_path, 'printf "%s\\n" "$UV_PROJECT"', GR_SCENARIO_PROJECT="ot-reltest-b-v060"
    )
    assert done.stdout.strip() == "ot-reltest-b-v060"


def test_the_stock_hop_keeps_the_stock_project(tmp_path):
    done = run_variants(
        tmp_path, 'printf "%s\\n" "$UV_PROJECT"', GR_SCENARIO_PROJECT="opentranscribe"
    )
    assert done.stdout.strip() == "opentranscribe"
