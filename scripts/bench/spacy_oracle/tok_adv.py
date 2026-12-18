"""TOK-ADV: the seeded adversarial tokenizer set of plan §5.2 (used by dump_tokens.py tok-adv).

Every string is in-house or generated: no third-party dataset text is committed. Windows of
Earnings-21 text are a separate, uncommitted set (``build_e21_windows``, ``dump_tokens.py
tok-e21``). Every category aims at a place where a Rust port of spaCy's tokenizer can drift from Python:
regex semantics (look-around, Unicode classes, ``$`` before a final newline), the affix loop, the
special cases and their matcher pass, whitespace handling and the lexeme getters (lower with the
final sigma, word shape, like_num, stop words). Strings are unique and the order is fixed by the
seed, so the committed goldens are reproducible.
"""

from __future__ import annotations

import random


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


URL_HOSTS = (
    'example.com',
    'www.example.org',
    'sub.domain.co.uk',
    'a.b.c.d.museum',
    'localhost',
    'bücher.de',
    '例子.测试',
    'xn--bcher-kva.ch',
    '8.8.8.8',
    '10.0.0.1',
    '127.0.0.1',
    '192.168.1.20',
    '172.16.4.4',
    '172.32.4.4',
    '169.254.1.1',
    '223.255.255.254',
    '224.0.0.1',
    '999.1.1.1',
    'my-site.io',
    '_bad.example.com',
)
# Email hosts leave out the RFC 1918 ranges: user@<private IP> is what the repo's LAN-host guard
# (scripts/guards/check_naming_leaks.py) rejects, and url_match's private-range look-aheads are exercised by the
# URL forms above.
EMAIL_HOSTS = tuple(
    h for h in URL_HOSTS if not h.startswith(('10.', '192.168.', '172.16.', '127.', '169.254.'))
)
URL_SCHEMES = ('', 'http://', 'https://', 'ftp://', 'hxxp://', 'git+ssh://', 's3://', 'a://')
URL_TAILS = (
    '',
    '/',
    '/path',
    '/a/b.html',
    '?q=1&r=2',
    '#frag',
    ':8080',
    ':80/x?y=z',
    '/ünï',
    '/%20x',
)
WRAPS = (
    ('', ''),
    ('(', ')'),
    ('"', '"'),
    ('“', '”'),
    ('<', '>'),
    ('[', '].'),
    ('', '.'),
    ('', ','),
    ('', '!'),
)
UNITS = (
    'km',
    'km²',
    'km³',
    'm²',
    'm³',
    'dm',
    'cm',
    'mm',
    'ha',
    'µm',
    'nm',
    'yd',
    'in',
    'ft',
    'kg',
    'mg',
    'µg',
    'lb',
    'oz',
    'm/s',
    'km/h',
    'kmh',
    'mph',
    'hPa',
    'Pa',
    'mbar',
    'mb',
    'MB',
    'kb',
    'KB',
    'gb',
    'GB',
    'tb',
    'TB',
    'T',
    'G',
    'M',
    'K',
    '%',
    'км',
    'кг',
    'м/с',
    '°C',
    '°F',
    '°K',
    '°c',
    'x',
    's',
    'h',
    'th',
    'st',
    'nd',
    'rd',
    'bps',
    'm',
    'g',
    'l',
    'L',
)
UNIT_TAILS = ('.', ',', ')', '%', '.\n')
CURRENCIES = ('$', 'US$', 'C$', 'A$', '€', '£', '¥', '₹', '₿', '฿', '₽')
NUMBERS = (
    '0',
    '7',
    '42',
    '1,000',
    '1.5',
    '-3',
    '+5',
    '±2',
    '~10',
    '3.14159',
    '1/2',
    '10,000,000',
    '0.0',
    '2024',
    '12:30',
    '1e5',
    '٣',
    '４２',
    '²',
    '½',
    '007',
    '1.',
    '.5',
)
EMOJI = (
    '😀',
    '👍🏽',
    '👨‍👩‍👧',
    '🇺🇸',
    '❤️',
    '✨',
    '🙂',
    '🤖',
    '☕',
    '©',
    '®',
    '™',
    '°',
    '→',
    '★',
    ':)',
    ':-)',
    ';)',
    ':(',
    '<3',
    '</3',
    ':D',
    'XD',
    'o.O',
    '¯\\_(ツ)_/¯',
    '(╯°□°）╯︵┻━┻',
    '^_^',
    '-_-',
)
SCRIPTS = (
    '今日は良い天気です。',
    '我们在北京，你呢？',
    '한국어 문장입니다.',
    'مرحبا بالعالم!',
    'שלום עולם.',
    'नमस्ते दुनिया।',
    'สวัสดีครับ',
    'Привет, мир!',
    'Γειά σου κόσμε;',
    'ＡＢＣ　ｄｅｆ！',
    'ﾊﾝｶｸ',
    'Ꭰ Ꭱ Ꭲ',
    'Ⴀ ⴀ',
    'ᲐᲑᲒ',
    'ǅungla',
    'ﬁne ﬂow',
    'ŉ',
    'ΐ',
    'ẞ',
    'İstanbul',
    'ΟΔΟΣ.',
    'ΣΑΣ ΣΑΣ',
    'ὈΔΥΣΣΕΎΣ',
    'Σ',
    'aΣ',
    'aΣb',
    'a\u0301Σ',
    'Σ\u0301a',
    'a.Σ',
)
COMBINING = (
    'e\u0301',
    'n\u0303',
    'a\u030a',
    '\u0301',
    'o\u0308\u0304',
    '\u093f',
    'a\u200db',
    'a\u200cb',
    'x\u20dd',
)
HYPHENS = ('-', '–', '—', '--', '---', '——', '~', '‐', '‑', '−')
QUOTES = ("'", '"', '`', '‘', '’', '“', '”', '‚', '„', '«', '»', '‹', '›', "''", '``', '´')
SPACES = (
    ' ',
    '  ',
    '   ',
    '\t',
    '\n',
    '\r\n',
    '\n\n',
    '\xa0',
    '\u2003',
    '\u3000',
    '\x1c',
    '\x1f',
    '\x85',
    '\u200b',
    '\u2028',
    '\u202f',
    '\x0b',
    '\x0c',
    ' \n',
    '\n ',
    ' \t ',
)
WORDS = (
    'hello',
    'world',
    'The',
    'COMPANY',
    "don't",
    "it's",
    'Q3',
    'e-mail',
    'U.S.',
    'Inc.',
    'Dr.',
    'revenue',
    'Apple',
    "o'clock",
    "rock'n'roll",
    "can't",
    "won't",
    "y'all",
    "ma'am",
    'gonna',
)
LIKE_NUM = (
    'twenty',
    'Twenty-One',
    'THIRD',
    '21st',
    '22nd',
    '3rd',
    '11th',
    '1st.',
    'zero',
    'hundredth',
    'bazillion',
    '+1,000.5',
    '-.5',
    '~3',
    '1/2/3',
    '1/2',
    'a/2',
    '21ST',
    '1,2,3',
    '2nd2',
)


