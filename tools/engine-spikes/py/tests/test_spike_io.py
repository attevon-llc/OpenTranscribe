import json

import pytest
import spike_io


def test_gpu_zero_and_unset_are_refused():
    with pytest.raises(spike_io.GuardError):
        spike_io.guard_gpu('0', {0})
    with pytest.raises(spike_io.GuardError):
        spike_io.guard_gpu('1,0', {0})
    with pytest.raises(spike_io.GuardError):
        spike_io.guard_gpu('', {0})
    assert spike_io.guard_gpu('1', {0}) == 1


def test_uuid_entries_are_refused_without_nvml():
    with pytest.raises(spike_io.GuardError):
        spike_io.guard_gpu('GPU-abc', {0})


def test_forbidden_list_parses_and_rejects_garbage():
    assert spike_io.forbidden_gpus('0, 2') == {0, 2}
    with pytest.raises(spike_io.GuardError):
        spike_io.forbidden_gpus('zero')


def test_result_and_hyp_writers_use_the_fixed_schemas(tmp_path):
    spike_io.write_result(tmp_path / 'r' / 'out.json', 'S9', 'x.py', {'a': 1}, {'m': 2}, {'p': '1'})
    result = json.loads((tmp_path / 'r' / 'out.json').read_text())
    assert result['schema'] == 'ot-spike-result/v1'
    assert result['metrics'] == {'m': 2}
    path = spike_io.write_hyp(tmp_path, 'R1', 'sys', {}, 'sha', 1.5, [])
    assert path == tmp_path / 'sys' / 'R1.json'
    assert json.loads(path.read_text())['schema'] == 'ot-parity-hyp/v1'


def test_manifest_loader_derives_ids(tmp_path):
    manifest = tmp_path / 'm.json'
    manifest.write_text(json.dumps({'files': [{'filename': 'ami/ES2004a.Mix.wav'}]}))
    assert spike_io.load_manifest(manifest, tmp_path) == [
        ('ES2004a', tmp_path / 'ami/ES2004a.Mix.wav')
    ]
