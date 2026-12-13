//! The decode cross-attention kernels (`wdec_cross_scores`, `wdec_cross_pv`,
//! `wdec_cross_combine`) against the build before a kernel change, on a card.
//!
//! - `same_bytes_as_the_baseline`: the embedded `wdec` area and a baseline `wdec` cubin run the
//!   same inputs, and every byte they write must be equal: the scores, chunk statistics and chunk
//!   outputs (the scratch), the attention output and the captured alignment probabilities. Real
//!   decode shapes, width 1280 and 20 heads at 1,500 frames: turbo (4 decoder layers) and large-v3
//!   (32), 1, 8 and 32 groups of a 5-row beam, rows at mixed positions with capture on; and the
//!   degenerate shapes: 1,000 frames (a last chunk of 40), a group with a slot of -1 and one past
//!   the lane, a group with one live row of five, a group with none, groups of 1 and of 8 rows.
//!   A W2 step 1 change keeps every sum in its order, so this is the whole numerics proof
//!   (no `mma`; plan section 7, "byte digests where there is no `mma`").
//! - `bandwidth` (`#[ignore]`, a measurement): microseconds and GB/s per kernel, baseline and
//!   embedded interleaved, at turbo and large-v3 shapes for 1, 8 and 32 groups. Events are
//!   recorded between the three launches, the layer moves every iteration (so a layer's K and V
//!   are not still in L2 from the last one) and the median of the iterations is reported.
//!
//! The baseline is the sm_86 cubin of the commit before the change, read from
//! `OT_WDEC_BASELINE_CUBIN` (both cards of the dev host are sm_86). GPU only, under the guard of
//! `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`), and never on GPU 0, whatever `OT_FORBIDDEN_GPUS`
//! says. From the repository root:
//!
//!   git show c1724ee16:engine/crates/ot-whisper-ptx-sm75/ptx/wdec.sm75.sm_86.cubin \
//!     > .claude/tmp/wdec.base.sm_86.cubin
//!   cd engine && CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     OT_WDEC_BASELINE_CUBIN=$PWD/../.claude/tmp/wdec.base.sm_86.cubin \
//!     cargo test --release -p ot-whisper --features kernels --test cross_bw_gpu \
//!     -- --nocapture --test-threads=1 --include-ignored

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "a GPU test: any failure must fail it"
)]

mod gpu;

use std::sync::Arc;

use cudakit::Error;
use cudakit::cudarc::driver::{CudaEvent, CudaModule, CudaSlice, CudaStream, sys};
use cudakit::cudarc::nvrtc::Ptx;
use ot_engine_core::gpu_guard::{FORBIDDEN_GPUS_VAR, check_visible, forbidden_host_cards};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::kernels::dec::{
    Capture, Cross, CrossScratch, DecoderStep, Rows, StepCall, StepShape,
};
use ot_whisper::kernels::leg::bits;
use ot_whisper::kernels::leg::dec::fp16_uniform;
use ot_whisper::lane::state::flag;
use ot_whisper::xkv::{Half, XkvLayout};

/// Width of turbo and large-v3 (20 heads of 64).
const D: usize = 1280;
/// Decoder positions per row.
const POSITIONS: usize = 448;
/// Encoder frames per window.
const FRAMES: usize = 1500;
/// Rows of a beam group.
const BEAM: usize = 5;
/// Most K/V slots a large-v3 case allocates (245.8 MB each); further groups share them.
const LARGE_SLOTS: usize = 8;
/// Capture rows (stride 1: the first two rows), capture heads and the capture line pitch.
const CAPTURE_ROWS: usize = 2;
const CAPTURE_HEADS: usize = 2;
const PITCH: usize = 1504;
/// Where a slot does not exist: the kernels write NaN for the group.
const NO_SLOT: i32 = -1;

