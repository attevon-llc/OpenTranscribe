#!/usr/bin/env python3
"""Speaker attribute labels (sex) for the bank's participants: build once, verify, never overwrite.

    backend/venv/bin/python scripts/bench/speaker_bank/attributes.py build    # write the two files
    backend/venv/bin/python scripts/bench/speaker_bank/attributes.py verify   # recompute and compare
    backend/venv/bin/python scripts/bench/speaker_bank/bank.py verify --write-manifest   # then pin them

Output: ``<bank>/labels/attributes/<dataset>.participants.jsonl``, one line per participant that
speaks in the dataset's reference RTTMs (``participant_id``, ``sex`` ``M``/``F``/null, ``source``,
``source_sha256``, ``excluded``). Sources (the plan's section 2.4):

- AMI ``participants.xml``, attribute ``sex``. A participant id the XML has no row for (the 40
  ``TS`` meeting ids such as ``MTD009PM``) takes the first letter of the global id, AMI's own
  coding, and says so in ``source`` (``global_id_letter``).
- ICSI ``speakers.xml``, attribute ``gender`` (``Male``/``male``/...). No gender means excluded;
  ICSI's tag letter is never used.

The files are written through ``store.publish``: an existing file with other bytes is an error.
The sex is the corpus metadata, not a judgement of anyone's voice. AMI and ICSI are CC BY 4.0
(``/mnt/nas/datasets/speech/README.md``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from defusedxml.ElementTree import fromstring as xml_from_string

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.schema import BANK_ATTRIBUTES_SCHEMA

from speaker_bank import catalog, labels, store
from speaker_bank.errors import BankError

SOURCES = {
    'ami': Path(
        '/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/'
        'corpusResources/participants.xml'
    ),
    'icsi': Path('/mnt/nas/opentranscribe-benchmarks/icsi/ICSI_plus_NXT/ICSIplus/speakers.xml'),
}
SOURCE_NAMES = {'ami': 'participants.xml', 'icsi': 'speakers.xml'}
_NITE_ID = '{http://nite.sourceforge.net/}id'
_ICSI_GENDER = {'male': 'M', 'female': 'F'}


def read_ami_sex(xml: bytes) -> dict[str, str]:
    """``{participant id: 'M'|'F'}`` from AMI ``participants.xml``; any other value is an error."""
    out: dict[str, str] = {}
    for element in xml_from_string(xml).iter('participant'):
        pid, sex = element.get(_NITE_ID), element.get('sex')
        if pid is None:
            continue
        if sex not in ('M', 'F'):
            raise BankError(f'participants.xml: {pid} has sex {sex!r}, expected M or F')
        out[pid] = sex
    return out


def read_icsi_sex(xml: bytes) -> dict[str, str | None]:
    """``{tag: 'M'|'F'|None}`` from ICSI ``speakers.xml``; no gender stays ``None``."""
    out: dict[str, str | None] = {}
    for element in xml_from_string(xml).iter('speaker'):
        tag, gender = element.get('tag'), element.get('gender')
        if tag is None:
            continue
        if gender is None:
            out[tag] = None
        elif gender.lower() in _ICSI_GENDER:
            out[tag] = _ICSI_GENDER[gender.lower()]
        else:
            raise BankError(f'speakers.xml: {tag} has gender {gender!r}, expected Male or Female')
    return out


def build_rows(
    dataset: str, reference_ids: list[str], lookup: dict[str, Any], source_sha256: str
) -> list[dict[str, Any]]:
    """One row per reference participant, sorted by id, with the rule that gave its sex."""
    rows = []
    for label in sorted(set(reference_ids)):
        sex: str | None = lookup.get(label)
        source = SOURCE_NAMES[dataset]
        excluded = None
        if sex is None and dataset == 'ami' and label[:1] in ('F', 'M'):
            sex, source = label[0], 'global_id_letter'
        if sex is None:
            source = 'none'
            excluded = (
                'no row in participants.xml and the global id does not start with F or M'
                if dataset == 'ami'
                else 'no gender in speakers.xml'
            )
        rows.append(
            {
                'schema': BANK_ATTRIBUTES_SCHEMA,
                'dataset': dataset,
                'participant_id': labels.participant(dataset, '', label)[0],
                'sex': sex,
                'source': source,
                'source_sha256': source_sha256,
                'excluded': excluded,
            }
        )
    return rows


def write(layout: store.Layout, dataset: str, rows: list[dict[str, Any]]) -> bool:
    """Publish the dataset's file; ``False`` when identical bytes were already there."""
    return bool(store.publish(layout, layout.attributes(dataset), store.dump_jsonl(rows)))


