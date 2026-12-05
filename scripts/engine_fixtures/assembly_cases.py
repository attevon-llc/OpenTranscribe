"""Inputs of the assembly goldens (``gen_assembly_goldens.py``), one dict per case.

Every case is a plain dict of the shape ``ot-assembly-golden-in/v1``::

    {'note': str, 'granularity': 'word' | 'segment', 'turns': [{start, end, speaker}],
     'raw_segments': [{text, start, end, words: [{word, start, end, probability}]}],
     'smoothing_on': {...BoundarySmoothingConfig kwargs...}}

or, for the two recorded Karpathy fixtures, ``source`` in place of ``turns`` and
``raw_segments`` (the frozen ``*.rawinfer.json`` of ``backend/tests/fixtures/boundary/`` is read
instead of copied). Nothing here is random: a case is the same on every run.
"""

from __future__ import annotations

from typing import Any

#: The ON preset of ``test_boundary_regression.py`` / ``benchmark_boundary.py``.
SMOOTHING_ON: dict[str, Any] = {
    'enabled': True,
    'max_island_words': 3,
    'max_island_duration': 1.5,
    'min_flank_words': 3,
    'min_silent_gap': 0.4,
    'margin_threshold': 0.0,
}

KARPATHY_FIXTURES = {
    'karpathy_10m': 'backend/tests/fixtures/boundary/karpathy_10m.rawinfer.json',
    'karpathy_10m_native': 'backend/tests/fixtures/boundary/karpathy_10m_native.rawinfer.json',
}


def word(text: str, start: float, end: float, probability: float = 0.9) -> dict[str, Any]:
    """One recognised word, with the recogniser's leading space."""
    return {
        'word': text if text.startswith(' ') else ' ' + text,
        'start': start,
        'end': end,
        'probability': probability,
    }


def segment_of(words: list[dict[str, Any]], text: str | None = None) -> dict[str, Any]:
    """A segment spanning its words; the text is the words joined, unless given."""
    joined = ''.join(w['word'] for w in words).strip() if text is None else text
    return {'text': joined, 'start': words[0]['start'], 'end': words[-1]['end'], 'words': words}


def timed(text: str, start: float, step: float = 0.3, gap: float = 0.0) -> list[dict[str, Any]]:
    """Words of ``text`` split on whitespace, ``step`` seconds each, with ``gap`` between them."""
    out, t = [], start
    for token in text.split():
        out.append(word(token, round(t, 3), round(t + step, 3)))
        t += step + gap
    return out


def turn(start: float, end: float, speaker: str) -> dict[str, Any]:
    """One diarization turn."""
    return {'start': start, 'end': end, 'speaker': speaker}


def case(note: str, raw: list[dict[str, Any]], turns: list[dict[str, Any]], **extra: Any) -> dict:
    """Assemble a case; ``granularity`` and ``smoothing_on`` may be overridden by keyword."""
    spec: dict[str, Any] = {'note': note, 'granularity': 'word', 'smoothing_on': SMOOTHING_ON}
    spec.update(extra)
    spec['turns'] = turns
    spec['raw_segments'] = raw
    return spec


def _seams() -> dict:
    # test_speaker_assigner.py: A owns [0, 5.4), B owns [5.4, 10); the word [5.0, 6.0) overlaps A
    # by 0.4 and B by 0.6, so B wins with an f32 margin of about 0.2.
    words = [
        word('Hello', 1.0, 2.0),
        word('there.', 2.0, 3.0),
        word('Fine', 5.0, 6.0),
        word('thanks.', 7.0, 8.0),
    ]
    return case(
        'two speakers and a word straddling the seam',
        [segment_of(words[:2]), segment_of(words[2:])],
        [turn(0.0, 5.4, 'SPEAKER_A'), turn(5.4, 10.0, 'SPEAKER_B')],
    )


def _no_turns() -> dict:
    raw = [
        segment_of(timed('One short segment here.', 0.0)),
        segment_of(timed('And another one. With two sentences.', 3.0)),
    ]
    return case('no diarization turns: everything is SPEAKER_00', raw, [])


