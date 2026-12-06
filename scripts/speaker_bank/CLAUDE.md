# Speaker bank (`scripts/speaker_bank/`)

Embeddings, reference labels and v0.7.0's diarization outputs for the labelled voice sets,
**computed once**, stored durably and pinned by a committed sha256 manifest. Nothing here
recomputes, relabels or overwrites. Design: `docs/design/v080_rust_clustering_and_pull_in_plan.md`
section A.4. Run everything with `backend/venv/bin/python` (numpy and safetensors 0.8.0 live
there); the stdlib `python3` lacks them.

## Layout (main checkout, git-ignored `benchmark/speaker_bank/`)

```text
labels/<dataset>/<recording_id>.labels.jsonl      reference turns, written once, producer-independent
labels/attributes/<dataset>.participants.jsonl    sex per participant (AMI, ICSI), written once by attributes.py
sets/<key_id>/KEY.json                            identity (hashed) + stages + provenance (not hashed)
sets/<key_id>/<dataset>/<recording_id>.{safetensors,rows.jsonl}   vectors + one JSON row per vector
sets/<key_id>/<dataset>/<recording_id>.{rttm,full.rttm,hyp.json}  system chunk keys only
```

Committed beside the code: `docs/benchmark-corpus/speaker_bank.sha256` (every file above),
`speaker_bank_keys.json` (every KEY.json by key_id), `speaker_bank_sets.json` (named recording sets).
Recording ids, audio sha256, split and reference RTTM come from `/mnt/nas/datasets/speech/MANIFEST.tsv`
and `parity_karpathy.json`; there is no second inventory. AMI and ICSI are CC BY 4.0: cite them as in
`/mnt/nas/datasets/speech/README.md`.

## Keys

`key_id` = first 16 hex of the sha256 of the canonical JSON of `identity`: producer
(`reference`, `v070-pyannote`, `v070-native`, `rust-speakrs`), kind (`chunk`, `turn`, `speaker`), the
embedding and segmentation models **by weight-file sha256**, and the extraction policy. A new model,
policy or producer is a new directory beside the old one. **Editing a released policy in `keys.py` is
wrong: add a `policy_version`.** `test_speaker_bank_keys.py` pins every released version's digest, and
`engine/crates/ot-engine-diar/tests/bank_format.rs` pins the Rust copy of the `chunk` policy to the same value.

## Commands

Global options (`--root`, `--manifest`, `--keys`, `--sets`) come **before** the command.

```bash
backend/venv/bin/python scripts/speaker_bank/bank.py                  # verify (default): exit 1 on any mismatch
backend/venv/bin/python scripts/speaker_bank/bank.py verify --key <key_id> --labels
backend/venv/bin/python scripts/speaker_bank/bank.py plan --set small   # missing (recording, key) pairs
backend/venv/bin/python scripts/speaker_bank/bank.py export --set small --producers reference --device cpu
backend/venv/bin/python scripts/speaker_bank/bank.py verify --write-manifest   # pin NEW files only
scripts/speaker_bank/run-bank.sh --gpu 1 --set small --producers reference,rust-speakrs ...   # GPU legs
```

`attributes.py build|verify` writes and re-checks the sex labels (AMI `participants.xml`; the 40 `TS`
meeting ids it has no row for take the id's first letter, recorded as `source: global_id_letter`; ICSI
`speakers.xml`, `xe902` excluded). Pin them with `bank.py verify --write-manifest`.

`export` computes only missing keys, refuses when a pinned file changed (exit 1) and never replaces
a file (`store.publish` links a staged file into place). `verify` names each file that `MISMATCH`es,
is `MISSING` or is `NOT PINNED`. Every consumer (scorers, Rust tests, legs) runs `verify` first.

## Voiceprint space (SX-3)

