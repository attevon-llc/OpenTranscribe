from types import SimpleNamespace

import fw_reference


def _word(text, start, end, p):
    return SimpleNamespace(word=text, start=start, end=end, probability=p)


def test_segments_flatten_to_stripped_timed_words_and_skip_empties():
    segments = [
        SimpleNamespace(words=[_word(' Hello', 0.0, 0.4, 0.9), _word(' ', 0.4, 0.5, 0.1)]),
        SimpleNamespace(words=None),
        SimpleNamespace(words=[_word(' world.', 0.6, 1.0, 0.8)]),
    ]
    words = fw_reference.words_from_segments(segments)
    assert [w['w'] for w in words] == ['Hello', 'world.']
    assert words[1]['start'] == 0.6
    assert words[0]['speaker'] is None