def _overlap_regions() -> dict:
    # Overlapping turns; ties are exact (equal overlap sums) and go to the first sorted label.
    turns = [
        turn(0.0, 6.0, 'SPEAKER_A'),
        turn(4.0, 10.0, 'SPEAKER_B'),
        turn(9.0, 12.0, 'SPEAKER_C'),
        turn(20.0, 21.0, 'SPEAKER_A'),
        turn(22.0, 23.0, 'SPEAKER_A'),
        turn(21.0, 22.0, 'SPEAKER_B'),
        turn(23.0, 24.0, 'SPEAKER_B'),
    ]
    words = [
        word('inside', 1.0, 2.0),
        word('tie', 4.5, 5.5),
        word('bridge', 5.5, 7.0),
        word('late', 9.2, 9.8),
        word('crowded', 8.5, 11.0),
        word('tied', 20.0, 24.0),
        word('after', 11.5, 13.0),
    ]
    return case(
        'overlapping turns, exact ties and a word past the last turn',
        [
            segment_of(words[:3]),
            segment_of(words[3:5]),
            segment_of(words[5:6]),
            segment_of(words[6:]),
        ],
        turns,
    )


def _gap_nearest() -> dict:
    turns = [turn(1.0, 2.0, 'SPEAKER_A'), turn(5.0, 6.0, 'SPEAKER_B')]
    words = [
        word('before', 0.0, 0.5),
        word('nearA', 3.0, 3.4),
        word('nearB', 3.5, 4.5),
        word('equidistant', 3.0, 4.0),
        word('after', 7.0, 8.0),
    ]
    seg_only = [{'text': 'A segment in the gap.', 'start': 3.2, 'end': 3.6, 'words': []}]
    return case(
        'words and segments in a gap take the nearest turn midpoint',
        [segment_of(words[:1]), segment_of(words[1:4]), segment_of(words[4:])] + seg_only,
        turns,
    )


def _external_segments(granularity: str) -> dict:
    # The ``external`` path: a transcript with segment times and, for two segments, no words.
    raw = [
        {'text': 'A segment spanning two turns.', 'start': 0.0, 'end': 10.0, 'words': []},
        {'text': 'Mostly the second speaker.', 'start': 10.0, 'end': 16.0, 'words': []},
        {'text': 'In the gap.', 'start': 16.5, 'end': 17.0, 'words': []},
        segment_of(timed('This one has words.', 18.0, 0.5)),
    ]
    turns = [
        turn(0.0, 4.0, 'SPEAKER_00'),
        turn(4.0, 12.0, 'SPEAKER_01'),
        turn(12.0, 16.0, 'SPEAKER_00'),
        turn(19.0, 22.0, 'SPEAKER_01'),
    ]
    return case(
        f'segment-timed transcript at {granularity} granularity',
        raw,
        turns,
        granularity=granularity,
    )


def _dedup_contained() -> dict:
    def seg(text: str, start: float, end: float) -> dict[str, Any]:
        return {'text': text, 'start': start, 'end': end, 'words': []}

    # The coarse take 0-40 s is covered by three finer sentences (13 + 11 + 14 s of 40 s).
    raw = [
        seg('first second third sentence of the long take', 0.0, 40.0),
        seg('first sentence of the long take', 0.0, 13.0),
        seg('second sentence of the long take', 14.0, 25.0),
        seg('third sentence of the long take', 26.0, 40.0),
        # Covered only a quarter: stays. A child under 0.5 s never removes its parent.
        seg('barely covered coarse segment', 50.0, 60.0),
        seg('only a short child', 50.0, 52.5),
        seg('tiny', 70.0, 70.4),
        segment_of(timed('with word times kept intact', 80.0, 0.5)),
    ]
    return case(
        'coarse segments covered by finer ones; a barely covered one stays',
        raw,
        [turn(0.0, 40.0, 'SPEAKER_00'), turn(40.0, 90.0, 'SPEAKER_01')],
    )


def _dedup_exact() -> dict:
    def seg(text: str, start: float, end: float) -> dict[str, Any]:
        return {'text': text, 'start': start, 'end': end, 'words': []}

    raw = [
        seg('Yeah.', 1.0, 1.6),
        seg('Yeah.', 2.2, 2.8),
        seg('Yeah.', 9.0, 9.6),
        seg('Right.', 12.0, 13.0),
        seg('Right.', 12.2, 12.8),
        seg(' Okay. ', 20.0, 20.8),
        seg('Okay.', 20.5, 21.5),
        seg('Same words.', 30.0, 31.0),
        seg('Same words.', 30.0, 31.0),
    ]
    return case(
        'exact duplicates: near ones go, far-apart repeats stay, both duration branches',
        raw,
        [turn(0.0, 40.0, 'SPEAKER_00')],
    )


