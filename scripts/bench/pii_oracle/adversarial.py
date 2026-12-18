"""The seeded, in-house PII-ADV set: formats, boundaries and checksums for the ported recognizers.

Every text is synthetic (fake numbers, ``example`` domains, documentation IP ranges), so the
goldens built from it are committed. ``texts()`` feeds the analyzer; ``validator_inputs()`` and
``phone_inputs()`` feed the single-function oracles (checksums, ``ip_interface``, the email
suffix check, ``PhoneNumberMatcher`` per region) that pin each piece on its own.
"""

from __future__ import annotations

import random
import string


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


SEED = 20261206

CONTEXT = {
    'CREDIT_CARD': ['my credit card', 'Visa', 'cards:', 'accept', 'the cc', 'amex', ''],
    'SSN': ['SSN', 'social security number', 'SSNs:', 'Social Security', 'ssid', ''],
    'BANK': ['account', 'acct#', 'checking account', 'bank', 'debit', 'savings', 'accounts', ''],
    'IBAN': ['IBAN', 'bank transfer', 'transactions', ''],
    'EMAIL': ['email', 'emailed', 'e-mail', 'mail me at', ''],
    'IP': ['ip', 'IPv4', 'ipv6 address', 'server', ''],
    'PHONE': ['phone', 'call me', 'called', 'mobile', 'cell', 'numbers', 'telephone', ''],
}
FILLER = [
    'please note',
    'ok so',
    'merci beaucoup',
    'danke',
    '李先生 said',
    'добрый день',
    'السلام',
    'é',
    'right,',
    'um',
    'the',
    '✓',
    '😀',
]
UNICODE_DIGITS = ['٠١٢٣٤٥٦٧٨٩', '０１２３４５６７８９', '०१२३४५६७८९', '۰۱۲۳۴۵۶۷۸۹']
IBAN_EXAMPLES = {
    'DE': '370400440532013000',
    'GB': 'NWBK60161331926819',
    'FR': '20041010050500013M02606',
    'ES': '21000418450200051332',
    'IT': 'X0542811101000000123456',
    'NL': 'ABNA0417164300',
    'BE': '539007547034',
    'CH': '0076201162385295',
    'AT': '1904300234573201',
    'PL': '109010140000071219812874',
    'BR': '00360305000010009795493P1',
    'SA': '80000000608010167519',
    'NO': '86011117947',
    'IE': 'AIBK93115212345678',
    'PT': '000201231234567890154',
}
TLDS = [
    'com',
    'org',
    'co.uk',
    'example',
    'io',
    'de',
    'xn--p1ai',
    'рф',
    'ck',
    'blogspot.com',
    'invalidtld',
    'local',
    'museum',
    'gov.uk',
    'appspot.com',
]
PHONES = [
    '212-555-0123',
    '(212) 555-0123',
    '+1 212 555 0123',
    '1-800-555-0199',
    '212.555.0123',
    '2125550123',
    '+44 20 7946 0958',
    '020 7946 0958',
    '07700 900123',
    '+49 30 901820',
    '030 901820',
    '+33 1 42 68 53 00',
    '01 42 68 53 00',
    '+972 3-123-4567',
    '03-123-4567',
    '+91 98765 43210',
    '098765 43210',
    '+55 11 91234-5678',
    '(11) 91234-5678',
    '+1 416 555 0199',
    '650-253-0000 ext. 1234',
    '650-253-0000 x123',
    '650 253 0000 #77',
    '+1 650 253 0000;ext=55',
    '650-253-0000 доб 12',
    '650-253-0000 anexo 9',
    '650-253-0000 ｅｘｔ 4',
    '651-234-2345/332-445-1234',
    '(650) 223 3345 (754) 223 3321',
    '12345 - 332-445-1234',
    '3324451234 8002341234',
    '211-227 (2003)',
    '3/10/2011',
    '2012-01-02 08:00',
    '1-800-FLOWERS',
    '+1 800 FLOWERS',
    '212xx5550123',
    '212-555-0123xx',
    '+٩٧٢ ٣ ١٢٣ ٤٥٦٧',
    '＋１ ２１２ ５５５ ０１２３',
    '$212-555-0123',
    '212-555-0123%',
    'a212-555-0123',
    '[212] 555-0123',
    '(212 555-0123',
    '+44 (0) 20 7946 0958',
    '0049 30 901820',
    '011 44 20 7946 0958',
    '+800 1234 5678',
    '+882 13 1234 5678',
]


