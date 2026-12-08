#!/usr/bin/env python3
"""Write the synthetic Whisper's tokenizer in CrisperWhisper's layout (the test fixture beside it).

CrisperWhisper (nyralabs/CrisperWhisper @ 5a513ffabb3429bb61da3521c4e24fbd33ec3e7c) ships no
tokenizer.json, only the slow tokenizer's files, and retokenized Whisper so a space is always its
own token: its vocab.json has no space-prefixed word token (only the bare space, id 220), its
merges.txt no merge with one, and the ids of the removed tokens are holes. Its
tokenizer_config.json declares added tokens at explicit ids, two of them non-special fillers:
``[UM]`` in a hole and ``[v_sp_1]`` at the id of a BPE token that stays in vocab.json.

This script applies the same edits to ../model/tokenizer.json and writes vocab.json, merges.txt
and tokenizer_config.json here. Standard library only; run it from anywhere:

    python3 engine/crates/ot-whisper/tests/fixtures/synth/crisper/make_layout.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPACE = "Ġ"


def main() -> None:
    """Write the three files."""
    fast = json.loads((HERE.parent / "model" / "tokenizer.json").read_text(encoding="utf-8"))
    vocab = {
        token: i
        for token, i in fast["model"]["vocab"].items()
        if token == SPACE or not token.startswith(SPACE)
    }
    holes = sorted(set(fast["model"]["vocab"].values()) - set(vocab.values()))
    merges = [
        f"{a} {b}"
        for a, b in fast["model"]["merges"]
        if not a.startswith(SPACE) and not b.startswith(SPACE)
    ]
    added = {
        str(t["id"]): {
            "content": t["content"],
            "lstrip": t["lstrip"],
            "normalized": t["normalized"],
            "rstrip": t["rstrip"],
            "single_word": t["single_word"],
            "special": t["special"],
        }
        for t in fast["added_tokens"]
    }
    filler = {"lstrip": False, "normalized": True, "rstrip": False, "single_word": False}
    added[str(holes[0])] = {"content": "[UM]", **filler, "special": False}
    added[str(vocab["on"])] = {"content": "[v_sp_1]", **filler, "special": False}
    config = {
        "add_prefix_space": False,
        "added_tokens_decoder": dict(sorted(added.items(), key=lambda kv: int(kv[0]))),
        "tokenizer_class": "WhisperTokenizer",
    }
    (HERE / "vocab.json").write_text(json.dumps(vocab, ensure_ascii=False) + "\n", encoding="utf-8")
    (HERE / "merges.txt").write_text(
        "#version: 0.2\n" + "\n".join(merges) + "\n", encoding="utf-8"
    )
    (HERE / "tokenizer_config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