/// The runtime on the one allowed card, refusing GPU 0 on top of `OT_FORBIDDEN_GPUS`.
fn runtime() -> Option<WhisperRuntime> {
    if std::env::var("OT_WHISPER_REQUIRE_GPU").as_deref() == Ok("1") {
        let var = |name: &str| std::env::var(name).ok();
        let mut forbidden = forbidden_host_cards(var(FORBIDDEN_GPUS_VAR).as_deref()).unwrap();
        forbidden.push(0);
        if let Err(refused) = check_visible(
            var("CUDA_VISIBLE_DEVICES").as_deref(),
            var("CUDA_DEVICE_ORDER").as_deref(),
            &forbidden,
        ) {
            panic!("{refused}");
        }
    }
    gpu::runtime()
}

/// The baseline `wdec` build, from `OT_WDEC_BASELINE_CUBIN` (see the module docs).
fn baseline(runtime: &WhisperRuntime) -> Arc<CudaModule> {
    let path = std::env::var("OT_WDEC_BASELINE_CUBIN")
        .unwrap_or_else(|_| panic!("set OT_WDEC_BASELINE_CUBIN to the baseline wdec cubin"));
    let image = std::fs::read(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    runtime
        .gpu()
        .context()
        .load_module(Ptx::from_binary(image))
        .unwrap()
}

/// One cross-attention launch's geometry and row state.
struct Case {
    name: String,
    layers: usize,
    groups: usize,
    width: usize,
    frames: usize,
    slots: usize,
    xslot: Vec<i32>,
    pos: Vec<i32>,
    flags: Vec<u32>,
}

impl Case {
    /// `groups` beam groups of `width` rows over `frames` frames, every row live at a mixed
    /// position, capture on rows 0 and 1, and each group on its own slot (shared past
    /// `max_slots`), in a scrambled order.
    fn decode(
        model: &str,
        layers: usize,
        (groups, width, frames): (usize, usize, usize),
        max_slots: usize,
    ) -> Self {
        let rows = groups * width;
        let slots = groups.min(max_slots);
        let mut flags = vec![flag::ACTIVE; rows];
        for f in flags.iter_mut().take(CAPTURE_ROWS) {
            *f |= flag::CAPTURE;
        }
        Self {
            name: format!("{model} groups {groups} width {width} frames {frames}"),
            layers,
            groups,
            width,
            frames,
            slots,
            xslot: (0..groups).map(|g| ((g * 5 + 3) % slots) as i32).collect(),
            pos: (0..rows)
                .map(|r| ((r * 97 + 13) % POSITIONS) as i32)
                .collect(),
            flags,
        }
    }

    /// Turbo, 8 beam groups at 1,000 frames: group 0 has no slot, group 1 a slot past the lane,
    /// group 2 one live row of five (the others done, idle, before position 0 and past the
    /// last), group 3 no live row.
    fn degenerate() -> Self {
        let mut case = Self::decode("turbo", 4, (8, BEAM, 1000), usize::MAX);
        case.name = format!("turbo degenerate: {}", case.name);
        case.xslot[0] = NO_SLOT;
        case.xslot[1] = case.slots as i32;
        let g2 = 2 * BEAM;
        case.flags[g2] |= flag::DONE;
        case.flags[g2 + 1] = 0;
        case.pos[g2 + 2] = -1;
        case.pos[g2 + 3] = POSITIONS as i32;
        for r in 3 * BEAM..4 * BEAM {
            case.flags[r] = 0;
        }
        case
    }

    fn rows(&self) -> usize {
        self.groups * self.width
    }

    fn shape(&self) -> StepShape {
        StepShape {
            rows: self.rows(),
            width: self.width,
            lane_rows: self.rows(),
            positions: POSITIONS,
            d: D,
            layers: self.layers,
        }
    }

    fn layout(&self) -> XkvLayout {
        XkvLayout {
            slots: self.slots,
            layers: self.layers,
            heads: D / 64,
            frames: self.frames,
            head_dim: 64,
        }
    }

    /// Groups the kernels read K and V for: a live row and a slot inside the lane.
    fn reading_groups(&self) -> usize {
        (0..self.groups)
            .filter(|g| usize::try_from(self.xslot[*g]).is_ok_and(|s| s < self.slots))
            .filter(|g| {
                (g * self.width..(g + 1) * self.width).any(|r| {
                    self.flags[r] & flag::ACTIVE != 0
                        && self.flags[r] & flag::DONE == 0
                        && usize::try_from(self.pos[r]).is_ok_and(|p| p < POSITIONS)
                })
            })
            .count()
    }
}

/// A case's inputs on the device.
struct Inputs {
    xkv: CudaSlice<u16>,
    q: CudaSlice<u16>,
    tok: CudaSlice<i32>,
    pos: CudaSlice<i32>,
    flags: CudaSlice<u32>,
    xslot: CudaSlice<i32>,
    aslot: CudaSlice<i32>,
}

impl Inputs {
    /// Random FP16 K and V for every layer in `layers` of every slot (the rest zero), queries,
    /// and capture on heads 3 and 17 of those layers.
    fn upload(stream: &Arc<CudaStream>, case: &Case, layers: &[usize], seed: u32) -> Self {
        let layout = case.layout();
        let mut xkv = stream
            .alloc_zeros::<u16>(case.slots * layout.slot_elements())
            .unwrap();
        let both = 2 * layout.heads * layout.frames * layout.head_dim;
        for slot in 0..case.slots {
            for &layer in layers {
                let start = layout.head_block(slot, layer, Half::K, 0);
                let values = fp16_uniform(both, seed + (slot * 64 + layer) as u32, 2.0);
                stream
                    .memcpy_htod(&bits(&values), &mut xkv.slice_mut(start..start + both))
                    .unwrap();
            }
        }
        let heads = layout.heads;
        let mut aslot = vec![-1i32; case.layers * heads];
        for &layer in layers {
            aslot[layer * heads + 3] = 0;
            aslot[layer * heads + 17] = 1;
        }
        let q = bits(&fp16_uniform(case.rows() * D, seed + 9_999, 2.0));
        Self {
            xkv,
            q: stream.clone_htod(&q).unwrap(),
            tok: stream.alloc_zeros(case.rows() * POSITIONS).unwrap(),
            pos: stream.clone_htod(&case.pos).unwrap(),
            flags: stream.clone_htod(&case.flags).unwrap(),
            xslot: stream.clone_htod(&case.xslot).unwrap(),
            aslot: stream.clone_htod(&aslot).unwrap(),
        }
    }
}

/// What one cross-attention writes, in bits.
#[derive(PartialEq)]
struct Outputs {
    scratch: [Vec<u32>; 3],
    out: Vec<u16>,
    align: Vec<u16>,
}

/// Device buffers one step writes; `align` starts at `0xffff` so an unwritten entry shows.
struct Written {
    scratch: CrossScratch,
    out: CudaSlice<u16>,
    align: CudaSlice<u16>,
}

impl Written {
    fn new(stream: &Arc<CudaStream>, case: &Case) -> Self {
        let lines = CAPTURE_ROWS * POSITIONS * CAPTURE_HEADS * PITCH;
        Self {
            scratch: CrossScratch::new(stream, case.rows(), D / 64, case.frames).unwrap(),
            out: stream.alloc_zeros(case.rows() * D).unwrap(),
            align: stream.clone_htod(&vec![0xffff_u16; lines]).unwrap(),
        }
    }

    fn to_host(&self, stream: &Arc<CudaStream>) -> Outputs {
        let to_bits = |v: Vec<f32>| v.into_iter().map(f32::to_bits).collect::<Vec<_>>();
        let [scores, stat, part] = self.scratch.to_host(stream).unwrap();
        Outputs {
            scratch: [to_bits(scores), to_bits(stat), to_bits(part)],
            out: stream.clone_dtoh(&self.out).unwrap(),
            align: stream.clone_dtoh(&self.align).unwrap(),
        }
    }
}

/// One cross-attention of `layer` with `step`'s kernels, calling `after` between launches.
fn step_once(
    step: &DecoderStep,
    stream: &Arc<CudaStream>,
    (case, inputs, layer): (&Case, &Inputs, usize),
    written: &mut Written,
    after: &mut dyn FnMut(&'static str) -> Result<(), Error>,
) {
    let (tok, pos, flags) = (
        inputs.tok.as_view(),
        inputs.pos.as_view(),
        inputs.flags.as_view(),
    );
    let call = StepCall {
        rows: Rows {
            tok: &tok,
            pos: &pos,
            flags: &flags,
        },
        shape: case.shape(),
        layer,
    };
    let (xkv, xslot, aslot) = (
        inputs.xkv.as_view(),
        inputs.xslot.as_view(),
        inputs.aslot.as_view(),
    );
    let cross = Cross {
        xkv: &xkv,
        layout: case.layout(),
        xslot: &xslot,
    };
    let mut align = written.align.as_view_mut();
    let mut capture = Capture {
        aslot: &aslot,
        rows: CAPTURE_ROWS,
        stride: 1,
        heads: CAPTURE_HEADS,
        pitch: PITCH,
        align: &mut align,
    };
    step.cross_attn_observed(
        stream,
        &call,
        (&inputs.q.as_view(), &cross),
        &mut written.scratch,
        Some(&mut capture),
        &mut written.out.as_view_mut(),
        after,
    )
    .unwrap();
}

/// The first index where two bit vectors differ, and how many do.
fn first_difference<T: PartialEq>(a: &[T], b: &[T]) -> Option<(usize, usize)> {
    let differing = a.iter().zip(b).filter(|(x, y)| x != y).count() + a.len().abs_diff(b.len());
    a.iter()
        .zip(b)
        .position(|(x, y)| x != y)
        .or((a.len() != b.len()).then_some(a.len().min(b.len())))
        .map(|first| (first, differing))
}

fn cases() -> Vec<Case> {
    let mut cases = Vec::new();
    for groups in [1, 8, 32] {
        cases.push(Case::decode("turbo", 4, (groups, BEAM, FRAMES), usize::MAX));
        cases.push(Case::decode(
            "large-v3",
            32,
            (groups, BEAM, FRAMES),
            LARGE_SLOTS,
        ));
    }
    cases.push(Case::degenerate());
    cases.push(Case::decode("turbo", 4, (8, 1, FRAMES), usize::MAX));
    cases.push(Case::decode("turbo", 4, (8, 8, FRAMES), usize::MAX));
    cases
}

#[test]
fn same_bytes_as_the_baseline() {
    let Some(runtime) = runtime() else {
        return;
    };
    let stream = runtime.stream().clone();
    let embedded = DecoderStep::load(&runtime).unwrap();
    let old = DecoderStep::load(&runtime)
        .unwrap()
        .with_cross_from(&baseline(&runtime))
        .unwrap();
    let mut failed = Vec::new();
    for (seed, case) in (100u32..).step_by(10).zip(cases()) {
        let layers = [0, case.layers - 1];
        let inputs = Inputs::upload(&stream, &case, &layers, seed);
        for layer in layers {
            let mut runs = [&old, &embedded].map(|step| {
                let mut written = Written::new(&stream, &case);
                step_once(
                    step,
                    &stream,
                    (&case, &inputs, layer),
                    &mut written,
                    &mut |_| Ok(()),
                );
                written.to_host(&stream)
            });
            let [want, got] = &mut runs;
            assert!(
                want.align.iter().any(|v| *v != 0xffff),
                "{}: no probability captured",
                case.name
            );
            let parts: [(&str, Option<(usize, usize)>); 5] = [
                (
                    "scores",
                    first_difference(&got.scratch[0], &want.scratch[0]),
                ),
                ("stat", first_difference(&got.scratch[1], &want.scratch[1])),
                ("part", first_difference(&got.scratch[2], &want.scratch[2])),
                ("out", first_difference(&got.out, &want.out)),
                ("align", first_difference(&got.align, &want.align)),
            ];
            for (what, difference) in parts {
                let verdict = difference.map_or_else(
                    || "equal".to_owned(),
                    |(first, n)| format!("DIFFER: {n} values, first at {first}"),
                );
                eprintln!("{:<56} layer {layer:>2} {what:<6} {verdict}", case.name);
                if difference.is_some() {
                    failed.push(format!("{} layer {layer} {what}", case.name));
                }
            }
        }
    }
    assert!(
        failed.is_empty(),
        "bytes differ from the baseline:\n{}",
        failed.join("\n")
    );
}

/// Microseconds of each kernel per iteration: the deltas between the recorded events.
fn kernel_micros(events: &[CudaEvent]) -> [f64; 3] {
    let mut out = [0.0; 3];
    for (k, pair) in events.windows(2).enumerate() {
        out[k] = f64::from(pair[0].elapsed_ms(&pair[1]).unwrap()) * 1e3;
    }
    out
}

fn median(values: &mut [f64]) -> f64 {
    values.sort_by(f64::total_cmp);
    values[values.len() / 2]
}

#[test]
#[ignore = "a measurement: run with --include-ignored in a GPU window"]
fn bandwidth() {
    const WARMUP: usize = 5;
    const ITERATIONS: usize = 40;
    let Some(runtime) = runtime() else {
        return;
    };
    let stream = runtime.stream().clone();
    let embedded = DecoderStep::load(&runtime).unwrap();
    let old = DecoderStep::load(&runtime)
        .unwrap()
        .with_cross_from(&baseline(&runtime))
        .unwrap();
    let timed = |flags| stream.record_event(Some(flags)).map_err(Error::from);
    eprintln!(
        "{:<44} {:<9} {:>9} {:>9} {:>9} {:>11} {:>11}",
        "case", "build", "scores us", "pv us", "comb us", "K GB/s", "V GB/s"
    );
    for groups in [1, 8, 32] {
        for (model, layers, max_slots) in [("turbo", 4, usize::MAX), ("large-v3", 32, LARGE_SLOTS)]
        {
            let case = Case::decode(model, layers, (groups, BEAM, FRAMES), max_slots);
            let all: Vec<usize> = (0..layers).collect();
            let inputs = Inputs::upload(&stream, &case, &all, 7);
            let half_bytes = (case.reading_groups() * D * FRAMES * 2) as f64;
            let mut written = Written::new(&stream, &case);
            let mut times = [[vec![], vec![], vec![]], [vec![], vec![], vec![]]];
            for it in 0..WARMUP + ITERATIONS {
                // Baseline and embedded interleaved, so drift of the card hits both alike.
                for (b, step) in [&old, &embedded].into_iter().enumerate() {
                    let mut events = vec![timed(sys::CUevent_flags::CU_EVENT_DEFAULT).unwrap()];
                    step_once(
                        step,
                        &stream,
                        (&case, &inputs, it % layers),
                        &mut written,
                        &mut |_| {
                            events.push(timed(sys::CUevent_flags::CU_EVENT_DEFAULT)?);
                            Ok(())
                        },
                    );
                    if it >= WARMUP {
                        for (k, us) in kernel_micros(&events).into_iter().enumerate() {
                            times[b][k].push(us);
                        }
                    }
                }
            }
            for (b, build) in ["baseline", "embedded"].into_iter().enumerate() {
                let [s, p, c] = &mut times[b];
                let (s, p, c) = (median(s), median(p), median(c));
                eprintln!(
                    "{:<44} {build:<9} {s:>9.1} {p:>9.1} {c:>9.1} {:>11.0} {:>11.0}",
                    case.name,
                    half_bytes / (s * 1e3),
                    half_bytes / (p * 1e3),
                );
            }
        }
    }
}
