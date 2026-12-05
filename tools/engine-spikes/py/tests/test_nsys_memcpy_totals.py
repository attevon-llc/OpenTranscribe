import nsys_memcpy_totals as nsys
import pytest

CSV = """Generating SQLite file run.sqlite from run.nsys-rep
Processing [run.sqlite] with [cuda_gpu_mem_size_sum.py]...
"Total (MB)","Count","Avg (MB)","Med (MB)","Min (MB)","Max (MB)","StdDev (MB)","Operation"
"230.0","40","5.750","5.0","0.001","16.0","3.0","[CUDA memcpy Host-to-Device]"
"1,000.5","10","100.05","1.0","0.001","200.0","3.0","[CUDA memcpy Host-to-Device]"
"12.5","100","0.125","0.1","0.001","1.0","0.1","[CUDA memcpy Device-to-Host]"
"3.0","5","0.6","0.6","0.6","0.6","0.0","[CUDA memset]"
"""


def test_directions_are_summed_in_bytes_and_other_is_kept_apart():
    totals = nsys.parse_totals(CSV)
    assert totals['h2d'] == pytest.approx(1230.5 * 1_000_000)
    assert totals['d2h'] == pytest.approx(12.5 * 1_000_000)
    assert totals['other'] == pytest.approx(3.0 * 1_000_000)


def test_per_audio_hour_divides_and_carries_the_budgets():
    out = nsys.per_audio_hour({'h2d': 121e6, 'd2h': 5e6, 'other': 0.0}, 0.5)
    assert out['h2d_mb_per_audio_hour'] == pytest.approx(242.0)
    assert out['budget_h2d_mb_per_audio_hour'] == 121
    with pytest.raises(ValueError):
        nsys.per_audio_hour({'h2d': 0.0, 'd2h': 0.0, 'other': 0.0}, 0)


def test_missing_operation_column_is_an_error():
    with pytest.raises(ValueError):
        nsys.parse_totals('a,b\n1,2\n')
