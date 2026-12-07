//! Shared by the batch-invariance probes (`tests/batch_invariance_gpu.rs`): the real turbo model,
//! real recorded windows, a seeded generator and a report that lists every difference it found
//! before it fails, so one run names every site that varies, not only the first.

use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard, PoisonError};

use ot_whisper::lane::AlignRequest;
use ot_whisper::mel::PadMode;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::search::{Arithmetic, WindowSearch};
use ot_whisper::search::DecodeOptions;
use ot_whisper::weights::ModelWeights;
use serde::Deserialize;

/// A probe that may fail with any error.
pub(crate) type ProbeResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The environment variable naming the exported turbo model (`manifest.json` and
/// `weights.safetensors`), for a checkout that keeps it elsewhere.
const MODEL_ENV: &str = "OT_WHISPER_TURBO_DIR";

/// The environment variable naming a recording's window dump (`windows.json` and `audio.s16`,
/// the `ot-wn-file-windows/v1` that `oracle_real_faster_whisper.py hyp` writes).
const WINDOWS_ENV: &str = "OT_WHISPER_WINDOWS_DIR";

/// The environment variable naming turbo's INT8 export (`export-whisper --dtype i8`).
#[cfg(feature = "int8")]
const MODEL_I8_ENV: &str = "OT_WHISPER_TURBO_I8_DIR";

/// Where the main checkout keeps them, relative to the repository root.
const MODEL_AT: &str = ".claude/tmp/wn-models/turbo";
#[cfg(feature = "int8")]
const MODEL_I8_AT: &str = ".claude/tmp/wn-models/turbo-i8";
const WINDOWS_AT: &str =
    "benchmark/results/v080/baseline3/ln-cuda-07d2ce29f-beam5/fw/windows/IS1009a";

/// One probe at a time on the card: the model is 1.6 GB and a lane with its captures several
/// hundred MB more, and a second probe's buffers would count against the first's.
pub(crate) fn one_at_a_time() -> MutexGuard<'static, ()> {
    static CARD: Mutex<()> = Mutex::new(());
    CARD.lock().unwrap_or_else(PoisonError::into_inner)
}

/// `name` from the environment, else `rel` under the nearest ancestor of this crate that has it
/// (a worktree sits inside `<repo>/.claude/worktrees/`, so the main checkout is an ancestor).
fn find(name: &str, rel: &str) -> ProbeResult<PathBuf> {
    if let Some(path) = std::env::var_os(name) {
        return Ok(PathBuf::from(path));
    }
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .map(|dir| dir.join(rel))
        .find(|candidate| candidate.is_dir())
        .ok_or_else(|| format!("{rel} not found above the crate; set {name}").into())
}

/// Seeded `xorshift64*`: the probes' inputs are the same on every run.
pub(crate) struct Rng(u64);

impl Rng {
    pub(crate) fn new(seed: u64) -> Self {
        Self(seed.max(1))
    }

    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// A value in `[-scale, scale)` as FP16 bits.
    pub(crate) fn f16(&mut self, scale: f32) -> u16 {
        let unit = (self.next() >> 40) as f32 / (1u64 << 24) as f32;
        half::f16::from_f32((unit * 2.0 - 1.0) * scale).to_bits()
    }

    pub(crate) fn f16s(&mut self, n: usize, scale: f32) -> Vec<u16> {
        (0..n).map(|_| self.f16(scale)).collect()
    }

    /// `0..n` in a seeded random order.
    pub(crate) fn permutation(&mut self, n: usize) -> Vec<usize> {
        let mut order: Vec<usize> = (0..n).collect();
        for i in (1..n).rev() {
            order.swap(i, (self.next() % (i as u64 + 1)) as usize);
        }
        order
    }
}

/// The differences found by one probe.
pub(crate) struct Report {
    name: &'static str,
    checks: usize,
    failures: Vec<String>,
}

impl Report {
    pub(crate) fn new(name: &'static str) -> Self {
        Self {
            name,
            checks: 0,
            failures: Vec::new(),
        }
    }

    /// Records a comparison that must be equal.
    pub(crate) fn equal<T: PartialEq>(&mut self, what: impl FnOnce() -> String, a: &T, b: &T) {
        self.checks += 1;
        if a != b {
            self.failures.push(what());
        }
    }

    /// Records a comparison that must be equal, naming on failure what differs (`describe`).
    pub(crate) fn compare<T: PartialEq>(
        &mut self,
        (a, b): (&T, &T),
        describe: impl FnOnce(&T, &T) -> String,
    ) {
        self.checks += 1;
        if a != b {
            self.failures.push(describe(a, b));
        }
    }

    /// Records the comparison of two FP16 buffers' bits: how many values differ and the largest
    /// difference.
    pub(crate) fn bits(&mut self, what: impl FnOnce() -> String, got: &[u16], want: &[u16]) {
        self.checks += 1;
        if got.len() != want.len() {
            self.failures.push(format!(
                "{}: {} values, not {}",
                what(),
                got.len(),
                want.len()
            ));
            return;
        }
        let (mut differing, mut worst) = (0usize, 0.0f32);
        for (g, w) in got.iter().zip(want) {
            if g != w {
                differing += 1;
                let d =
                    (half::f16::from_bits(*g).to_f32() - half::f16::from_bits(*w).to_f32()).abs();
                worst = worst.max(d);
            }
        }
        if differing > 0 {
            self.failures.push(format!(
                "{}: {differing} of {} values differ, largest difference {worst:.3e}",
                what(),
                got.len()
            ));
        }
    }

