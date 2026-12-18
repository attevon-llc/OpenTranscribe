---
title: "Visual regression baselines"
description: "Visual regression baselines"
---

Part of [developer-guide/testing](./testing.md).

## Visual regression baselines

`backend/tests/e2e/test_visual_regression.py` takes a full-page screenshot of five
surfaces (gallery, file detail, speakers, the Settings modal, the chat trace panel) in
both light and dark themes, and compares each against a committed PNG under
`backend/tests/e2e/__screenshots__/`. A run fails when more than `DIFF_TOLERANCE`
(0.50%) of pixels differ.

### Refreshing a baseline: use the script

```bash
./scripts/test/e2e/update-visual-baselines.sh --reason "settings modal redesign"

# one surface only — the usual case
./scripts/test/e2e/update-visual-baselines.sh --reason "trace rows regrouped" --surface chat_trace

# non-interactive (a backgrounded shell has no tty to confirm on)
./scripts/test/e2e/update-visual-baselines.sh --reason "..." --yes

./scripts/test/e2e/update-visual-baselines.sh --help
```

It brings up an isolated stack (`--fresh visual --port-offset 100 --with-mock-llm`),
imports the **neutral seed corpus** into it (below), **asserts the library is exactly
that corpus**, captures, prints a
per-surface old-vs-new percentage with the actual/diff images written to a
`/tmp/ot-visual-baselines/<timestamp>/` directory it names, asks you to confirm, writes a
provenance sidecar per image, and stops the stack again. `--keep` leaves it running
(useful for the verification re-run it prints); `--destroy` also removes its volumes;
`--rebuild` destroys the project *before* starting, for a pristine stack.

### What keeps a baseline honest

- **A neutral, licensed seed corpus.** Every committed baseline is a public image, so the library
  it photographs is the fixed slice of the demo seed bundle named in
  `scripts/test/e2e/visual-seed-corpus.json` (public-domain items, imported with precomputed
  transcripts so nothing is transcribed). Point the wrapper at the bundle with
  `DEMO_SEED_BUNDLE=/path/to/bundle`; a bundle of another version is refused until the corpus file
  is updated on purpose.
- **The library must equal the corpus.** Before photographing, the wrapper requires every seed file
  exactly once, `completed`, and nothing else, because a gallery baseline silently encodes however
  many files the capture stack held. It names the remedy
  (`./opentr.sh fresh-destroy visual --yes`, or `--rebuild`) when it refuses.
- **No `UPDATE_SCREENSHOTS=1`.** That variable is the raw mechanism the test module implements and
  is not the supported path: against a shared dev stack it records that library's content as the
  reference image.
- **The script refuses unsafe targets**: the shared dev stack's ports, a live compose project, a
  capture port owned by another project, and a stack with no bind mount of this checkout at `/app`
  (prod overlays serve pre-built images, so a capture there photographs the published UI). The
  port and surface constants are read out of `test_visual_regression.py` and `opentr.sh` at run
  time, and `backend/tests/unit/tooling/test_visual_baseline_update_tool.py` asserts every check is
  actually invoked.
- **Provenance per surface.** Each accepted baseline gets a JSON sidecar at
  `backend/tests/e2e/screenshot-provenance/<surface>-<theme>.json` with the reason, the commit,
  whether the tree was dirty, and how much the image changed. Commit the PNG and its sidecar
  together. The sidecar lives outside `__screenshots__/` because the release gate
  `visual-baselines-fresh` reads that directory's git history.

### Do not widen `DIFF_TOLERANCE`

`_visual_diff.py` argues the point itself: a tolerance that absorbs known noise is a
tolerance that cannot also catch a small real change. Non-determinism is removed at the
source instead — masking volatile regions, capturing the *element* rather than the
viewport, and pinning masked chips to a constant width so their digit count cannot
reflow the panel. After those fixes, two captures whose chip text was forced to `"9"`
and to `"1234567 kept · 987654321 dropped"` are identical to **0.0000%**.

Test quality: a test that cannot fail is worse than no test: see [Test quality: tests that can fail](./test-quality.md).
