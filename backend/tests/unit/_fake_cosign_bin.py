#!/usr/bin/env python3
"""The `cosign` executable the signing tests put on PATH.

It behaves like the pinned cosign v3.1.6 where the scripts depend on it: it knows exactly the
flags that release has per subcommand (`_cosign_v3_1_6_flags.json`, from `cosign <cmd> --help`)
and exits 1 on any other, like cobra does, so a misspelled or removed flag turns a test red.
It also refuses what the real binary refuses and the scripts must never rely on: signing without
`--key` (that would start a keyless OIDC flow), a missing `COSIGN_PASSWORD`, and
`sign-blob` without `--bundle` (cosign v3 rejects `--output-signature` alone).

Every call is appended to $FAKE_COSIGN_LOG (one argument per line, then a record separator).
Behaviour is steered by the environment, see `_fake_cosign.py`.

A key file whose first line is `fake-cosign-key:openssl:<path>` stands for a cosign key pair backed
by the openssl key at <path>: `public-key` prints its public half and `sign-blob` really signs
(ECDSA over SHA-256, base64 in the bundle, as in a cosign bundle's `messageSignature`).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

RECORD_END = "<<<COSIGN-END>>>"
FLAGS = json.loads(Path(os.environ["FAKE_COSIGN_FLAGS"]).read_text())


def die(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(code)


def parse(command: str, args: list[str]) -> tuple[dict[str, str], list[str]]:
    spec = FLAGS[command]
    values, booleans = set(spec["value"]), set(spec["bool"])
    seen: dict[str, str] = {}
    positional: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if not arg.startswith("-") or arg == "-":
            positional.append(arg)
            continue
        name, has_value, value = arg.lstrip("-").partition("=")
        if name in booleans:
            seen[name] = value if has_value else "true"
        elif name in values:
            if not has_value:
                if i >= len(args):
                    die(f"flag needs an argument: {arg}")
                value = args[i]
                i += 1
            seen[name] = value
        else:
            die(f"unknown flag: {arg}")
    return seen, positional


def openssl_key(key_file: str) -> str | None:
    try:
        first = Path(key_file).read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    prefix = "fake-cosign-key:openssl:"
    return first[len(prefix) :] if first.startswith(prefix) else None


def need_key_and_password(flags: dict[str, str]) -> str:
    if "key" not in flags:
        die("no --key: cosign would start a keyless (OIDC) signing flow")
    if "COSIGN_PASSWORD" not in os.environ:
        die("reading password for key: no terminal and COSIGN_PASSWORD is not set")
    return flags["key"]


def main() -> int:
    args = sys.argv[1:]
    with open(os.environ["FAKE_COSIGN_LOG"], "a") as log:
        log.write("".join(f"{a}\n" for a in args) + RECORD_END + "\n")
    if not args:
        die("no subcommand")
    command, rest = args[0], args[1:]
    if command not in FLAGS:
        die(f"unknown command: {command}")
    flags, positional = parse(command, rest)

    if command == "version":
        version = os.environ.get("FAKE_COSIGN_VERSION")
        if version is None:
            pin = Path(os.environ["FAKE_COSIGN_PIN"]).read_text().splitlines()
            version = next(ln.split("=", 1)[1] for ln in pin if ln.startswith("version="))
        print(f"cosign: banner\nGitVersion:    {version}")
        return 0

    if command == "public-key":
        key = need_key_and_password(flags)
        if (real := openssl_key(key)) is not None:
            return subprocess.run(
                ["openssl", "pkey", "-in", real, "-pubout"], check=False
            ).returncode
        sys.stdout.write(
            os.environ.get(
                "FAKE_COSIGN_PUBKEY", Path(os.environ["FAKE_COSIGN_DEFAULT_PUBKEY"]).read_text()
            )
        )
        return 0

    if command in {"sign", "attest"}:
        need_key_and_password(flags)
        if len(positional) != 1:
            die("expected exactly one image reference")
        if command == "attest" and not {"type", "predicate"} <= flags.keys():
            die("attest needs --type and --predicate")
        return int(os.environ.get("FAKE_COSIGN_SIGN_RC", "0"))

    if command == "sign-blob":
        key = need_key_and_password(flags)
        if "bundle" not in flags:
            die("must specify --bundle with --new-bundle-format")
        if len(positional) != 1:
            die("expected exactly one file")
        rc = int(os.environ.get("FAKE_COSIGN_SIGN_RC", "0"))
        if rc != 0:
            return rc
        real = openssl_key(key)
        signature = b"fake-signature"
        if real is not None:
            signature = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", real, positional[0]],
                capture_output=True,
                check=True,
            ).stdout
        bundle = {"messageSignature": {"signature": base64.b64encode(signature).decode()}}
        Path(flags["bundle"]).write_text(json.dumps(bundle))
        return 0

    # verify / verify-attestation
    if "key" not in flags:
        die("verification needs --key")
    if len(positional) != 1:
        die("expected exactly one image reference")
    ref = positional[0]
    failing = os.environ.get("FAKE_COSIGN_VERIFY_FAIL_REF")
    # Only the keys named here verify; unset means every key does (see FAKE_COSIGN_VERIFY_KEYS).
    accepted = os.environ.get("FAKE_COSIGN_VERIFY_KEYS")
    if accepted is not None and Path(flags["key"]).name not in accepted.split(","):
        die("no matching signatures")
    if failing and ref == failing:
        die("no signatures found")
    rc = int(os.environ.get("FAKE_COSIGN_VERIFY_RC", "0"))
    if rc != 0:
        die("no matching signatures", rc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
