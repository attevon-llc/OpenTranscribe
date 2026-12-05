import compare_words


def _word(w, start, end):
    return {'w': w, 'start': start, 'end': end, 'speaker': None, 'p': 0.9}


def _hyp(words):
    return {'recording_id': 'R1', 'words': words}


def test_constant_offset_is_reported_as_the_median_start_gap():
    ref = _hyp([_word('Okay,', 1.0, 1.3), _word('so', 1.4, 1.6), _word('we', 1.7, 1.8)])
    cand = _hyp([_word('okay', 1.04, 1.3), _word('so', 1.44, 1.6), _word('we', 1.74, 1.8)])
    summary = compare_words.compare(ref, cand)
    assert summary['matched'] == 3
    assert abs(summary['start_gap_median_s'] - 0.04) < 1e-9
    assert abs(summary['start_gap_abs_median_s'] - 0.04) < 1e-9


def test_unmatched_and_untimed_words_do_not_count():
    ref = _hyp([_word('a', 1.0, 1.1), _word('b', 2.0, 2.1), _word('c', 3.0, None)])
    cand = _hyp([_word('a', 1.5, 1.6), _word('x', 2.0, 2.1), _word('c', 3.0, 3.1)])
    summary = compare_words.compare(ref, cand)
    assert summary['matched'] == 2
    assert summary['timed_matched'] == 1
    assert summary['start_gap_median_s'] == 0.5


def test_punctuation_only_words_are_ignored_in_matching():
    pairs = compare_words.matched_pairs([_word('.', 0, 0), _word('hi', 1, 2)], [_word('hi', 1, 2)])
    assert [r['w'] for r, _ in pairs] == ['hi']
