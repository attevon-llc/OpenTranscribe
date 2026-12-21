#!/usr/bin/env python3
"""Compose/chart parity: the rendered chart against the resolved compose `standard` chain.

Every service of the chain has a workload or a reasoned exemption; third-party image references are
equal; first-party repositories are equal and the chart's tag is VERSION; the engine pod's init
script is the compose minio-init entrypoint (whitespace-normalised: the chart copy went through shfmt,
and compose writes "$$" for "$"); the engine pod's link-models script runs the same
engine_link_shared_models as scripts/lib/engine-overlay.sh (the --fresh compose stack's model links).

Inputs are files, so the unit test runs it on fixtures with no Helm and no Docker:
    helm template ot deploy/helm/opentranscribe > rendered.yaml
    docker compose -f docker-compose.yml -f deploy/compose/docker-compose.prod.yml config --format json
    plus files/minio-init.sh, files/link-shared-models.sh and scripts/lib/engine-overlay.sh
Exit: 0 parity, 1 a finding (each printed), 2 usage.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

#: Compose service -> chart component (inventory/kubernetes.md section 2).
WORKLOADS: dict[str, str] = {
    'postgres': 'postgres',
    'minio': 'minio',
    'redis': 'redis',
    'opensearch': 'opensearch',
    'backend': 'api',
    'celery-worker': 'worker-gpu',
    'celery-download-worker': 'worker-download',
    'celery-cpu-worker': 'worker-cpu',
    'celery-redaction': 'worker-redaction',
    'celery-cloud-asr-worker': 'worker-cloud-asr',
    'celery-nlp-worker': 'worker-nlp',
    'celery-embedding-worker': 'worker-embedding',
    'celery-beat': 'beat',
    'internal-rpc': 'internal-rpc',
    'ot-engine': 'engine',
    'frontend': 'frontend',
    'flower': 'flower',
    'docs': 'docs',
}
#: Compose services with no workload, each with its reason (rows 3, 6 and 16).
EXEMPT: dict[str, str] = {
    'minio-init': 'init container archive-credentials of the engine pod',
    'migrate': 'init container migrate of the API pod',
    'celery-worker-gpu-scaled': 'profile gpu-scale only; replicas.workerGpu does its job',
}
FIRST_PARTY = re.compile(r'^(?:docker\.io/)?(davidamacey/opentranscribe-[a-z-]+):([\w.-]+)$')
WORKLOAD_KINDS = {'Deployment', 'StatefulSet', 'DaemonSet', 'Job'}
LINK_FUNCTION = 'engine_link_shared_models'


def normalise_image(ref: str) -> str:
    """Drop Docker's default registry prefix, which names the same image."""
    for prefix in ('docker.io/library/', 'docker.io/'):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref


def shell_words(text: str) -> str:
    """The script with comment lines and every whitespace character removed."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith('#')]
    return re.sub(r'\s+', '', '\n'.join(lines))


def shell_function(text: str, name: str) -> str:
    """The text of the top-level function NAME, from `NAME() {` to its closing `}`; '' if absent."""
    match = re.search(rf'^{re.escape(name)}\(\) \{{\n.*?^\}}$', text, flags=re.M | re.S)
    return match.group(0) if match else ''


def check_link_models(chart_script: str, overlay: str) -> list[str]:
    """The chart's link-models script must run the compose host's linking function unchanged."""
    chart_fn = shell_function(chart_script, LINK_FUNCTION)
    compose_fn = shell_function(overlay, LINK_FUNCTION)
    if not chart_fn or not compose_fn:
        return [
            f'link-models: {LINK_FUNCTION} is missing from the chart script or engine-overlay.sh'
        ]
    if shell_words(chart_fn) != shell_words(compose_fn):
        return [
            f'link-models: files/link-shared-models.sh {LINK_FUNCTION} differs from engine-overlay.sh'
        ]
    return []


def chart_workloads(rendered: str) -> dict[str, set[str]]:
    """Component label -> every container image of that workload."""
    found: dict[str, set[str]] = {}
    for doc in yaml.safe_load_all(rendered):
        if not doc or doc.get('kind') not in WORKLOAD_KINDS:
            continue
        component = doc['metadata'].get('labels', {}).get('app.kubernetes.io/component', '')
        spec = doc['spec']['template']['spec']
        containers = spec.get('initContainers', []) + spec.get('containers', [])
        found.setdefault(component, set()).update(normalise_image(c['image']) for c in containers)
    return found


def check(rendered: str, compose: dict, version: str, chart_script: str) -> list[str]:
    """Return every parity finding; empty means parity."""
    findings: list[str] = []
    services: dict = compose.get('services', {})
    workloads = chart_workloads(rendered)
    for name, svc in sorted(services.items()):
        if name in EXEMPT:
            continue
        component = WORKLOADS.get(name)
        if component is None:
            findings.append(f'{name}: no workload and no exemption')
            continue
        images = workloads.get(component)
        if images is None:
            findings.append(f"{name}: the chart renders no workload '{component}'")
            continue
        want = normalise_image(svc.get('image', ''))
        first = FIRST_PARTY.match(want)
        if first:
            repo = first.group(1)
            tags = {
                m.group(2) for i in images if (m := FIRST_PARTY.match(i)) and m.group(1) == repo
            }
            if not tags:
                findings.append(f"{name}: no {repo} image in workload '{component}'")
            elif tags != {version}:
                findings.append(f'{name}: {repo} tag {sorted(tags)} is not {version}')
        elif want not in images:
            findings.append(f"{name}: {want} not in workload '{component}' ({sorted(images)})")
    init = services.get('minio-init', {}).get('entrypoint') or []
    compose_script = init[-1].replace('$$', '$') if init else ''
    if shell_words(compose_script) != shell_words(chart_script):
        findings.append('minio-init: files/minio-init.sh differs from the compose entrypoint')
    return findings


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, run the check, print findings."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--rendered', type=Path, required=True, help='helm template output')
    parser.add_argument('--compose', type=Path, required=True, help='compose config JSON')
    parser.add_argument('--version', required=True, help='VERSION, e.g. v0.7.0')
    parser.add_argument('--minio-init', type=Path, required=True, help='chart files/minio-init.sh')
    parser.add_argument(
        '--link-models', type=Path, required=True, help='chart files/link-shared-models.sh'
    )
    parser.add_argument(
        '--engine-overlay', type=Path, required=True, help='scripts/lib/engine-overlay.sh'
    )
    args = parser.parse_args(argv)
    findings = check(
        args.rendered.read_text(),
        json.loads(args.compose.read_text()),
        args.version,
        args.minio_init.read_text(),
    ) + check_link_models(args.link_models.read_text(), args.engine_overlay.read_text())
    for finding in findings:
        print(f'parity: {finding}', file=sys.stderr)
    if not findings:
        print('parity: every standard-chain service has a workload or an exemption; images agree')
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main())
