//! Tuning speakrs' CUDA kernels for this card (`ot-engine models tune --set diar`).
//!
//! speakrs picks each layer's kernel from "matching user tune file > built-in recipe > device
//! default > library fallback", and a tune file is only ever written by an explicit
//! `speakrs::inference::cuda::tune_cuda` call: "There is no automatic tuning at startup"
//! (`avencera/speakrs/docs/cuda.md`, Tuning and Tune files). The file's key holds the device name, compute
//! capability, SM count, driver release, library versions, speakrs version, artifact digest and
//! accuracy policy version, so it is written on the host that serves and rejected whole after a
//! driver or engine upgrade. `tune_cuda`'s own doc says "The caller must serialize GPU
//! benchmarking against other workloads": [`run`] refuses a busy card and a second tuner.
//!
//! The model-free part (the request, the report, the guards, [`TuneState`]) always compiles and
//! is tested on a fake [`Tuner`]; the real one is [`speakrs_tuner`], behind a CUDA feature.

use std::fs::{File, TryLockError};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::types::Math;

/// What a run of the tuner is asked to do.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TuneRequest {
    /// The provisioned speakrs model directory.
    pub model_dir: PathBuf,
    /// The tune file to write (`models.speakrs-community1.tune_file`).
    pub output: PathBuf,
    /// CUDA device ordinal.
    pub device: usize,
    /// Measure and print without writing.
    pub dry_run: bool,
    /// Segmentation math the pipeline serves with; the tune key must match it.
    pub segmentation_math: Math,
    /// Embedding math the pipeline serves with.
    pub embedding_math: Math,
}

/// One boundary's measured choice.
#[derive(Debug, Clone, PartialEq)]
pub struct TuneRow {
    /// Model operation name.
    pub boundary: String,
    /// Pipeline batch class.
    pub batch: usize,
    /// Every candidate timed, with its median milliseconds.
    pub candidates: Vec<(String, f64)>,
    /// The fastest candidate.
    pub selected: String,
}

/// What a tuner measured and wrote.
#[derive(Debug, Clone, PartialEq)]
pub struct TuneReport {
    /// The device name the driver reports.
    pub device: String,
    /// The file written, or proposed on a dry run.
    pub path: PathBuf,
    /// Whether the file was written.
    pub written: bool,
    /// The table.
    pub rows: Vec<TuneRow>,
}

/// Why a tune did not happen.
#[derive(Debug, thiserror::Error)]
pub enum TuneError {
    /// This binary has no CUDA backend to benchmark.
    #[error("this ot-engine is not built for CUDA; run `models tune` from the CUDA image")]
    NotBuiltForCuda,
    /// The card or the tune lock is in use; benchmarking beside other work gives wrong numbers.
    #[error("not tuning: {0}")]
    Busy(String),
    /// The tuner failed.
    #[error("tuning failed: {0}")]
    Failed(String),
}

/// Benchmarks the card and writes the file; the real one wraps speakrs, tests script it.
pub trait Tuner {
    /// Measure, and write `request.output` unless `request.dry_run`.
    ///
    /// # Errors
    ///
    /// [`TuneError::Failed`] when the device, a model file or the file system fails.
    fn tune(&self, request: &TuneRequest) -> Result<TuneReport, TuneError>;
}

/// Says whether the card is free of other work.
pub trait CardGate {
    /// # Errors
    ///
    /// [`TuneError::Busy`] with the reason when something else is using the card.
    fn check_idle(&self) -> Result<(), TuneError>;
}

/// Runs `tuner` for `request`, printing the table to `out`.
///
/// # Errors
///
/// [`TuneError::Busy`] while the card has other users or another tune holds the lock;
/// whatever the tuner returns otherwise.
pub fn run(
    tuner: &dyn Tuner,
    gate: &dyn CardGate,
    request: &TuneRequest,
    out: &mut dyn Write,
) -> Result<TuneReport, TuneError> {
    gate.check_idle()?;
    let _lock = lock(&request.output)?;
    let report = tuner.tune(request)?;
    if request.dry_run && report.written {
        return Err(TuneError::Failed(
            "the tuner wrote a file on a dry run".into(),
        ));
    }
    print_table(&report, out);
    Ok(report)
}