# In-house conversational vocabulary for the sentence category (written for this set).
SUBJECTS = (
    'We',
    'I',
    'our team',
    'The company',
    'they',
    "We've",
    "I'm",
    'You',
    'Dana',
    'Acme Corp',
)
VERBS = ('expect', 'saw', "don't see", 'grew', "can't say", 'will report', "we'll keep", 'had')
OBJECTS = (
    'revenue',
    'margins of 12.5%',
    'about $3.2 million',
    'the Q3 guidance',
    'two new stores',
    'a 4-year plan',
    'gross margin',
    "last year's numbers",
    'the U.S. market',
    'roughly 1,200 units',
)
FILLERS = ('um', 'uh', 'you know', 'I mean', 'right', 'okay', 'so')
ENDINGS = ('.', '?', '!', ',', '...', ' -', '', '."', ".'", ').')


def _sentences(rng: random.Random, count: int) -> list[str]:
    out: list[str] = []
    for _ in range(count):
        words = [rng.choice(SUBJECTS), rng.choice(VERBS), rng.choice(OBJECTS)]
        if rng.random() < 0.5:
            words.insert(rng.randrange(len(words) + 1), rng.choice(FILLERS) + ',')
        if rng.random() < 0.3:
            words.append(rng.choice(('in 2024', 'by March 3rd', 'this quarter', 'year-over-year')))
        text = ' '.join(words) + rng.choice(ENDINGS)
        out.append(text[0].upper() + text[1:] if rng.random() < 0.8 else text)
    return out


def build_e21_windows(texts: list[str], *, seed: int, count: int) -> list[tuple[str, str]]:
    """Seeded windows of 1-12 words of Earnings-21 text: an uncommitted set (CC BY-SA 4.0)."""
    rng = SeededRandom(seed)
    tokenized = [t.split(' ') for t in texts if t]
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    attempts = 0
    while len(out) < count and tokenized and attempts < count * 20:
        attempts += 1
        words = rng.choice(tokenized)
        start = rng.randrange(len(words))
        text = ' '.join(words[start : start + rng.randint(1, 12)])
        if text and text not in seen:
            seen.add(text)
            out.append((f'e21w/{len(out)}', text))
    return out


def _urls(rng: random.Random, count: int) -> list[str]:
    out: list[str] = []
    for _ in range(count):
        if rng.random() < 0.25:
            user = rng.choice(('a', 'first.last', 'x+tag', 'user_1', 'ü', "o'neil"))
            core = f'{rng.choice(("", "mailto:"))}{user}@{rng.choice(EMAIL_HOSTS)}'
        else:
            core = rng.choice(URL_SCHEMES) + rng.choice(URL_HOSTS) + rng.choice(URL_TAILS)
        left, right = rng.choice(WRAPS)
        out.append(f'{left}{core}{right}')
    return out