`space.py` compares what the bank stores as voiceprints (`compare` rows S-2..S-4, `separation` S-5,
`decisions` S-6; plan `docs/design/v080_speed_experiments_plan.md` section 4). A path is `KEY` or
`KEY:pooling` (`paths.py`); a chunk key's poolings are `stored`, `pa` (VBx-weighted), `pb` (speakrs
0.8.1 `speaker_centroids`), `pb_floor`, `pb_clean` (`pooling.py`). A key that is not 256-d, not unit
length or from another model is refused, never truncated. Exit 3 = a key has no file yet (a pending
leg). `rust-embed` (`producers/rust_embed.py`) embeds each speaker through the engine's `Embed` over the
app's windows; it runs in the backend container beside a live engine, with each recording stored as an
object (`--embed-bucket`, `--embed-key-template`). Results: `docs/benchmark-results/v080/sx3/`.

## Traps

- **safetensors bytes are not reproducible**: the header's metadata map is a hash map in both
  implementations, so equal content can serialise differently. Pin the exported artifact; never
  re-serialise to compare (tests compare tensors).
- **GPU embeddings are not bit-reproducible** either: that is why the first export is pinned.
- `windows.py` restates the app's `fit_to_window` (the app module cannot be imported on the host);
  `test_speaker_bank_windows.py` asserts they are equal on real lengths.
- The `v070-*` producers import `app.*` and run **inside the v0.7.0 backend image** (`run-bank.sh
  --v070-image`), with `OT_BANK_CODE_COMMIT` set to the baseline commit (no git in the image).
- `v070-native` hashes the sidecar's `/models` export (`--native-models-dir`): the sidecar does not
  report weight digests.
- `v070-pyannote` recomputes the clustering stages (`pyannote_stages.py`) from the hooked embeddings
  with the fork's own functions; `hard_clusters` come from calling `pipeline.clustering` again on the
  CPU, not from the original run.
- `rust-speakrs` (the engine example `diar_bank export`) stores the `chunk` kind only: speakrs keeps
  AHC labels and VBx responsibilities private, and its `speaker` vectors are derived later.
- Karpathy is acceptance-only (`acceptance_only: true` in its labels): never a tuning input.
- No pickle anywhere: `test_speaker_bank_keys.py` fails on any `pickle`, `allow_pickle=True` or `torch.load` in this package.

## Engine producer (Rust)

`engine/crates/ot-engine-diar/src/bank.rs` is the safetensors container, JSONL rows and key id in
this layout; `examples/diar_bank.rs` (`export`) writes the `rust-speakrs` `chunk` key set through
`SpeakrsBackend::diarize_full`. `tests/bank_format.rs` reads what Python wrote (`py_written.*`), and
`test_speaker_bank_rust_format.py` reads what Rust wrote (`rust_written.safetensors`, regenerated with
`cargo test -p ot-engine-diar --test bank_format -- --ignored regenerate_rust_fixture`). The example
needs the speakrs native weights (`segmentation-3.0.safetensors`, `wespeaker-multimask-tail.safetensors`,
the PLDA `.npy` files) in `--models-dir`.

## Legs (coordinator, GPU 1, shared lock; `run-bank.sh` takes the lock and pins the new files)

```bash
# BK-1: while a v0.7.0 diar-native sidecar and the v0.7.0 backend image are still up
scripts/speaker_bank/run-bank.sh --gpu 1 --set small --producers reference,v070-pyannote,v070-native \
  --v070-image <v0.7.0 backend image> --baseline-commit a213e319d \
  --sidecar-url http://localhost:<sidecar port> --native-models-dir <the sidecar /models export> \
  --shared-dir <host dir the sidecar mounts as /scratch/opentranscribe/diar>
# BK-2: once the Rust producer is wanted
scripts/speaker_bank/run-bank.sh --gpu 1 --set small --producers rust-speakrs --models-dir <speakrs model dir>
# BK-3: everything, once (AMI + ICSI, all producers), in an agreed window
scripts/speaker_bank/run-bank.sh --gpu 1 --set all --producers reference,v070-pyannote,v070-native,rust-speakrs ...
```

Then commit `docs/benchmark-corpus/speaker_bank.sha256` and `speaker_bank_keys.json` alone
(`docs(benchmark): pin the speaker bank <set>`). Earnings-21 has no audio on this host and joins
the bank only when it is fetched.