def _dedup_similar() -> dict:
    def seg(text: str, start: float, end: float) -> dict[str, Any]:
        return {'text': text, 'start': start, 'end': end, 'words': []}

    raw = [
        seg('so I think that is right', 5.0, 7.0),
        seg('so I think that is right now', 6.5, 8.0),
        seg('He looks jacked', 20.7, 22.1),
        seg('He looks jacked, right?', 21.5, 22.5),
        seg('completely different words here', 21.8, 23.0),
        seg('the quick brown fox', 30.0, 32.0),
        seg('the quick brown fox', 32.5, 34.0),
    ]
    return case(
        'time-overlapping segments with similar text keep the more complete one',
        raw,
        [turn(0.0, 40.0, 'SPEAKER_00')],
    )


def _clamp_overlaps() -> dict:
    a = segment_of(timed('first piece ends late', 0.0, 0.5))
    b = segment_of(timed('second piece starts early', 1.4, 0.5))
    c = segment_of(timed('third piece is clean', 5.0, 0.4))
    return case(
        'adjacent segments that overlap by word jitter are clamped to tile',
        [a, b, c],
        [turn(0.0, 3.0, 'SPEAKER_00'), turn(3.0, 8.0, 'SPEAKER_01')],
    )


def _sentences_with_words() -> dict:
    texts = [
        'Dr. Smith went to Washington. He arrived at 5 p.m. today. Mr. Jones said hello.',
        'It costs 3.5 dollars. Fine. Really? Yes! Of course.',
        'Well... I think so. Then again, maybe not. U.S. policy changed in Jan. 2020.',
        'He said "Stop." Then he left. She replied, "Why?" Nobody knew.',
        'Café ouvert. Naïve résumé? Très bien! Ça va.',
        'No terminal punctuation here and it just keeps going',
        'e.g. this and i.e. that, etc. are abbreviations. Next sentence begins.',
        'First part. Second part; still second. Third part: also third. Fourth.',
    ]
    raw, t = [], 0.0
    for text in texts:
        words = timed(text, t, 0.31, 0.02)
        raw.append(segment_of(words, text))
        t = words[-1]['end'] + 1.0
    # A segment whose words do not match its text: word mapping stops at the first miss.
    odd = timed('Alpha beta. Gamma delta. Epsilon zeta.', t, 0.3)
    odd[2]['word'] = ' MISSING'
    raw.append(segment_of(odd, 'Alpha beta. Gamma delta. Epsilon zeta.'))
    return case(
        'multi-sentence segments with word times',
        raw,
        [turn(0.0, 40.0, 'SPEAKER_00'), turn(40.0, 90.0, 'SPEAKER_01')],
    )


def _sentences_interpolated() -> dict:
    raw = [
        {
            'text': 'Dr. Smith went home. He slept soundly. Then he woke.',
            'start': 3.1,
            'end': 9.7,
            'words': [],
        },
        {'text': 'Café ouvert. Naïve résumé? Très bien!', 'start': 10.0, 'end': 13.3, 'words': []},
        {'text': '  Padded text. Second sentence.  ', 'start': 14.0, 'end': 17.0, 'words': []},
        {'text': '   ', 'start': 18.0, 'end': 19.0, 'words': []},
        {'text': '', 'start': 19.0, 'end': 20.0, 'words': []},
        {'text': 'A lone sentence.', 'start': 21.0, 'end': 22.0, 'words': []},
        {
            'text': 'One. Two. Three. Four. Five. Six. Seven.',
            'start': 0.001,
            'end': 0.002,
            'words': [],
        },
    ]
    raw.sort(key=lambda s: s['start'])
    return case(
        'multi-sentence segments without words: times by character position',
        raw,
        [turn(0.0, 30.0, 'SPEAKER_00')],
    )


def _run(prefix: str, count: int, start: float, each: float = 1.0) -> list[dict[str, Any]]:
    """``count`` back-to-back words of ``each`` seconds."""
    return [word(f'{prefix}{i}', start + i * each, start + (i + 1) * each) for i in range(count)]


