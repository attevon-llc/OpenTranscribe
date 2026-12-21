# Speaker bank (`scripts/bench/speaker_bank/`)

Embeddings, reference labels and v0.7.0's diarization outputs for the labelled voice sets,
**computed once**, stored durably and pinned by a committed sha256 manifest. Nothing here
recomputes, relabels or overwrites. The speaker clustering design notes
section A.4. Pure bank commands run with `backend/venv/bin/python` (numpy, safetensors 0.8.0); anything importing pyannote
(`reference`, `swap.py`, `cluster_cells.py`) runs in the pinned v0.7.0 image: `scripts/bench/run-in-v070.sh` (`--rw` outputs).

## Layout (main checkout, git-ignored `benchmark/speaker_bank/`)

```text
labels/<dataset>/<recording_id>.labels.jsonl      reference turns, written once, producer-independent
labels/attributes/<dataset>.participants.jsonl    sex per participant (AMI, ICSI), written once by attributes.py
sets/<key_id>/KEY.json                            identity (hashed) + stages + provenance (not hashed)
sets/<key_id>/<dataset>/<recording_id>.{safetensors,rows.jsonl}   vectors + one JSON row per vector
sets/<key_id>/<dataset>/<recording_id>.{rttm,full.rttm,hyp.json}  system chunk keys only
```

Committed beside the code: `docs/results/benchmark-corpus/speaker_bank.sha256` (every file above),
`speaker_bank_keys.json` (every KEY.json by key_id), `speaker_bank_sets.json` (named recording sets).
Recording ids, audio sha256, split and reference RTTM come from `/mnt/nas/datasets/speech/MANIFEST.tsv`
and `parity_karpathy.json`; there is no second inventory. AMI and ICSI are CC BY 4.0: cite them as in
`/mnt/nas/datasets/speech/README.md`.

## Keys

`key_id` = first 16 hex of the sha256 of the canonical JSON of `identity`: producer
(`reference`, `v070-pyannote`, `v070-native`, `rust-speakrs`), kind (`chunk`, `turn`, `speaker`), the
embedding and segmentation models **by weight-file sha256**, and the extraction policy. A new model,
policy or producer is a new directory beside the old one. **Editing a released policy in `keys.py` is
wrong: add a `policy_version`.** `backend/tests/unit/tooling/test_speaker_bank_keys.py` pins every released version's digest, and
`engine/crates/ot-engine-diar/tests/bank_format.rs` pins the Rust copy of the `chunk` policy to the same value.

## Commands

Global options (`--root`, `--manifest`, `--keys`, `--sets`) come **before** the command.

```bash
backend/venv/bin/python scripts/bench/speaker_bank/bank.py                  # verify (default): exit 1 on any mismatch
backend/venv/bin/python scripts/bench/speaker_bank/bank.py verify --key <key_id> --labels
backend/venv/bin/python scripts/bench/speaker_bank/bank.py plan --set small   # missing (recording, key) pairs
backend/venv/bin/python scripts/bench/speaker_bank/bank.py export --set small --producers reference --device cpu
backend/venv/bin/python scripts/bench/speaker_bank/bank.py verify --write-manifest   # pin NEW files only
scripts/bench/speaker_bank/run-bank.sh --gpu 1 --set small --producers reference,rust-speakrs ...   # GPU legs
```

`attributes.py build|verify` writes and re-checks the sex labels (AMI `participants.xml`; the 40 `TS`
meeting ids it has no row for take the id's first letter, recorded as `source: global_id_letter`; ICSI
`speakers.xml`, `xe902` excluded). Pin them with `bank.py verify --write-manifest`.

`export` computes only missing keys, refuses when a pinned file changed (exit 1) and never replaces
a file (`store.publish` links a staged file into place). `verify` names each file that `MISMATCH`es,
is `MISSING` or is `NOT PINNED`. Every consumer (scorers, Rust tests, legs) runs `verify` first.

## Voiceprint space (SX-3)

`space.py` compares what the bank stores as voiceprints (`compare` rows S-2..S-4, `separation` S-5,
`decisions` S-6; the speed experiments design notes). A path is `KEY` or
`KEY:pooling` (`paths.py`); a chunk key's poolings are `stored`, `pa` (VBx-weighted), `pb` (speakrs
0.8.1 `speaker_centroids`), `pb_floor`, `pb_clean` (`pooling.py`). A key that is not 256-d, not unit
length or from another model is refused, never truncated. Exit 3 = a key has no file yet (a pending
leg). `rust-embed` (`producers/rust_embed.py`) embeds each speaker through the engine's `Embed` over the
app's windows; it runs in the backend container beside a live engine, with each recording stored as an
object (`--embed-bucket`, `--embed-key-template`). Results: `docs/results/benchmarks/v080/sx3/`.