def luhn_digit(body: str) -> str:
    """Return the Luhn check digit that completes ``body``."""
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            d = d - 9 if d > 9 else d
        total += d
    return str((10 - total % 10) % 10)


def card(rng: random.Random) -> str:
    """Make a card-number-like string: right prefix and Luhn digit most of the time, optionally separated."""
    prefix = rng.choice(['4', '51', '55', '6011', '35', '34', '37', '1', '3'])
    length = rng.choice([13, 14, 15, 16, 16, 16, 19])
    body = prefix + ''.join(rng.choice(string.digits) for _ in range(length - len(prefix) - 1))
    number = body + luhn_digit(body)
    if rng.random() < 0.25:
        last = str((int(number[-1]) + rng.randint(1, 9)) % 10)
        number = number[:-1] + last
    sep = rng.choice(['', ' ', '-', '-', ' '])
    if sep and len(number) == 16:
        return sep.join(number[i : i + 4] for i in range(0, 16, 4))
    if sep and len(number) == 15:
        return sep.join([number[:4], number[4:10], number[10:]])
    return number


def iban(rng: random.Random) -> str:
    """Make an IBAN-like string with a computed check, sometimes corrupted or reformatted."""
    cc = rng.choice(sorted(IBAN_EXAMPLES))
    bban = IBAN_EXAMPLES[cc]
    if rng.random() < 0.3:
        bban = ''.join(rng.choice(string.digits) if c.isdigit() else c for c in bban)
    numeric = ''.join(str(int(c, 36)) for c in bban + cc + '00')
    check = f'{98 - int(numeric) % 97:02d}'
    if rng.random() < 0.15:
        check = f'{(int(check) + 1) % 100:02d}'
    value = cc + check + bban
    style = rng.random()
    if style < 0.35:
        value = ' '.join(value[i : i + 4] for i in range(0, len(value), 4))
    elif style < 0.45:
        value = '-'.join(value[i : i + 4] for i in range(0, len(value), 4))
    elif style < 0.55:
        value = value.lower()
    elif style < 0.6:
        value = value.replace('I', 'ı').replace('S', 'ſ')
    if rng.random() < 0.2:
        value += rng.choice([' 2', ' 123', 'X', ' days', '7'])
    return value


def ssn(rng: random.Random) -> str:
    """Make an SSN-like string, mixing valid and reserved areas, groups and serials and separators."""
    area = rng.choice(
        ['078', '000', '666', '123', '219', '987', '900', str(rng.randint(1, 899)).zfill(3)]
    )
    group = rng.choice(['00', '05', '45', str(rng.randint(1, 99)).zfill(2)])
    serial = rng.choice(['0000', '1120', '6789', str(rng.randint(1, 9999)).zfill(4)])
    sep = rng.choice(['-', '-', ' ', '.', '', 'mixed'])
    if sep == 'mixed':
        return f'{area}-{group}.{serial}'
    if rng.random() < 0.1:
        return f'{area}{group}-{serial}'
    return f'{area}{sep}{group}{sep}{serial}'


def email(rng: random.Random) -> str:
    """Make an email-like string with unusual local parts, hosts and dots."""
    local = rng.choice(
        ['john', 'a.b', 'x_y+tag', "o'neil", 'ab/cd', 'ACCOUNTS', 'k.novak81', 'ü.ser', '1']
    )
    host = rng.choice(
        ['example', 'mail.example', 'corp-mail', 'xn--80ak6aa92e', 'пример', 'a.b', 'www']
    )
    tld = rng.choice(TLDS)
    dot = rng.choice(['.', '.', '.', '．', '。'])
    value = f'{local}@{host}{dot}{tld}'
    if rng.random() < 0.1:
        value = value.upper()
    if rng.random() < 0.1:
        value += '.'
    return value


def ip(rng: random.Random) -> str:
    """Make an IP-address-like string: IPv4, IPv6, CIDR and zone-id edge cases."""
    choices = [
        f'192.0.2.{rng.randint(0, 300)}',
        f'198.51.100.{rng.randint(0, 255)}/{rng.randint(0, 40)}',
        '203.0.113.07',
        '10.0.0.1/٢٤',
        '2001:db8::1',
        '2001:DB8:0:0:0:0:0:1',
        'fe80::1%eth0',
        '::ffff:192.0.2.1',
        '::ffff:0:192.0.2.1',
        '64:ff9b::192.0.2.33',
        '::',
        '::/0',
        '::1/128',
        '1:2:3:4:5:6:7::',
        '1::2::3',
        '2001:db8::/129',
        'FFFF::1',
        '::FFFF:1.2.3.4',
        '2001:0db8:85a3:0000:0000:8a2e:0370:7334',
        '1.2.3.4.5',
        '256.1.1.1',
        'a::b',
    ]
    return rng.choice(choices)