def _smoothing_islands() -> dict:
    # Four clusters. 1: a 2-word B island flanked by eight A words, no pause, both words win
    # B narrowly (margin about 0.1). 2: the same island behind a pause of 0.8 s. 3: flanks of
    # two words (and a lone B word before them). 4: a 4-word island, longer than phase 1 allows, collapsed by phase 2 only.
    words = _run('a', 8, 2.0)  # 2.0 - 10.0
    words += [word('i1', 10.0, 10.3), word('i2', 10.3, 10.6)]
    words += _run('b', 8, 10.6)  # 10.6 - 18.6
    words += _run('c', 8, 30.0)  # 30.0 - 38.0
    words += [word('p1', 38.8, 39.2), word('p2', 39.2, 39.6)]
    words += _run('d', 8, 39.6)  # 39.6 - 47.6
    words += [word('x1', 58.0, 59.0)] + _run('e', 2, 59.0) + [word('s1', 61.0, 61.3)]
    words += _run('f', 2, 61.3) + [word('y1', 63.3, 64.3)]
    words += _run('g', 8, 80.0)  # 80.0 - 88.0
    words += [word(f'q{i}', 88.0 + 0.3 * i, 88.3 + 0.3 * i) for i in range(4)]
    words += _run('h', 8, 89.2)  # 89.2 - 97.2
    turns = [
        turn(0.0, 10.1, 'SPEAKER_A'),
        turn(10.1, 10.5, 'SPEAKER_B'),
        turn(10.5, 38.8, 'SPEAKER_A'),
        turn(38.8, 39.6, 'SPEAKER_B'),
        turn(39.6, 58.0, 'SPEAKER_A'),
        turn(58.0, 59.0, 'SPEAKER_B'),
        turn(59.0, 61.0, 'SPEAKER_A'),
        turn(61.0, 61.3, 'SPEAKER_B'),
        turn(61.3, 63.3, 'SPEAKER_A'),
        turn(63.3, 64.3, 'SPEAKER_B'),
        turn(64.3, 88.0, 'SPEAKER_A'),
        turn(88.0, 89.2, 'SPEAKER_B'),
        turn(89.2, 100.0, 'SPEAKER_A'),
    ]
    raw = [segment_of(words[i : i + 6]) for i in range(0, len(words), 6)]
    return case(
        'wrong-speaker islands: collapsible, behind a pause, short flanks, and long',
        raw,
        turns,
        smoothing_on={**SMOOTHING_ON, 'margin_threshold': 0.5},
    )


def _resegment_merge() -> dict:
    turns = [
        turn(0.0, 7.0, 'SPEAKER_00'),
        turn(7.0, 12.0, 'SPEAKER_01'),
        turn(12.0, 60.0, 'SPEAKER_00'),
        turn(60.0, 70.0, 'SPEAKER_01'),
    ]
    raw = [
        segment_of(timed('mixed segment where the speaker changes midway through', 4.0, 0.5)),
        segment_of(timed('same speaker keeps going for a long while', 12.5, 0.6)),
        segment_of(timed('and still the same speaker across a long span', 24.0, 0.6)),
        segment_of(timed('with a few more words to push past the cap', 36.0, 0.6)),
        segment_of(timed('again the same speaker after the cap', 48.0, 0.6)),
        segment_of(timed('now the other one speaks', 61.0, 0.6)),
    ]
    blank = [word('', 70.5, 70.7), word('real', 70.7, 71.2)]
    raw.append(segment_of(blank, 'real'))
    return case('resegment at word speakers and merge with the 30 s cap; a blank word', raw, turns)


def _speaker_label_order() -> dict:
    labels = ['SPEAKER_10', 'SPEAKER_2', 'SPEAKER_1', 'Ünknown', 'speaker_a']
    turns = [turn(float(i * 2), float(i * 2 + 2), lab) for i, lab in enumerate(labels)]
    turns.append(turn(0.0, 10.0, 'SPEAKER_1'))
    words = [word(f'w{i}', float(i * 2) + 0.5, float(i * 2) + 1.5) for i in range(5)]
    words.append(word('tied', 0.0, 10.0))
    return case(
        'labels sort by code point, "SPEAKER_10" before "SPEAKER_2"; exact ties go first',
        [segment_of(words[:3]), segment_of(words[3:])],
        turns,
    )


