"""Scaffold for the signing tests: a fake `cosign` on PATH plus the real scripts it signs with.

The real `scripts/lib/image-signing.sh` is exercised unchanged; only the `cosign` executable on
`PATH` is replaced, by `_fake_cosign_bin.py`, which accepts exactly the flags of the pinned
v3.1.6 release and logs every argument vector (one record per call). Its behaviour is steered by
environment variables:

* `FAKE_COSIGN_VERSION`   `GitVersion` printed by `cosign version` (default: the pinned one)
* `FAKE_COSIGN_PUBKEY`    printed by `cosign public-key --key ...` (default: the committed test key)
* `FAKE_COSIGN_SIGN_RC`   exit code of `sign`, `attest` and `sign-blob` (default 0)
* `FAKE_COSIGN_VERIFY_RC` exit code of `verify` and `verify-attestation` (default 0)
* `FAKE_COSIGN_VERIFY_FAIL_REF`  only a verify of this exact ref fails (default none)
* `FAKE_COSIGN_VERIFY_KEYS`      comma list of public key FILE NAMES that verify; others fail
"""

from __future__ import annotations

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB_DIR = REPO_ROOT / "scripts" / "lib"
IMAGE_SIGNING_SH = LIB_DIR / "image-signing.sh"
COSIGN_PIN = LIB_DIR / "cosign.pin"
FAKE_COSIGN_BIN = Path(__file__).with_name("_fake_cosign_bin.py")
COSIGN_FLAGS = Path(__file__).with_name("_cosign_v3_1_6_flags.json")

TEST_PUBKEY = "-----BEGIN PUBLIC KEY-----\nTESTKEYTESTKEYTESTKEY\n-----END PUBLIC KEY-----\n"
RECORD_END = "<<<COSIGN-END>>>"


def install_fake_cosign(
    bin_dir: Path, work_dir: Path, pin: Path, default_pubkey: Path
) -> dict[str, str]:
    """Put the fake `cosign` on `bin_dir`; return the env entries it needs."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    fake = bin_dir / "cosign"
    shutil.copy(FAKE_COSIGN_BIN, fake)
    fake.chmod(0o755)
    log = work_dir / "cosign.log"
    log.write_text("")
    return {
        "FAKE_COSIGN_LOG": str(log),
        "FAKE_COSIGN_FLAGS": str(COSIGN_FLAGS),
        "FAKE_COSIGN_PIN": str(pin),
        "FAKE_COSIGN_DEFAULT_PUBKEY": str(default_pubkey),
    }


def install_signing_support(
    repo: Path, bin_dir: Path, *, with_cosign: bool = True
) -> dict[str, str]:
    """Put the real library, pin and a test public key into `repo`; fake cosign on `bin_dir`.

    Returns the env entries the fake needs. The key's private half does not exist: the fake
    prints TEST_PUBKEY for `cosign public-key`, which is what the preflight compares.
    """
    lib_dir = repo / "scripts" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(IMAGE_SIGNING_SH, lib_dir / "image-signing.sh")
    shutil.copy(COSIGN_PIN, lib_dir / "cosign.pin")
    keys = repo / "security" / "keys"
    keys.mkdir(parents=True, exist_ok=True)
    (keys / "cosign.pub").write_text(TEST_PUBKEY)

    bin_dir.mkdir(parents=True, exist_ok=True)
    env = install_fake_cosign(bin_dir, bin_dir.parent, lib_dir / "cosign.pin", keys / "cosign.pub")
    if not with_cosign:
        (bin_dir / "cosign").unlink()
    return env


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
