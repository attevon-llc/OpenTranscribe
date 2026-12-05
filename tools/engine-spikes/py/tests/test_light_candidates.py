import json

import light_candidates


def test_label_forms_normalise_to_bare_codes():
    assert light_candidates.lid_label_to_code('en: English') == 'en'
    assert light_candidates.lid_label_to_code('<|ja|>') == 'ja'
    assert light_candidates.lid_label_to_code('Zh') == 'zh'


def test_lid_record_keeps_the_five_best_in_order_with_bare_codes():
    scored = [
        ('de: German', 0.1),
        ('en: English', 0.7),
        ('fr: French', 0.05),
        ('es: Spanish', 0.04),
        ('it: Italian', 0.03),
        ('pt: Portuguese', 0.02),
    ]
    record = light_candidates.lid_record('en/a.wav', 'en', scored)
    assert [k for k, _ in record['top']] == ['en', 'de', 'fr', 'es', 'it']
    assert record['truth'] == 'en'


def test_candidate_result_holds_speed_memory_and_the_moonshine_finding(tmp_path):
    out = tmp_path / 'S9' / 'small.json'
    light_candidates.write_candidate_result(
        out, 'small', 'cpu', {'files': []}, {'faster-whisper': '1.2.1'}
    )
    doc = json.loads(out.read_text())
    assert doc['spike'] == 'S9'
    assert doc['metrics']['peak_rss_kib'] > 0
    assert doc['pins'] == {'faster-whisper': '1.2.1'}
    assert any('Moonshine' in n for n in doc['notes'])