def _numbers(rng: random.Random, count: int) -> list[str]:
    out: list[str] = []
    for _ in range(count):
        num = rng.choice(NUMBERS)
        form = rng.randrange(6)
        if form == 0:
            out.append(num + rng.choice(UNITS))
        elif form == 1:
            out.append(f'{num} {rng.choice(UNITS)}')
        elif form == 2:
            cur = rng.choice(CURRENCIES)
            out.append(cur + num if rng.random() < 0.5 else num + cur)
        elif form == 3:
            out.append(f'{num}{rng.choice(("-", "+", "*", "^", "x", "/"))}{rng.choice(NUMBERS)}')
        elif form == 4:
            out.append(num + rng.choice(UNITS) + rng.choice(UNIT_TAILS))
        else:
            out.append(f'({num}{rng.choice(UNITS)})')
    return out


def _exceptions(rng: random.Random, rules: list[str]) -> list[str]:
    out: list[str] = []
    for rule in rules:
        if rule.isspace():
            continue
        forms = (
            rule,
            f'({rule})',
            f'"{rule}".',
            f'{rule},',
            rule.upper(),
            f'{rule} {rng.choice(WORDS)}',
        )
        out.append(forms[0])
        out.append(rng.choice(forms[1:]))
    return out


def _mix(rng: random.Random, pool: tuple[str, ...], count: int, glue: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for _ in range(count):
        parts = [rng.choice(pool) for _ in range(rng.randint(1, 3))]
        word = rng.choice(WORDS)
        text = rng.choice(glue).join(parts)
        out.append(rng.choice((text, f'{word}{text}', f'{text}{word}', f'{word} {text} {word}')))
    return out


def _whitespace(rng: random.Random, count: int) -> list[str]:
    out: list[str] = []
    for _ in range(count):
        pieces = []
        for _ in range(rng.randint(1, 4)):
            pieces.append(rng.choice(SPACES))
            if rng.random() < 0.6:
                pieces.append(rng.choice(WORDS + ('end.', 'x)', 'a,', ':)', '')))
        out.append(''.join(pieces))
    return out


def _shapes(rng: random.Random, count: int) -> list[str]:
    out = ['a' * 99, 'a' * 100, 'A' * 150, 'x' * 99 + '.', '1' * 120]
    while len(out) < count:
        chars = rng.choice(('aA1', 'Xx', 'd9', 'ab-', 'Ωω7', 'aé', 'ǅ1'))
        out.append(''.join(rng.choice(chars) for _ in range(rng.randint(1, 110))))
    return out


def _fuzz(rng: random.Random, count: int) -> list[str]:
    pool = (
        'aZ09 .,;:!?\'"()[]{}<>-_/\\@#$%^&*+=~`|…—–’“”«»¡¿·。，、！？：；（）€£¥°²µ\n\t\xa0éßΣ漢😀'
    )
    return [''.join(rng.choice(pool) for _ in range(rng.randint(1, 25))) for _ in range(count)]


def build_tok_adv(rules: list[str], *, seed: int, total: int) -> list[tuple[str, str]]:
    """Return ``total`` unique ``(id, text)`` pairs, the categories in a fixed order."""
    rng = SeededRandom(seed)
    groups: list[tuple[str, list[str]]] = [
        ('sent', _sentences(rng, 2500)),
        ('url', _urls(rng, 600)),
        ('num', _numbers(rng, 800)),
        ('exc', _exceptions(rng, rules)),
        ('emoji', _mix(rng, EMOJI, 400, ('', ' '))),
        ('script', _mix(rng, SCRIPTS, 400, ('', ' '))),
        ('comb', _mix(rng, COMBINING + SCRIPTS[-8:], 400, ('', ' '))),
        ('hyph', _mix(rng, HYPHENS, 500, ('', 'a', '1', ' '))),
        ('quote', _mix(rng, QUOTES, 500, ('', 's', 't', ' '))),
        ('ws', _whitespace(rng, 600)),
        ('shape', _shapes(rng, 300)),
        ('likenum', _mix(rng, LIKE_NUM, 300, ('', ' ', '-'))),
    ]
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for name, strings in groups:
        for i, text in enumerate(strings):
            if text and text not in seen and len(out) < total:
                seen.add(text)
                out.append((f'{name}/{i}', text))
    fuzz_round = 0
    while len(out) < total:
        for i, text in enumerate(_fuzz(rng, total - len(out))):
            if text not in seen:
                seen.add(text)
                out.append((f'fuzz/{fuzz_round}/{i}', text))
        fuzz_round += 1
    return out[:total]