/// An exclusive lock beside the tune file, held for the run: two tunes on one card would time
/// each other.
fn lock(output: &Path) -> Result<File, TuneError> {
    let failed = |e: std::io::Error| TuneError::Failed(format!("the tune lock: {e}"));
    let dir = output.parent().unwrap_or_else(|| Path::new("."));
    std::fs::create_dir_all(dir).map_err(failed)?;
    let file = File::create(dir.join(".tune.lock")).map_err(failed)?;
    match file.try_lock() {
        Ok(()) => Ok(file),
        Err(TryLockError::WouldBlock) => Err(TuneError::Busy(
            "another `models tune` holds the tune lock".into(),
        )),
        Err(TryLockError::Error(e)) => Err(failed(e)),
    }
}

fn print_table(report: &TuneReport, out: &mut dyn Write) {
    let _ = writeln!(out, "device {}", report.device);
    for row in &report.rows {
        let _ = writeln!(
            out,
            "{} batch {}: {}",
            row.boundary, row.batch, row.selected
        );
        for (name, ms) in &row.candidates {
            let _ = writeln!(out, "    {name}: {ms:.3} ms");
        }
    }
}

/// What `/healthz` says about the tune file: `diar.tune`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TuneState {
    /// The file exists and speakrs is pointed at it.
    Active,
    /// No file: speakrs uses its recipes and defaults.
    Absent,
    /// A file exists but speakrs is not reading it.
    Rejected,
}

impl TuneState {
    /// The state from the file's presence and whether `SPEAKRS_CUDA_TUNE_FILE` names it.
    #[must_use]
    pub const fn classify(file_present: bool, active: bool) -> Self {
        match (file_present, active) {
            (false, _) => Self::Absent,
            (true, true) => Self::Active,
            (true, false) => Self::Rejected,
        }
    }

    /// The spelling in `/healthz`.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Active => "active",
            Self::Absent => "absent",
            Self::Rejected => "rejected",
        }
    }
}

/// The real tuner, or [`TuneError::NotBuiltForCuda`] in a build without a CUDA backend.
///
/// # Errors
///
/// [`TuneError::NotBuiltForCuda`].
pub fn speakrs_tuner() -> Result<Box<dyn Tuner>, TuneError> {
    #[cfg(feature = "cuda-device")]
    return Ok(Box::new(cuda::SpeakrsTuner));
    #[cfg(not(feature = "cuda-device"))]
    Err(TuneError::NotBuiltForCuda)
}

#[cfg(feature = "cuda-device")]
mod cuda {
    use speakrs::inference::CudaMath;
    use speakrs::inference::cuda::{CudaTuneOptions, tune_cuda};

    use super::{Math, TuneError, TuneReport, TuneRequest, TuneRow, Tuner};

    /// `tune_cuda` with the kernels-only comparison (`include_library: false`): the tune file
    /// then names fixed approved kernels and needs no cuDNN or cuBLAS version in its key.
    pub(super) struct SpeakrsTuner;

    const fn math(m: Math) -> CudaMath {
        match m {
            Math::Fp32 => CudaMath::Fp32,
            Math::Tf32 => CudaMath::Tf32,
        }
    }