#: Texts that exercise Punkt: abbreviations, initials, numbers, ellipses, quotes of every kind,
#: brackets, dashes, newlines, other scripts, and Unicode whitespace.
PUNKT_TEXTS = [
    'Mr. Smith went home. He ran fast.',
    'The U.S. Army was there. The end came.',
    'It started at 3 p.m. on Mon. Then it ended.',
    'Acme Inc. went bankrupt. Widgets Co. did too.',
    'We bought apples, pears, etc. The rest followed.',
    'On Jan. 5, 2020 it began. Then it stopped.',
    'He moved to St. Louis last year. Okay then.',
    'See No. 5 on the list. Yes it is there.',
    'This vs. that was settled. Done now.',
    'It was 3.5 percent. Then it was 4. Then nothing.',
    'She paid $1,000.50 for it. Ok then.',
    'Read page 5. Then chapter 6. Then rest.',
    'He is 5. She is 6. They are twins.',
    'Well... I think so. Maybe... not really.',
    'Wait . . . what happened? Yes it did.',
    'Hmm.... okay then. Sure thing.',
    '"Stop." He left the room.',
    "He said 'no.' Then he left.",
    'She asked, "Why?" He sighed deeply.',
    '“Stop.” He left the room.',
    '‘No.’ she said firmly.',
    '«Non.» Il a dit encore.',
    '(See above.) The next one follows.',
    '[Applause.] Thank you all very much.',
    'He left (quickly.) Then he came back.',
    'This is it.) And so it goes.',
    'Wait.-- Then he spoke again.',
    'It ended.— Next began.',
    'What?! No way. Really!!! Yes indeed.',
    'Hello?? World. ok then.',
    'It is done!) Then we left.',
    'First line.\nSecond line.\n\nThird one. Fourth one.',
    'Tab\tseparated. After\ttab again.',
    'Café ouvert. Naïve résumé? Très bien!',
    'Привет. Как дела? Хорошо!',
    '你好。你好吗？很好！',
    'Γεια σου. Τι κάνεις; Πολύ καλά.',
    'المبلغ ٣٫٥ دولار. ثم ١٢. نعم.',
    'café is open. Next one starts.',
    'Ⅷ. Then it was over. Done.',
    'J. R. R. Tolkien wrote it. He did.',
    'A. B. Smith arrived. Then left.',
    'Mr. J. Smith Jr. went home. He slept.',
    'this is it. and so on. then more.',
    'Use e.g. this one and i.e. that one. Next sentence.',
    'A U.S.-based firm. Done now.',
    'He lives in the U.S. She lives abroad.',
    'Dr., he said. Then he left.',
    'It ended.; next began. Then done.',
    'See www.example.com. Then go home.',
    'Mail a.b@example.com. Thanks a lot.',
    'One. Two. Three.',
    'Em space. After that. Last.',
    'Version 2.0 is out. Version 2.1 follows. Soon.',
    'The 1st. The 2nd. The 3rd one.',
    'Pi is 3.14159. It never ends.',
    'He said "wait." She said "go." Then both did.',
    'Is it 5 p.m. now? Yes it is.',
    'Prof. Jones, Ph.D. teaches. Students listen.',
    'Sen. Smith of Mass. voted. Others did too.',
    'Stop. Stop. Stop. Stop.',
    'a. b. c. d. e.',
    'OK. Good. Fine. Great.',
    'No terminal punctuation at all here',
    'Ends with abbreviation Mr.',
    '   Leading and trailing blanks. Second one.   ',
    'He said: "Go." Then: "Stay." Finally he left.',
    'She left!" He stayed. Then it rained.',
    'Really?" he asked. "Yes." she said.',
    '"Hi." "Hello." "Bye." "Goodbye."',
    'Item (a). Item (b). Item (c).',
    "Rock 'n' roll. Not so much.",
    'Costs €5. That is cheap. Buy it.',
    'Mrs. Brown and Ms. Green met. They talked.',
    'Gen. Smith and Col. Jones met. They talked.',
    'The company, Inc., was sold. It closed.',
    'Chapter 1. Introduction. Chapter 2. Methods.',
    'It cost 5 dollars. 5 dollars. That is it.',
    '1. First item. 2. Second item. 3. Third item.',
]


def _punkt_corpus() -> dict:
    raw = [
        {'text': text, 'start': 10.0 * i, 'end': 10.0 * i + 7.0, 'words': []}
        for i, text in enumerate(PUNKT_TEXTS)
    ]
    return case(
        'segments without words over a corpus of tricky sentence boundaries',
        raw,
        [turn(0.0, 10.0 * len(raw), 'SPEAKER_00')],
    )


def synthetic_cases() -> dict[str, dict]:
    """Every hand-built case, by name."""
    return {
        'seams_two_speakers': _seams(),
        'no_turns': _no_turns(),
        'overlap_regions': _overlap_regions(),
        'gap_nearest': _gap_nearest(),
        'external_segments_segment': _external_segments('segment'),
        'external_segments_word': _external_segments('word'),
        'dedup_contained': _dedup_contained(),
        'dedup_exact': _dedup_exact(),
        'dedup_similar': _dedup_similar(),
        'clamp_overlaps': _clamp_overlaps(),
        'sentences_with_words': _sentences_with_words(),
        'sentences_interpolated': _sentences_interpolated(),
        'sentences_corpus': _punkt_corpus(),
        'smoothing_islands': _smoothing_islands(),
        'resegment_merge': _resegment_merge(),
        'speaker_label_order': _speaker_label_order(),
    }