`space.py cluster --set meetings --path KEY[:pooling] --rule complete|nearest-centroid --thresholds ...`
(row G-8) clusters EVERY speaker of a path by the app's rule (`recluster.cluster`) and scores the
participant-mapped ones with `scripts/bench/parity/cluster_metrics.py` (B-cubed plain and speech-weighted, plus
`over_merged_clusters` / `over_split_participants`), one `t<cut>.` prefix per threshold. Unmapped
system speakers are clustered but not scored (`speakers_unmapped`). A chunk key's `stored` pooling
is the diarizer centroid the app stores as a voiceprint. Set `meetings` = AMI + ICSI without the
acceptance-only Karpathy file. Results: `docs/results/benchmarks/v080/bank/README.md`.

## Vendor speaker turns (SX-4)

`scripts/bench/vendor_sim/` simulates a meeting vendor's speaker timeline from reference turns (labels only)
and scores it (`scripts/bench/vendor_sim/timeline.py`, `scripts/bench/vendor_sim/score.py`; plan section 5). `rust-embed --segmentation vendor-sim:<slug>
--vendor-items-dir <tree>` (`producers/vendor_embed.py`) embeds the voiceprint and probe items that
`timeline.py items` planned; the rows carry `item_kind` and the true voice count `n_members`. Results:
`docs/results/benchmarks/v080/sx4/`.

## Traps

- **safetensors bytes are not reproducible**: the header's metadata map is a hash map in both
  implementations, so equal content can serialise differently. Pin the exported artifact; never
  re-serialise to compare (tests compare tensors).
- **GPU embeddings are not bit-reproducible** either: that is why the first export is pinned.
- `windows.py` restates the app's `fit_to_window` (the app module cannot be imported on the host);
  `backend/tests/unit/tooling/test_speaker_bank_windows.py` asserts they are equal on real lengths.
- The `v070-*` producers import `app.*` and run **inside the v0.7.0 backend image** (`run-bank.sh
  --v070-image`), with `OT_BANK_CODE_COMMIT` set to the baseline commit (no git in the image).
- `v070-native` hashes the sidecar's `/models` export (`--native-models-dir`): the sidecar does not
  report weight digests.
- `v070-pyannote` recomputes the clustering stages (`scripts/bench/speaker_bank/producers/pyannote_stages.py`) from the hooked embeddings
  with the fork's own functions; `hard_clusters` come from calling `pipeline.clustering` again on the
  CPU, not from the original run.
- `rust-speakrs` (the engine example `diar_bank export`) stores the `chunk` kind only: speakrs keeps
  AHC labels and VBx responsibilities private, and its `speaker` vectors are derived later.
- Karpathy is acceptance-only (`acceptance_only: true` in its labels): never a tuning input.
- No pickle anywhere: `backend/tests/unit/tooling/test_speaker_bank_keys.py` fails on any `pickle`, `allow_pickle=True` or `torch.load` in this package.

## Swapping the clustering under stored embeddings (rows W-3, W-4, W-5)

`swap.py --emb <chunk key_id> --cell pyannote --cell rust --cell pyannote:root-height ...` runs each
cell over every recording of a `chunk` key set (`verify` first, CPU only, never recomputes an
embedding) and reports each cell's cluster count, the agreement of every pair of cells' `hard_clusters`
on active slots after optimal label mapping (`agreement.py`), AHC training rows whose label differs, and
with `--refs` each cell's DER and JER. A cell is `engine[:rule[:dtype]]`: `pyannote` is the fork's own
`VBxClustering` with community-1's PLDA and parameters; `rule` is the flat cut (`scipy` or speakrs'
`root-height`) and `dtype` the centroid-linkage width (`f64` scipy, `f32` the kodama restatement in
`centroid_ahc.py`), both swapped in by replacing the fork's `linkage` and `fcluster` module names for
the run (`cluster_cells._ahc_primitives`); `rust` runs `diar_bank cluster --artifacts <bank file> --out
<file>` (the bank builder) and reads `hard_clusters` back. Traps:

- A different AHC numbering gives a different dendrogram child order, and VBx and the reconstruction
  break ties by index, so a cell can score a DER a few 1e-4 away from another with an **identical
  partition**. Read the agreement and the differing-row counts first, DER second.
- The flat-cut and float-width cells restate kodama in numpy; they agree with scipy in `f64` (tested), so a
  difference is the width or the rule. They are not the Rust binary: the `rust` cell is the proof.
- Reproduction check: the default `pyannote` cell must agree 100% with the key's stored `hard_clusters`
  (it does on ES2004a, 1823 of 1823 slots); if it does not, the PLDA directory or the fork differs.

