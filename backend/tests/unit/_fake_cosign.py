"""A fake `cosign` for the image-signing tests, plus the scaffold the real scripts need.

The real `scripts/lib/image-signing.sh` is exercised unchanged; only the `cosign` executable on
`PATH` is replaced. It logs every argument vector (one record per call) so a test can assert
what was signed and how, and its behaviour is steered by environment variables:

* `FAKE_COSIGN_VERSION`   `GitVersion` printed by `cosign version` (default: the pinned one)
* `FAKE_COSIGN_PUBKEY`    printed by `cosign public-key --key ...` (default: the committed test key)
* `FAKE_COSIGN_SIGN_RC`   exit code of `sign` and `attest` (default 0)
* `FAKE_COSIGN_VERIFY_RC` exit code of `verify` and `verify-attestation` (default 0)
* `FAKE_COSIGN_VERIFY_FAIL_REF`  only a verify of this exact ref fails (default none)
"""

from __future__ import annotations

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB_DIR = REPO_ROOT / "scripts" / "lib"
IMAGE_SIGNING_SH = LIB_DIR / "image-signing.sh"
COSIGN_PIN = LIB_DIR / "cosign.pin"
SIGNING_CONFIG = REPO_ROOT / "security" / "keys" / "signing-config.json"

TEST_PUBKEY = "-----BEGIN PUBLIC KEY-----\nTESTKEYTESTKEYTESTKEY\n-----END PUBLIC KEY-----\n"
RECORD_END = "<<<COSIGN-END>>>"

FAKE_COSIGN = f"""#!/bin/bash
{{
  for arg in "$@"; do printf '%s\\n' "$arg"; done
  printf '%s\\n' '{RECORD_END}'
}} >> "${{FAKE_COSIGN_LOG:?}}"

case "$1" in
  version)
    printf 'cosign: banner\\nGitVersion:    %s\\n' "${{FAKE_COSIGN_VERSION:-$(sed -n 's/^version=//p' "${{FAKE_COSIGN_PIN:?}}")}}"
    exit 0 ;;
  public-key)
    printf '%s' "${{FAKE_COSIGN_PUBKEY-$(cat "${{FAKE_COSIGN_DEFAULT_PUBKEY:?}}")}}"
    exit 0 ;;
  sign|attest)
    exit "${{FAKE_COSIGN_SIGN_RC:-0}}" ;;
  verify|verify-attestation)
    last="${{@: -1}}"
    if [[ -n "${{FAKE_COSIGN_VERIFY_FAIL_REF:-}}" && "$last" == "$FAKE_COSIGN_VERIFY_FAIL_REF" ]]; then
      echo "Error: no signatures found" >&2; exit 1
    fi
    if [[ "${{FAKE_COSIGN_VERIFY_RC:-0}}" != "0" ]]; then
      echo "Error: no matching signatures" >&2
    fi
    exit "${{FAKE_COSIGN_VERIFY_RC:-0}}" ;;
esac
exit 0
"""


def install_signing_support(
    repo: Path, bin_dir: Path, *, with_cosign: bool = True
) -> dict[str, str]:
    """Put the real library, pin, config and a test public key into `repo`; fake cosign on `bin_dir`.

    Returns the env entries the fake needs. The key's private half does not exist: the fake
    prints TEST_PUBKEY for `cosign public-key`, which is what the preflight compares.
    """
    lib_dir = repo / "scripts" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(IMAGE_SIGNING_SH, lib_dir / "image-signing.sh")
    shutil.copy(COSIGN_PIN, lib_dir / "cosign.pin")
    keys = repo / "security" / "keys"
    keys.mkdir(parents=True, exist_ok=True)
    shutil.copy(SIGNING_CONFIG, keys / "signing-config.json")
    (keys / "cosign.pub").write_text(TEST_PUBKEY)

    bin_dir.mkdir(parents=True, exist_ok=True)
    if with_cosign:
        fake = bin_dir / "cosign"
        fake.write_text(FAKE_COSIGN)
        fake.chmod(0o755)

    log = bin_dir.parent / "cosign.log"
    log.write_text("")
    return {
        "FAKE_COSIGN_LOG": str(log),
        "FAKE_COSIGN_PIN": str(lib_dir / "cosign.pin"),
        "FAKE_COSIGN_DEFAULT_PUBKEY": str(keys / "cosign.pub"),
    }


def read_cosign_calls(log: str | Path) -> list[list[str]]:
    """The recorded cosign argument vectors, one list per call."""
    calls: list[list[str]] = []
    current: list[str] = []
    for line in Path(log).read_text().splitlines():
        if line == RECORD_END:
            calls.append(current)
            current = []
        else:
            current.append(line)
    return calls
