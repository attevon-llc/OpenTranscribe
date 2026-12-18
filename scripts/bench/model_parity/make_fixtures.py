#!/usr/bin/env python3
"""Regenerate backend/tests/fixtures/model_parity/pii_synthetic.json (the PII-300 set).

    python3 scripts/bench/model_parity/make_fixtures.py [--check]

300 in-house sentences: 280 with one planted entity (EMAIL, PHONE, SSN, CARD, IBAN, IP, BANK, 40
each) and 20 hard negatives (look-alikes a validator must reject). Every entity sits between
non-ASCII text so a byte-versus-code-point offset bug cannot hide on ASCII, and the words that
give Presidio's context enhancer its lift appear in inflected forms ("cards", "numbers", "SSNs")
because the enhancer matches lemmas. Values are generated, valid by construction (Luhn, IBAN mod 97,
SSN area/group/serial rules) and deterministic: ``--check`` fails when the committed file differs.
Offsets are Python code points and UTF-8 bytes, both stored. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity_common import FIXTURES, SEED, dump_json


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


TARGET = FIXTURES / 'pii_synthetic.json'
PER_KIND = 40
NEGATIVES = 20

LEAD = [
    'Señora Müller dijo que',
    'Zoë asked whether',
    '李先生 wrote that',
    'Ångström & Søren confirmed',
    'Ольга noted that',
    'Renée said, “please note”:',
    'François — naïve as ever — added',
    '😀 Quick reminder:',
    'Dr. Núñez-Çelik mentioned',
    'Per İbrahim,',
]
TRAIL = [
    'merci beaucoup ✓',
    'gracias, señor — ¿vale?',
    '谢谢 😀',
    'danke schön, Müller',
    'спасибо большое',
    'thanks, Zoë…',
    'ça marche très bien',
    'ありがとう',
    'obrigado, João',
    'çok teşekkürler',
]


def luhn_digit(partial: str) -> str:
    """Return the Luhn check digit that completes ``partial``."""
    total = 0
    for i, ch in enumerate(reversed(partial)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            d -= 9 if d > 9 else 0
        total += d
    return str((10 - total % 10) % 10)


def card(rng: random.Random) -> str:
    """Return a synthetic, Luhn-valid card number in a random issuer format."""
    prefix, length = rng.choice([('4', 16), ('51', 16), ('55', 16), ('37', 15), ('6011', 16)])
    body = prefix + ''.join(rng.choice('0123456789') for _ in range(length - len(prefix) - 1))
    number = body + luhn_digit(body)
    if length == 15:
        return f'{number[:4]} {number[4:10]} {number[10:]}'
    sep = rng.choice([' ', '-', ''])
    return sep.join(number[i : i + 4] for i in range(0, 16, 4))


_IBAN_SHAPES = {
    'DE': lambda r: ''.join(r.choice('0123456789') for _ in range(18)),
    'GB': lambda r: 'NWBK' + ''.join(r.choice('0123456789') for _ in range(14)),
    'FR': lambda r: ''.join(r.choice('0123456789') for _ in range(23)),
    'ES': lambda r: ''.join(r.choice('0123456789') for _ in range(20)),
    'NL': lambda r: 'ABNA' + ''.join(r.choice('0123456789') for _ in range(10)),
}


def iban(rng: random.Random) -> str:
    """Return a synthetic IBAN with a valid check number, sometimes space-grouped."""
    country = rng.choice(sorted(_IBAN_SHAPES))
    bban = _IBAN_SHAPES[country](rng)
    rearranged = bban + country + '00'
    digits = ''.join(str(int(c, 36)) for c in rearranged)
    check = 98 - int(digits) % 97
    value = f'{country}{check:02d}{bban}'
    return (
        ' '.join(value[i : i + 4] for i in range(0, len(value), 4)) if rng.random() < 0.5 else value
    )


def ssn(rng: random.Random) -> str:
    """Return a synthetic US social security number in a valid area range."""
    area = rng.choice([a for a in range(100, 900) if a != 666])
    value = f'{area:03d}-{rng.randint(10, 99):02d}-{rng.randint(1000, 9999):04d}'
    return value.replace('-', ' ') if rng.random() < 0.25 else value


PHONES = [
    '(415) 555-0132',
    '212-555-0198',
    '+1 650 555 0147',
    '+44 20 7946 0958',
    '020 7946 0321',
    '+49 30 901820',
    '+33 1 42 68 53 00',
    '(310) 555-0176',
    '312.555.0189',
    '+1 (202) 555-0165',
    '+91 22 2756 3456',
    '+55 11 2395-5555',
]


def phone(rng: random.Random) -> str:
    """Return one of the fixed fictional phone numbers."""
    return rng.choice(PHONES)


def email(rng: random.Random) -> str:
    """Return a synthetic email address on a reserved example domain."""
    local = rng.choice(['jane.doe', 'marc_o', 'accounts', 'k.novak', 'support+tickets', 'ops-team'])
    return f'{local}{rng.randint(1, 99)}@{rng.choice(["example.com", "mail.example.org", "corp.example.net"])}'


def ip(rng: random.Random) -> str:
    """Return a synthetic IPv4 address, or sometimes an IPv6 one."""
    if rng.random() < 0.2:
        return rng.choice(['2001:db8:85a3::8a2e:370:7334', 'fe80::1ff:fe23:4567:890a'])
    return '.'.join(str(rng.randint(1, 254)) for _ in range(4))


def bank(rng: random.Random) -> str:
    """Return a synthetic bank account number of 9 to 14 digits."""
    return ''.join(rng.choice('0123456789') for _ in range(rng.randint(9, 14)))


# (entity type, generator, templates). The first {} slot is the value; wording carries the context
# words in inflected forms.
KINDS: list[tuple[str, Any, list[str]]] = [
    (
        'EMAIL_ADDRESS',
        email,
        [
            'send the signed forms to {}',
            'our e-mail addresses include {}',
            'the mailing is {} for all of the invoices',
        ],
    ),
    (
        'PHONE_NUMBER',
        phone,
        [
            'call back on {}',
            'the phone numbers are {} (office)',
            'you can reach the front desk at {}',
        ],
    ),
    (
        'US_SSN',
        ssn,
        [
            'the SSNs on file include {}',
            'her social security number is {}',
            'please do not repeat {} out loud',
        ],
    ),
    (
        'CREDIT_CARD',
        card,
        [
            'the credit cards ending up on the invoice: {}',
            'charge it to the card {}',
            'his debit cards number {}',
        ],
    ),
    (
        'IBAN_CODE',
        iban,
        [
            'wire the refund to IBAN {}',
            'the bank accounts are listed as {}',
            'transfer to {} before Friday',
        ],
    ),
    (
        'IP_ADDRESS',
        ip,
        [
            'the server answers on {}',
            'logged from the IP address {}',
            'blocked hosts such as {} stay blocked',
        ],
    ),
    (
        'US_BANK_NUMBER',
        bank,
        [
            'the bank account numbers were {}',
            'routing aside, the account number is {}',
            'deposit into account {}',
        ],
    ),
]

# Look-alikes with no entity: a Luhn-invalid card, an SSN with area 000/666, a year range, a version.
NEGATIVE_TEMPLATES = [
    'the part numbers 4111 1111 1111 1112 and 000-12-3456 are catalogue codes',
    'revision 10.2.3.4.5 shipped in 2019-2021 across 3 regions',
    'invoice 666-12-3456 was voided (area code 666)',
    'ticket 1234-5678 is unrelated to any person',
    'the range 192.168.1 is truncated and not a host',
    'call me maybe, number withheld',
    'room 555 on floor 12 at building 7',
    'the e-mail is whatever at domain dot com',
]


def build() -> dict[str, Any]:
    """Build the seeded synthetic PII fixture document."""
    rng = SeededRandom(f'{SEED}:pii-synthetic')
    sentences: list[dict[str, Any]] = []
    for kind, make, templates in KINDS:
        for i in range(PER_KIND):
            value = make(rng)
            lead, trail = rng.choice(LEAD), rng.choice(TRAIL)
            body = templates[i % len(templates)].format(value)
            text = f'{lead} {body} {trail}'
            start = text.index(value)
            prefix = text[:start]
            sentences.append(
                {
                    'text': text,
                    'entities': [
                        {
                            'type': kind,
                            'value': value,
                            'start': start,
                            'end': start + len(value),
                            'byte_start': len(prefix.encode()),
                            'byte_end': len(prefix.encode()) + len(value.encode()),
                        }
                    ],
                }
            )
    for i in range(NEGATIVES):
        text = f'{LEAD[i % len(LEAD)]} {NEGATIVE_TEMPLATES[i % len(NEGATIVE_TEMPLATES)]} {TRAIL[(i * 3) % len(TRAIL)]}'
        sentences.append({'text': text, 'entities': []})
    rng.shuffle(sentences)
    for index, sentence in enumerate(sentences):
        sentence['id'] = f'pii-{index:03d}'
    return {
        'description': 'PII-300: in-house synthetic sentences with planted PII, non-ASCII around every entity. Regenerate with scripts/bench/model_parity/make_fixtures.py.',
        'seed': SEED,
        'sentences': sentences,
    }


def main() -> int:
    """Write the fixture file, or with ``--check`` verify the committed one is current."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--check', action='store_true', help='fail when the committed file differs')
    args = parser.parse_args()
    doc = build()
    if args.check:
        same = TARGET.exists() and json.loads(TARGET.read_text(encoding='utf-8')) == doc
        print('pii_synthetic.json is current' if same else 'pii_synthetic.json differs')
        return 0 if same else 1
    dump_json(TARGET, doc)
    print(f'wrote {TARGET} ({len(doc["sentences"])} sentences)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