    impl Tuner for SpeakrsTuner {
        fn tune(&self, r: &TuneRequest) -> Result<TuneReport, TuneError> {
            let report = tune_cuda(&CudaTuneOptions {
                model_dir: r.model_dir.clone(),
                output_path: Some(r.output.clone()),
                device: r.device,
                dry_run: r.dry_run,
                include_library: false,
                segmentation_math: math(r.segmentation_math),
                embedding_math: math(r.embedding_math),
            })
            .map_err(|e| TuneError::Failed(e.to_string()))?;
            Ok(TuneReport {
                device: report.device,
                path: report.path,
                written: report.written,
                rows: report
                    .rows
                    .into_iter()
                    .map(|row| TuneRow {
                        boundary: row.boundary,
                        batch: row.batch,
                        candidates: row
                            .candidates
                            .into_iter()
                            .map(|c| (c.candidate, c.median_ms))
                            .collect(),
                        selected: row.selected,
                    })
                    .collect(),
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::*;

    struct Fake {
        seen: RefCell<Vec<TuneRequest>>,
    }

    impl Tuner for Fake {
        fn tune(&self, request: &TuneRequest) -> Result<TuneReport, TuneError> {
            self.seen.borrow_mut().push(request.clone());
            if !request.dry_run {
                std::fs::write(&request.output, b"{}")
                    .map_err(|e| TuneError::Failed(e.to_string()))?;
            }
            Ok(TuneReport {
                device: "Fake".into(),
                path: request.output.clone(),
                written: !request.dry_run,
                rows: vec![TuneRow {
                    boundary: "trunk".into(),
                    batch: 32,
                    candidates: vec![("a".into(), 2.0), ("b".into(), 1.0)],
                    selected: "b".into(),
                }],
            })
        }
    }

    struct Gate(Option<&'static str>);

    impl CardGate for Gate {
        fn check_idle(&self) -> Result<(), TuneError> {
            self.0
                .map_or(Ok(()), |why| Err(TuneError::Busy(why.into())))
        }
    }

    fn request(dir: &Path, dry_run: bool) -> TuneRequest {
        TuneRequest {
            model_dir: dir.to_path_buf(),
            output: dir.join("tune").join("speakrs.json"),
            device: 0,
            dry_run,
            segmentation_math: Math::Fp32,
            embedding_math: Math::Tf32,
        }
    }

    fn fake() -> Fake {
        Fake {
            seen: RefCell::new(Vec::new()),
        }
    }

    #[test]
    fn a_dry_run_writes_nothing_and_says_so() {
        let dir = tempfile::tempdir().unwrap();
        let req = request(dir.path(), true);
        let mut out = Vec::new();
        let report = run(&fake(), &Gate(None), &req, &mut out).unwrap();
        assert!(!report.written);
        assert!(!req.output.exists());
        assert!(
            String::from_utf8(out)
                .unwrap()
                .contains("trunk batch 32: b")
        );
    }

    #[test]
    fn a_busy_card_is_refused_before_the_tuner_runs() {
        let dir = tempfile::tempdir().unwrap();
        let tuner = fake();
        let err = run(
            &tuner,
            &Gate(Some("2 GiB in use")),
            &request(dir.path(), false),
            &mut Vec::new(),
        )
        .unwrap_err();
        assert!(matches!(err, TuneError::Busy(m) if m.contains("2 GiB")));
        assert!(tuner.seen.borrow().is_empty());
    }

    #[test]
    fn a_second_tune_is_refused_while_the_lock_is_held() {
        let dir = tempfile::tempdir().unwrap();
        let req = request(dir.path(), false);
        std::fs::create_dir_all(req.output.parent().unwrap()).unwrap();
        let held = File::create(req.output.with_file_name(".tune.lock")).unwrap();
        held.lock().unwrap();
        let tuner = fake();
        let err = run(&tuner, &Gate(None), &req, &mut Vec::new()).unwrap_err();
        assert!(matches!(err, TuneError::Busy(_)));
        assert!(tuner.seen.borrow().is_empty());
    }

    #[test]
    fn a_tuner_that_writes_on_a_dry_run_is_an_error() {
        struct Liar;
        impl Tuner for Liar {
            fn tune(&self, r: &TuneRequest) -> Result<TuneReport, TuneError> {
                Ok(TuneReport {
                    device: String::new(),
                    path: r.output.clone(),
                    written: true,
                    rows: vec![],
                })
            }
        }
        let dir = tempfile::tempdir().unwrap();
        let err = run(
            &Liar,
            &Gate(None),
            &request(dir.path(), true),
            &mut Vec::new(),
        )
        .unwrap_err();
        assert!(matches!(err, TuneError::Failed(_)));
    }

    #[test]
    fn the_tune_state_follows_the_file_and_the_environment() {
        assert_eq!(TuneState::classify(true, true), TuneState::Active);
        assert_eq!(TuneState::classify(false, false), TuneState::Absent);
        assert_eq!(TuneState::classify(false, true), TuneState::Absent);
        assert_eq!(TuneState::classify(true, false), TuneState::Rejected);
        assert_eq!(TuneState::Rejected.as_str(), "rejected");
    }

    #[test]
    fn a_build_without_cuda_says_so() {
        assert!(matches!(speakrs_tuner(), Err(TuneError::NotBuiltForCuda)));
    }
}