def load(layout: store.Layout, dataset: str) -> dict[str, str]:
    """``{participant_id: 'M'|'F'}`` of the written file; excluded participants are absent."""
    path = layout.attributes(dataset)
    if not path.is_file():
        raise BankError(
            f'{path} is missing: run `backend/venv/bin/python scripts/bench/speaker_bank/attributes.py build`'
        )
    return {
        r['participant_id']: r['sex']
        for r in store.parse_jsonl(path.read_bytes())
        if r['sex'] is not None
    }


def _lookup(dataset: str, xml: bytes) -> dict[str, Any]:
    return read_ami_sex(xml) if dataset == 'ami' else read_icsi_sex(xml)


def reference_ids(dataset: str) -> list[str]:
    """Every speaker label in the dataset's reference RTTMs (from the catalog; no second inventory)."""
    ids: set[str] = set()
    for rec in catalog.load_catalog().values():
        if rec.dataset == dataset:
            ids.update(t.speaker for t in labels.parse_rttm(rec.reference_rttm.read_text()))
    return sorted(ids)


def verify_dataset(layout: store.Layout, dataset: str, ids: list[str], source: Path) -> list[str]:
    """Problems between the written file and a rebuild from ``source`` (empty = identical)."""
    path = layout.attributes(dataset)
    if not path.is_file():
        return [f'MISSING {layout.relative(path)}']
    xml = source.read_bytes()
    expected = store.dump_jsonl(
        build_rows(dataset, ids, _lookup(dataset, xml), store.sha256_bytes(xml))
    )
    actual = path.read_bytes()
    if actual == expected:
        return []
    old = {r['participant_id']: r for r in store.parse_jsonl(actual)}
    new = {r['participant_id']: r for r in store.parse_jsonl(expected)}
    problems = [f'{dataset}: source_sha256 or rows differ from {source}']
    problems += [
        f'{dataset}: {pid} differs'
        for pid in sorted(old.keys() & new.keys())
        if old[pid] != new[pid]
    ]
    problems += [f'{dataset}: {pid} is not in the file' for pid in sorted(new.keys() - old.keys())]
    problems += [
        f'{dataset}: {pid} is not a reference speaker' for pid in sorted(old.keys() - new.keys())
    ]
    return problems


def _summary(rows: list[dict[str, Any]]) -> str:
    kept = [r for r in rows if r['sex']]
    by_rule: dict[str, int] = {}
    for r in rows:
        by_rule[r['source']] = by_rule.get(r['source'], 0) + 1
    excluded = [r['participant_id'] for r in rows if r['sex'] is None]
    return (
        f'{len(rows)} participants, {sum(r["sex"] == "M" for r in kept)} M, '
        f'{sum(r["sex"] == "F" for r in kept)} F, by rule {by_rule}, excluded {excluded}'
    )


def cmd_build(args: argparse.Namespace) -> int:
    """Build and write the attribute rows for each requested dataset."""
    layout = store.Layout((args.root or store.default_root()).resolve())
    for dataset in args.dataset:
        xml = SOURCES[dataset].read_bytes()
        rows = build_rows(
            dataset, reference_ids(dataset), _lookup(dataset, xml), store.sha256_bytes(xml)
        )
        written = write(layout, dataset, rows)
        print(f'{dataset}: {"written" if written else "already there"}: {_summary(rows)}')
    print('pin them with: bank.py verify --write-manifest')
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Verify the stored attribute rows of each requested dataset against their sources."""
    layout = store.Layout((args.root or store.default_root()).resolve())
    problems = []
    for dataset in args.dataset:
        problems += verify_dataset(layout, dataset, reference_ids(dataset), SOURCES[dataset])
    for line in problems:
        print(line, file=sys.stderr)
    if not problems:
        print(f'attributes verified for {", ".join(args.dataset)}')
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run the build or verify subcommand."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        '--root', type=Path, help='bank root (default: <main checkout>/benchmark/speaker_bank)'
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name, func in (('build', cmd_build), ('verify', cmd_verify)):
        sp = sub.add_parser(name)
        sp.add_argument('--dataset', action='append', choices=sorted(SOURCES))
        sp.set_defaults(func=func)
    args = ap.parse_args(argv)
    args.dataset = args.dataset or sorted(SOURCES)
    try:
        return int(args.func(args))
    except BankError as exc:
        print(f'attributes: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