    /// Prints the verdict as `BI-PROBE` lines (the coordinator's leg parses them) and fails when
    /// anything differed or nothing was compared.
    pub(crate) fn finish(self) -> ProbeResult {
        eprintln!(
            "BI-PROBE {}: {} comparisons, {} differ",
            self.name,
            self.checks,
            self.failures.len()
        );
        for f in &self.failures {
            eprintln!("BI-PROBE {} DIFFERS {f}", self.name);
        }
        if self.checks == 0 {
            return Err(format!("{}: nothing was compared", self.name).into());
        }
        if !self.failures.is_empty() {
            return Err(format!(
                "{}: {} of {} comparisons differ (listed above)",
                self.name,
                self.failures.len(),
                self.checks
            )
            .into());
        }
        Ok(())
    }
}

/// The exported turbo model.
pub(crate) fn turbo() -> ProbeResult<ModelWeights> {
    Ok(ModelWeights::open(&find(MODEL_ENV, MODEL_AT)?)?)
}

/// Turbo's INT8 export, verified.
#[cfg(feature = "int8")]
pub(crate) fn turbo_i8() -> ProbeResult<ModelWeights> {
    Ok(ModelWeights::open(&find(MODEL_I8_ENV, MODEL_I8_AT)?)?)
}

#[derive(Deserialize)]
struct Window {
    duration: f64,
    ranges: Vec<[u64; 2]>,
}

#[derive(Deserialize)]
struct Dump {
    pcm: String,
    prompt: Vec<u32>,
    suppress_tokens: Vec<u32>,
    suppress_blank: bool,
    windows: Vec<Window>,
}

/// Recorded speech: its windows as faster-whisper's batched pipeline cut them.
pub(crate) struct Recording {
    /// The whole recording's s16 samples.
    pub pcm: Vec<i16>,
    /// Each window's `[start, end)` sample ranges.
    pub ranges: Vec<Vec<std::ops::Range<u64>>>,
    /// Each window's samples, its ranges end to end.
    pub windows: Vec<Vec<i16>>,
    /// The prompt every window decodes from.
    pub prompt: Vec<u32>,
    /// faster-whisper's resolved suppression list.
    pub suppress: Vec<u32>,
    /// Whether the first step suppresses a blank.
    pub suppress_blank: bool,
    align: Vec<AlignRequest>,
}

impl Recording {
    /// The first `n` windows of the dump.
    pub(crate) fn load(n: usize, no_timestamps: u32) -> ProbeResult<Self> {
        let dir = find(WINDOWS_ENV, WINDOWS_AT)?;
        let text = std::fs::read_to_string(dir.join("windows.json"))?;
        let dump: Dump = serde_json::from_str(&text)?;
        let bytes = std::fs::read(dir.join(&dump.pcm))?;
        let pcm: Vec<i16> = bytes
            .chunks_exact(2)
            .map(|b| i16::from_le_bytes([b[0], b[1]]))
            .collect();
        let windows: Vec<&Window> = dump.windows.iter().take(n).collect();
        if windows.len() < n {
            return Err(format!("the dump has {} windows, not {n}", windows.len()).into());
        }
        let (_, start_sequence) = dump
            .prompt
            .split_last()
            .filter(|(last, _)| **last == no_timestamps)
            .ok_or("the prompt does not end with <|notimestamps|>")?;
        let ranges: Vec<Vec<std::ops::Range<u64>>> = windows
            .iter()
            .map(|w| w.ranges.iter().map(|[a, b]| *a..*b).collect())
            .collect();
        let cut = |r: &std::ops::Range<u64>| {
            pcm[usize::try_from(r.start).unwrap_or(usize::MAX)
                ..usize::try_from(r.end).unwrap_or(usize::MAX)]
                .to_vec()
        };
        let samples = ranges
            .iter()
            .map(|rs| rs.iter().flat_map(cut).collect())
            .collect();
        let align = windows
            .iter()
            .map(|w| AlignRequest {
                start_sequence: start_sequence.to_vec(),
                num_frames: (w.duration.ceil() * 100.0) as usize,
            })
            .collect();
        Ok(Self {
            pcm,
            ranges,
            windows: samples,
            prompt: dump.prompt.clone(),
            suppress: dump.suppress_tokens.clone(),
            suppress_blank: dump.suppress_blank,
            align,
        })
    }

    /// Window `i`'s alignment request.
    pub(crate) fn align(&self, i: usize) -> AlignRequest {
        self.align[i].clone()
    }

    /// Window `i`'s f64 reference log-mel as the FP32 features a host-fed lane takes.
    pub(crate) fn features(&self, i: usize, n_mels: usize) -> ProbeResult<std::sync::Arc<[f32]>> {
        let mel = log_mel(&self.windows[i], n_mels, PadMode::FeaturesZero)?;
        Ok(mel.into_iter().map(|v| v as f32).collect())
    }

    /// faster-whisper's batched search at beam `width` (1 is greedy), FP16 arithmetic as the
    /// GPU baseline runs.
    pub(crate) fn search(&self, weights: &ModelWeights, width: u32) -> ProbeResult<WindowSearch> {
        let manifest = weights.manifest();
        let options = DecodeOptions {
            beam_size: width,
            suppress_blank: self.suppress_blank,
            ..DecodeOptions::faster_whisper_batched(self.suppress.clone())
        };
        Ok(options.window_search(
            manifest.special_tokens()?,
            &manifest.begin_suppress_tokens,
            Arithmetic::F16,
        )?)
    }
}
