//! scriptrs behind [`SliceScheduler`] (feature `parakeet`, which needs the U1 patch for the
//! cache budget, `engine/upstream/UPSTREAM_PRS.md`).
//!
//! Everything scriptrs-specific is here, so the backend, the rotation and the registry glue
//! build and test without it:
//!
//! - the bundle: the pinned files are staged as symlinks in the layout `from_native_dir` reads
//!   (`parakeet-v3/model.safetensors`), FP16 encoder weights (scriptrs' default, the same WER as
//!   FP32), both shape caches bounded by `cache_budget_mb`;
//! - one `TranscriptionScheduler` for the loaded model, long-form `Fast` mode (no scriptrs
//!   VAD: the engine's decides what is sent), language `Auto` inside the model's allow-list.
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/> (`ModelBundle`, `SchedulerConfig`,
//! `TranscriptionScheduler`, `PendingTranscription`), README "CUDA".

use std::num::{NonZeroU32, NonZeroUsize};
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_engine_gpu::{Lease, LoadError};
use scriptrs::{
    CacheBudget, LongFormConfig, LongFormMode, LongFormTranscriptionPipeline, ModelBundle,
    ParakeetDeployment, PendingTranscription, Precision, SchedulerConfig, TimedToken,
    TranscriptionError, TranscriptionScheduler,
};

use crate::parakeet::config::ParakeetConfig;
use crate::parakeet::scheduler::{PendingSlice, SchedulerFactory, SliceError, SliceScheduler};
use crate::parakeet::words::Token;

/// Which Parakeet checkpoint a model id names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Version {
    /// English only (`parakeet-tdt-0_6b-v2`).
    V2,
    /// 25 European languages (`parakeet-tdt-0_6b-v3`).
    V3,
    /// The light English hybrid, on its TDT head (`parakeet-tdt-ctc-110m`, scriptrs patch U15).
    Tdt110m,
}

impl Version {
    /// The checkpoint of a descriptor's `engine_id`.
    #[must_use]
    pub fn from_engine_id(id: &str) -> Option<Self> {
        match id {
            "parakeet-tdt-0_6b-v2" => Some(Self::V2),
            "parakeet-tdt-0_6b-v3" => Some(Self::V3),
            "parakeet-tdt-ctc-110m" => Some(Self::Tdt110m),
            _ => None,
        }
    }

    /// The vocabulary file the checkpoint ships with, beside `model.safetensors`.
    #[must_use]
    pub fn vocab_file(self) -> String {
        Path::new(self.deployment().layout().vocab())
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default()
    }

    fn deployment(self) -> ParakeetDeployment {
        match self {
            Self::V2 => ParakeetDeployment::v2(),
            Self::V3 => ParakeetDeployment::v3(),
            Self::Tdt110m => ParakeetDeployment::tdt_ctc_110m(),
        }
    }
}

/// Starts scriptrs' scheduler when the registry loads the model.
#[derive(Debug, Clone)]
pub struct ScriptrsFactory {
    version: Version,
    config: ParakeetConfig,
}

impl ScriptrsFactory {
    /// A factory for `version` with the backend's configuration.
    #[must_use]
    pub fn new(version: Version, config: ParakeetConfig) -> Self {
        Self { version, config }
    }

    /// Links the pinned files into the layout scriptrs reads, and returns its root.
    fn stage(&self) -> Result<PathBuf, LoadError> {
        let layout = self.version.deployment().layout();
        let vocab_rel = Path::new(layout.vocab());
        let vocab_name = vocab_rel
            .file_name()
            .ok_or_else(|| LoadError::Failed("the deployment names no vocabulary file".into()))?;
        let dir = vocab_rel.parent().unwrap_or_else(|| Path::new(""));
        let target = self.config.stage_dir.join(dir);
        std::fs::create_dir_all(&target)
            .map_err(|e| LoadError::Failed(format!("{}: {e}", target.display())))?;
        for name in [std::ffi::OsStr::new("model.safetensors"), vocab_name] {
            let (from, to) = (self.config.model_dir.join(name), target.join(name));
            if !from.is_file() {
                return Err(LoadError::Failed(format!(
                    "{} is not provisioned",
                    from.display()
                )));
            }
            match std::fs::remove_file(&to) {
                Ok(()) => {}
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(LoadError::Failed(format!("{}: {e}", to.display()))),
            }
            symlink(&from, &to).map_err(|e| LoadError::Failed(format!("{}: {e}", to.display())))?;
        }
        Ok(self.config.stage_dir.clone())
    }

    fn scheduler_config(&self) -> SchedulerConfig {
        let s = &self.config.scheduler;
        let widen = |n: u32| usize::try_from(n).unwrap_or(usize::MAX);
        SchedulerConfig {
            max_requests: widen(s.max_requests),
            decoder_rows: widen(s.decoder_rows),
            frames_per_batch: widen(s.frames_per_batch),
            min_batch: widen(s.min_batch),
            max_batch: widen(s.max_batch),
            workers: widen(s.feature_workers),
            batch_wait: s.batch_wait,
            ..SchedulerConfig::default()
        }
    }
}

