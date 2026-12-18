"""The engine's ``assigned_segments`` map onto the segments the save path reads, unchanged.

The assignment happens in the engine (``ot-engine-assemble``, held to the same goldens by
``engine/crates/ot-engine-server/tests/assigned_goldens.rs``). Here the goldens, which are what
the Python finalize stage returned for the synthetic and the Karpathy cases, are sent through the
mapping and must come out as the segment dicts that stage returned.
"""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.mapping import job_result_to_engine_result
from tests.unit.engine_client.engine_assembly_goldens import assigned_wire
from tests.unit.engine_client.engine_assembly_goldens import case_names
from tests.unit.engine_client.engine_assembly_goldens import golden_stage
from tests.unit.engine_client.engine_assembly_goldens import saved_segments

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("case", case_names())
def test_assigned_segments_map_to_what_the_python_finalize_stage_returned(case: str) -> None:
    golden = golden_stage(case)
    result = pb.JobResult(language="en", audio_duration_s=1.0)
    assigned_wire(golden, result)

    mapped = job_result_to_engine_result(result, task_id="t")

    assert mapped.segments == saved_segments(golden)


def test_the_goldens_are_not_empty() -> None:
    assert len(case_names()) >= 15
    assert sum(len(golden_stage(case)) for case in case_names()) > 100