def bank(rng: random.Random) -> str:
    """Make a bank-account-like digit string, sometimes in non-ASCII digits."""
    n = ''.join(rng.choice(string.digits) for _ in range(rng.randint(6, 19)))
    if rng.random() < 0.1:
        digits = rng.choice(UNICODE_DIGITS)
        n = ''.join(digits[int(c)] for c in n)
    return n


def unicode_digits(rng: random.Random, value: str) -> str:
    """Replace the ASCII digits of ``value`` with one randomly chosen non-ASCII digit set."""
    digits = rng.choice(UNICODE_DIGITS)
    return ''.join(digits[int(c)] if c.isdigit() and c.isascii() else c for c in value)


MAKERS = {
    'CREDIT_CARD': card,
    'SSN': ssn,
    'BANK': bank,
    'IBAN': iban,
    'EMAIL': email,
    'IP': ip,
}


def _value(rng: random.Random, kind: str) -> str:
    if kind == 'PHONE':
        return rng.choice(PHONES)
    value = MAKERS[kind](rng)
    if kind in ('CREDIT_CARD', 'SSN') and rng.random() < 0.08:
        value = unicode_digits(rng, value)
    return value


def _sentence(rng: random.Random, kinds: list[str]) -> str:
    parts = []
    for kind in kinds:
        ctx = rng.choice(CONTEXT[kind])
        value = _value(rng, kind)
        glue = rng.choice([' ', ' ', ': ', ' is ', '\t', '\n', '', '_', ' — '])
        left = rng.choice(FILLER)
        right = rng.choice(FILLER + ['.', ',', '', 'x', 'é', 'д', '中', '%', '€'])
        parts.append(f'{left} {ctx}{glue}{value}{rng.choice(["", " ", ""])}{right}')
    return ' '.join(parts)


def texts(count: int = 700) -> list[dict[str, str]]:
    """The PII-ADV texts: one to three entities each, plus a few long multi-chunk documents."""
    rng = SeededRandom(SEED)
    kinds = sorted(CONTEXT)
    out = []
    for i in range(count):
        n = rng.choice([1, 1, 2, 3])
        out.append(
            {'id': f'adv-{i:03d}', 'text': _sentence(rng, [rng.choice(kinds) for _ in range(n)])}
        )
    for i in range(6):
        body = ' '.join(_sentence(rng, [rng.choice(kinds)]) for _ in range(90))
        out.append({'id': f'adv-long-{i}', 'text': body})
    out.append({'id': 'adv-empty-ish', 'text': '   '})
    out.append({'id': 'adv-start', 'text': '4111 1111 1111 1111'})
    out.append({'id': 'adv-ends', 'text': 'card 4111111111111111'})
    out.append({'id': 'adv-case', 'text': 'IBAN de89 3704 0044 0532 0130 00 and ſſn 078-05-1123 K'})
    return out


def validator_inputs() -> dict[str, list[str]]:
    """Return the seeded inputs for each validator, keyed by validator name."""
    rng = SeededRandom(SEED + 1)
    return {
        'luhn': [card(rng) for _ in range(400)]
        + [unicode_digits(rng, card(rng)) for _ in range(40)],
        'iban': [iban(rng).split(' days')[0] for _ in range(400)],
        'ssn': [ssn(rng) for _ in range(400)],
        'ip': [ip(rng) for _ in range(300)]
        + ['1.2.3.4/32', '1.2.3.4/33', '::1%', '::1%a%b', 'a:b:c:d:e:f:1.2.3.4', '::1.2.3.4/96'],
        'email': [email(rng) for _ in range(400)],
    }


def phone_inputs() -> list[str]:
    """Return the seeded phone-number inputs: bare, in context and several joined."""
    rng = SeededRandom(SEED + 2)
    out = []
    for value in PHONES:
        out.append(value)
        out.append(
            f'{rng.choice(FILLER)} {rng.choice(CONTEXT["PHONE"])} {value} {rng.choice(FILLER)}'
        )
    out.extend(' '.join(rng.choice(PHONES) for _ in range(rng.randint(1, 3))) for _ in range(150))
    return out