fn load_error(e: &TranscriptionError) -> LoadError {
    let text = e.to_string();
    if is_oom(&text) {
        LoadError::OutOfMemory
    } else {
        LoadError::Failed(text)
    }
}

/// Whether a CUDA error message is an allocation failure (cudakit reports the driver's name).
fn is_oom(text: &str) -> bool {
    text.contains("OUT_OF_MEMORY") || text.to_ascii_lowercase().contains("out of memory")
}

fn slice_error(e: &TranscriptionError) -> SliceError {
    let text = e.to_string();
    if is_oom(&text) {
        SliceError::Oom(text)
    } else {
        SliceError::Failed(text)
    }
}

impl SchedulerFactory for ScriptrsFactory {
    fn start(&self, _weights: &Lease) -> Result<Arc<dyn SliceScheduler>, LoadError> {
        let root = self.stage()?;
        let budget = usize::try_from(u64::from(self.config.scheduler.cache_budget_mb) << 20)
            .map_err(|_| LoadError::Failed("cache_budget_mb does not fit in usize".into()))?;
        let bundle = ModelBundle::from_native_dir(root, self.version.deployment())
            .with_precision(Precision::Fp16)
            .with_cache_budget(CacheBudget::Bytes(budget));
        let mut long_form = LongFormConfig::for_bundle(&bundle);
        long_form.mode = LongFormMode::Fast;
        let pipeline =
            LongFormTranscriptionPipeline::from_bundle(bundle).map_err(|e| load_error(&e))?;
        let scheduler = pipeline
            .into_scheduler_with_config(long_form, self.scheduler_config())
            .map_err(|e| load_error(&e))?;
        Ok(Arc::new(Scriptrs(scheduler)))
    }
}

struct Scriptrs(TranscriptionScheduler);

struct Pending(PendingTranscription);

impl SliceScheduler for Scriptrs {
    fn submit(&self, audio: Arc<[f32]>, urgent: bool) -> Result<Box<dyn PendingSlice>, SliceError> {
        let pending = if urgent {
            self.0.submit_urgent(audio)
        } else {
            self.0.submit(audio)
        };
        pending
            .map(|p| Box::new(Pending(p)) as Box<dyn PendingSlice>)
            .map_err(|e| slice_error(&e))
    }

    fn cap_batch_launch(&self, windows: Option<NonZeroU32>) {
        let cap = windows.and_then(|w| usize::try_from(w.get()).ok().and_then(NonZeroUsize::new));
        self.0.set_backlog_batch_limit(cap);
    }
}

impl PendingSlice for Pending {
    fn wait(self: Box<Self>) -> Result<Vec<Token>, SliceError> {
        let result = self.0.wait().map_err(|e| slice_error(&e))?;
        Ok(result.tokens.into_iter().map(token).collect())
    }
}

fn token(t: TimedToken) -> Token {
    Token {
        text: t.text,
        start_s: t.start,
        end_s: t.end,
        confidence: t.confidence,
    }
}

#[cfg(test)]
mod tests {
    use scriptrs::{ParakeetLanguage, V3_LANGUAGES};

    use super::*;
    use crate::descriptors::{Descriptors, LanguageSet};

    #[test]
    fn descriptor_languages_equal_scriptrs_v3() {
        let docs = Descriptors::embedded().expect("the embedded descriptors parse");
        let d = docs
            .by_engine_id("parakeet-tdt-0_6b-v3")
            .expect("v3 is described");
        let LanguageSet::Codes(mut codes) = d.languages.clone() else {
            panic!("v3 lists its languages");
        };
        codes.sort();
        let mut upstream: Vec<&str> = V3_LANGUAGES
            .iter()
            .map(|l: &ParakeetLanguage| l.code())
            .collect();
        upstream.sort_unstable();
        assert_eq!(codes, upstream);
    }

    #[test]
    fn engine_ids_name_their_checkpoint() {
        assert_eq!(
            Version::from_engine_id("parakeet-tdt-0_6b-v2"),
            Some(Version::V2)
        );
        assert_eq!(
            Version::from_engine_id("parakeet-tdt-0_6b-v3"),
            Some(Version::V3)
        );
        assert_eq!(
            Version::from_engine_id("parakeet-tdt-ctc-110m"),
            Some(Version::Tdt110m)
        );
        assert_eq!(Version::from_engine_id("whisper-large-v3-turbo"), None);
    }

    #[test]
    fn the_110m_checkpoint_is_staged_where_its_deployment_reads_it() {
        assert_eq!(Version::Tdt110m.vocab_file(), "vocab.txt");
        let layout = Version::Tdt110m.deployment().layout();
        assert_eq!(layout.vocab(), "parakeet-tdt-ctc-110m/vocab.txt");
    }

    #[test]
    fn oom_messages_are_recognised() {
        assert!(is_oom("CUDA: CUDA_ERROR_OUT_OF_MEMORY"));
        assert!(!is_oom("CUDA: invalid argument"));
    }
}
