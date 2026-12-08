//! The native Whisper runtime (`ot-whisper`, track WN of v0.8.0).
//!
//! Plan: `docs/design/v080_opt_wn_native_whisper_plan.md`. This crate takes **token ids**, never
//! text: the prompt builder, tokenizer and window planner belong to `ot-engine-asr` (WN-10).
//!
//! What lives here so far:
//!
//! - [`parity`] (lane LN-A, plan section 5.1): the comparison helpers every kernel, stage and
//!   pipeline test is judged with: FP16 ulp, relative L2, max-abs, token edit rate, the tolerance
//!   classes of `tests/kernel_tolerances.toml`, and writers for the Python scorers' documents.
//!
//! From lane LN-C3 (plan section 5.8):
//!
//! - [`search`]: the host side of decoding. Validated decode options, hypothesis selection,
//!   the quality rules (compression ratio, log probability, no-speech), temperature fallback,
//!   segment splitting by timestamp tokens and the hallucination-silence rule.
//! - [`reference::search`]: the host reference of the logit rules, the beam step, the greedy
//!   choice and the sampler, given logits. It is the specification the device search kernels
//!   (LN-B4) are checked against, and it was checked against CTranslate2 4.8.4 itself.
//!
//! From lane LN-C1 (plan section 5.6):
//!
//! - [`export`]: a Hugging Face snapshot to the runtime's layout ([`layout`]) and manifest
//!   ([`manifest`]), the one exporter (`ot-whisper-bench export-whisper`, and LN-D at
//!   provisioning).
//! - [`weights`]: the loader; it verifies every tensor against the manifest and uploads a model
//!   once per process.
//! - [`reference::model`]: the FP32 host reference of the whole model, built from the
//!   operation references in [`reference::ops`] and checked against `transformers` at every
//!   stage (`tests/host_model.rs`).
//! - The runtime structure the kernels plug into: [`step`] (the decode API, implemented by the
//!   host reference now and by the device model when the kernels land), [`encoder`] (batch
//!   classes and GEMM shapes), [`xkv`] (cross K/V slots) and [`lane`] (the lane's device state).
//!
//! From the kernel lanes (LN-B1..B4, plan sections 5.2-5.5):
//!
//! - [`mel`] (LN-B3): Whisper's log-mel front end in both padding modes (plan F13), its
//!   filterbank and DFT basis; [`reference::mel`] is its f64 reference, checked against
//!   faster-whisper and `transformers` on the CPU.
//! - [`kernels`]: the kernel areas of `engine/kernels/ot-whisper-kernels`, their cudakit
//!   runtime and one launcher file per area;
//! - [`mod@reference`]: the host reference of every kernel, which its kernel-leg parity test is
//!   judged against.
//!
//! From lane LN-C2 (plan section 5.7):
//!
//! - [`lane`]: the decode lane, `G` groups × `W` rows with refill between checks. A finished
//!   window's group takes the next window while the others keep decoding; beams share prefixes
//!   through a history table; the scheduler gate is asked before every launch group. The lane
//!   drives a [`lane::LaneDevice`]; [`lane::host`] is its CPU reference, and the CUDA device plugs
//!   in behind the same trait once the step and search kernels land.
//! - [`pipeline`]: the standalone window pipeline (`Transcriber`): windows of many jobs from a
//!   bounded source, admitted in preferred batch sizes, results back in window order per job.
//!
//! From lane LN-C4 (plan section 5.9):
//!
//! - [`align`]: word-timing alignment, the teacher-forced replay's matrix and its host DTW, in
//!   CTranslate2's `align` result shape.
//!
//! From the AlignAtt follow-up (`docs/design/v080_followups_plan.md`, FU-22):
//!
//! - [`alignatt`]: the AlignAtt streaming policy over a decode's captured cross-attention
//!   ([`lane::LaneWindow::capture`]): which of a live update's tokens to commit.
//!
//! From lane CPU-W (`docs/design/v080_cpu_whisper_plan.md`):
//!
//! - [`cpu`]: the native CPU backend, the reference graph on `ot-cpu`'s products and pool,
//!   for CPU-only hosts and the lite image.
//!
//! Semantics are ported from CTranslate2 4.8.4 and faster-whisper 1.2.1, the engines the v0.7.0
//! baseline runs (plan F16, F17); `NOTICE` carries their licences. Where a rule is subtle the
//! item's docs cite the upstream file and line.

// `deny`, not `forbid`: the one memory map in [`st`] and the kernel launchers in [`kernels`] opt
// in, module by module, each with a reason and SAFETY notes.
#![deny(unsafe_code)]

pub mod align;
pub mod alignatt;
pub mod cpu;
pub mod cuda;
pub mod encoder;
pub mod export;
pub mod input;
pub mod kernels;
pub mod lane;
pub mod layout;
pub mod lid;
pub mod manifest;
pub mod mel;
pub mod observe;
pub mod parity;
pub mod pipeline;
pub mod quant;
pub mod reference;
pub mod residency;
pub mod search;
pub mod st;
pub mod step;
pub mod tune;
pub mod vocab;
pub mod weights;
pub mod xkv;