## Clustering the speaker and turn vectors by the app's rules (rows X-1a, X-2, X-4)

`recluster.py --key <speaker or turn key_id> --rule complete|nearest-centroid [--precision fp16]` writes an
`ot-parity-cluster-hyp/v1` file for `scripts/bench/score_cluster_parity.py --labels <key dir> --hyp <file>`.
`app_clustering.py` restates the two rules because the app modules cannot be imported on the host:
`complete` is v0.7.0's `compute_similarity_groups` (since v0.8.0 the engine's `Cluster` call, whose
parity gate holds it to these labels), `--precision fp16` emulates the GPU branch (an **assumption**: half-precision inputs,
float32 accumulation, half output), `nearest-centroid` is the upload-time `find_or_create_cluster`
rule in recording order, without the cross-gender bar or verified-member weights (the bank has neither).
The fp16 report gives pairs that cross the threshold and items that change cluster against float32.

## Gates over the bank's scores

`docs/results/benchmarks/v080/bank/` holds the one-time baselines (aggregate numbers only, no vectors):
`scores_diar_b3_v070_{native,pyannote}.json` (row W-1: `scripts/bench/score_diar_parity.py` on the stored `hyp.json` of
Karpathy full, ES2004a, IS1009a) and `scores_cluster_b3_*.json` (v0.7.0's complete-linkage rule at 0.75
over the B3 vectors: `v070_native`, `v070_pyannote`, `reference_speaker`, `reference_turn`). The rules live in
`docs/results/benchmark-corpus/parity_thresholds.json`: `bank.b3.{der_collar_0.25,jer}` (family `diar`, within 0.005
of the native baseline) and `cluster.b3.*` (family `cluster`, no allowance below the native baseline):

```bash
backend/venv/bin/python scripts/bench/parity_gate.py --scores <diar scores> --thresholds docs/results/benchmark-corpus/parity_thresholds.json --family diar --key-prefix bank.b3.
backend/venv/bin/python scripts/bench/parity_gate.py --scores <cluster scores> --thresholds docs/results/benchmark-corpus/parity_thresholds.json --family cluster --key-prefix cluster.b3.
```

B3 has no participant who recurs across recordings, so its cluster recall is vacuous; repeat the rules for XS-8
and AMI test-16 once those key sets are exported. A metric missing from the scores exits 2, never passes.

## Engine producer (Rust)

`engine/crates/ot-engine-diar/src/bank.rs` is the safetensors container, JSONL rows and key id in
this layout; `engine/crates/ot-engine-diar/examples/diar_bank.rs` (`export`) writes the `rust-speakrs` `chunk` key set through
`SpeakrsBackend::diarize_full` (`embed`: `rust-embed` keys per device, `scripts/bench/lite_parity/run-lite-parity.sh`). `engine/crates/ot-engine-diar/tests/bank_format.rs` reads what Python wrote (`py_written.*`), and
`backend/tests/unit/tooling/test_speaker_bank_rust_format.py` reads what Rust wrote (`rust_written.safetensors`, regenerated with
`cargo test -p ot-engine-diar --test bank_format -- --ignored regenerate_rust_fixture`). The example
needs the speakrs native weights (`segmentation-3.0.safetensors`, `wespeaker-multimask-tail.safetensors`,
the PLDA `.npy` files) in `--models-dir`.

## Legs (GPU 1, shared lock; `run-bank.sh` takes the lock and pins the new files)

```bash
# BK-1: while a v0.7.0 diar-native sidecar and the v0.7.0 backend image are still up
scripts/bench/speaker_bank/run-bank.sh --gpu 1 --set small --producers reference,v070-pyannote,v070-native \
  --v070-image <v0.7.0 backend image> --baseline-commit a213e319d \
  --sidecar-url http://localhost:<sidecar port> --native-models-dir <the sidecar /models export> \
  --shared-dir <host dir the sidecar mounts as /scratch/opentranscribe/diar>
# BK-2: once the Rust producer is wanted
scripts/bench/speaker_bank/run-bank.sh --gpu 1 --set small --producers rust-speakrs --models-dir <speakrs model dir>
# BK-3: everything, once (AMI + ICSI, all producers), in an agreed window
scripts/bench/speaker_bank/run-bank.sh --gpu 1 --set all --producers reference,v070-pyannote,v070-native,rust-speakrs ...
```

Then commit `docs/results/benchmark-corpus/speaker_bank.sha256` and `speaker_bank_keys.json` alone
(`docs(benchmark): pin the speaker bank <set>`). Earnings-21 has no audio on this host and joins
the bank only when it is fetched.
