"""Print the NVIDIA GPU device nodes an OCI runtime spec lets its container open.

Reads a runc config.json on stdin (the spec the NVIDIA runtime handed to runc, after it added the
card it injected) and prints one line per device-cgroup rule that allows reading or writing an
NVIDIA GPU node, "195:<minor>" (major 195 is the NVIDIA driver's; minors 254 and 255 are the
modeset and control nodes every CUDA container gets, not a card). A wildcard rule that allows
reading or writing prints "all". The kernel enforces these rules whatever device nodes the
container's /dev holds, so this is what the container can use
(https://docs.kernel.org/admin-guide/cgroup-v1/devices.html; OCI runtime spec, "Allowed Device
list": https://github.com/opencontainers/runtime-spec/blob/main/config-linux.md#allowed-device-list).
Called by lib/gpu.sh for the engine pod; tested in test_helm_scripts.py.
"""

from __future__ import annotations

import json
import sys
from typing import Any

NVIDIA_MAJOR = 195
SHARED_MINORS = (254, 255)


def gpu_rules(spec: dict[str, Any]) -> list[str]:
    """Return "195:<minor>" per allowed card rule, "all" per allowing wildcard rule."""
    rules = spec.get('linux', {}).get('resources', {}).get('devices', [])
    found = []
    for rule in rules:
        access = str(rule.get('access', 'rwm'))
        if not rule.get('allow') or not ({'r', 'w'} & set(access)):
            continue
        kind, major, minor = rule.get('type', 'a'), rule.get('major'), rule.get('minor')
        wildcard = kind in ('a', None) or major in (None, -1)
        if wildcard or (kind == 'c' and major == NVIDIA_MAJOR and minor in (None, -1)):
            found.append('all')
        elif kind == 'c' and major == NVIDIA_MAJOR and minor not in SHARED_MINORS:
            found.append(f'{NVIDIA_MAJOR}:{minor}')
    return found


def main() -> int:
    """Read the spec on stdin and print its card rules, one per line."""
    for line in gpu_rules(json.load(sys.stdin)):
        sys.stdout.write(f'{line}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
