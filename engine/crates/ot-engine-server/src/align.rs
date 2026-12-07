//! Word timing by CTC forced alignment (lane RF-AL, `docs/design/v080_alignment_flag_plan.md`
//! section 6): the alignment models of `[models.align]`, one per language whose set is verified,
//! and the pass the job pipeline runs after recognition when a job lists the transcript's
//! language in `AsrOptions.align_languages`.
//!
//! Alignment is optional. A language whose set is not verified at its `dir` is not served (the
//! reason is logged and `/healthz` lists only the served ones); a verified set that fails to load
//! is a fault and is returned as one. The model runs where the Whisper model runs: the card the
//! process sees as ordinal 0, or the FP32 host reference on a CPU engine.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;

use ot_engine_align::{
    AlignDevice, AlignError, AlignProvenance, AlignReport, AlignSegment, AlignWord, Aligner,
    load_aligner,
};
use ot_engine_config::{EngineConfig, NativeDevice};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

use crate::models::manifest::Manifest;
use crate::models::provision::{self, State};

/// The feature a served alignment model adds.
pub const ALIGN_FEATURE: &str = "jobs.align";

/// One loaded language: its aligner and the provenance it stamps.
#[derive(Debug)]
struct Served {
    aligner: Arc<Aligner>,
    word_timing: String,
}

/// The served alignment models by ISO 639-1 code.
#[derive(Debug, Default)]
pub struct Alignment {
    by_language: BTreeMap<String, Served>,
}

/// The languages with a pinned set: `(code, model set, its directory in the config)`.
fn languages(cfg: &EngineConfig) -> [(&'static str, &'static str, &str); 1] {
    [("en", "align-en", cfg.models.align.en.dir.as_str())]
}

impl Alignment {
    /// The served languages, sorted.
    #[must_use]
    pub fn languages(&self) -> Vec<String> {
        self.by_language.keys().cloned().collect()
    }

    /// Whether nothing is served.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.by_language.is_empty()
    }

    /// An alignment over `aligner` for `language`, stamped `word_timing` (tests and the loader).
    #[must_use]
    pub fn with(mut self, language: &str, aligner: Aligner, word_timing: String) -> Self {
        self.by_language.insert(
            language.to_owned(),
            Served {
                aligner: Arc::new(aligner),
                word_timing,
            },
        );
        self
    }

    /// The aligner and `word_timing` for `language`, when one is served.
    #[must_use]
    pub fn get(&self, language: &str) -> Option<(Arc<Aligner>, String)> {
        self.by_language
            .get(language)
            .map(|s| (Arc::clone(&s.aligner), s.word_timing.clone()))
    }

    /// The aligner a job gets: the transcript's `language` when the job listed it and it is
    /// served.
    #[must_use]
    pub fn pick(&self, language: &str, asked: &[String]) -> Option<(Arc<Aligner>, String)> {
        if !asked.iter().any(|a| a.eq_ignore_ascii_case(language)) {
            return None;
        }
        self.get(language)
    }
}

/// Where the alignment models run: where the Whisper model runs.
#[must_use]
pub const fn device(native: NativeDevice) -> AlignDevice {
    match native {
        NativeDevice::Cpu => AlignDevice::Host,
        NativeDevice::Cuda => AlignDevice::Cuda { ordinal: 0 },
    }
}

/// Every language whose set is verified at its `dir`, loaded.
///
/// # Errors
///
/// The reason a verified set could not be loaded.
pub fn load_from_config(cfg: &EngineConfig) -> Result<Alignment, String> {
    let device = device(cfg.models.whisper_large_v3_turbo.native.device);
    let max_chunk_s = cfg.models.align.max_chunk_seconds;
    let manifest = Manifest::embedded().map_err(|e| e.to_string())?;
    let mut out = Alignment::default();
    for (language, set_name, dir) in languages(cfg) {
        let key = format!("models.align.{language}.dir");
        let status = provision::serve_status(set_name, &key, Path::new(dir));
        if status.state != State::Verified {
            tracing::info!(
                language,
                state = status.state.as_str(),
                reason = %status.reason,
                "no alignment model for this language; Whisper's word times stand"
            );
            continue;
        }
        let set = manifest.set(set_name).map_err(|e| e.to_string())?;
        let provenance = AlignProvenance {
            repository: set.repository.clone(),
            revision: set.revision.clone(),
            license: set.license.clone(),
        };
        let aligner = load_aligner(Path::new(dir), &provenance, device, max_chunk_s)
            .map_err(|e| format!("the alignment model for {language}: {e}"))?;
        let word_timing = format!("ctc-align:{}@{}", set.repository, set.revision);
        tracing::info!(language, ?device, max_chunk_s, %word_timing, "alignment model loaded");
        out = out.with(language, aligner, word_timing);
    }
    Ok(out)
}

/// Re-times the words of `segments` with `aligner` over the whole recording `pcm`.
///
/// # Errors
///
/// `UNAVAILABLE` when the device fails, `INTERNAL` when a re-timed word breaks the word
/// contract; a chunk that cannot be aligned keeps its times.
pub fn align_segments(
    aligner: &Aligner,
    pcm: &[f32],
    segments: &mut [pb::Segment],
) -> Result<AlignReport, EngineError> {
    let mut work: Vec<AlignSegment> = segments
        .iter()
        .map(|s| AlignSegment {
            start_s: s.start_s,
            end_s: s.end_s,
            words: s
                .words
                .iter()
                .map(|w| AlignWord {
                    text: w.word.clone(),
                    start_s: w.start_s,
                    end_s: w.end_s,
                })
                .collect(),
        })
        .collect();
    let report = aligner.align(pcm, &mut work).map_err(|e| match e {
        AlignError::Device(m) => EngineError::Unavailable(format!("alignment: {m}")),
        AlignError::Model(m) => EngineError::Internal(format!("alignment: {m}")),
    })?;
    for (si, (seg, done)) in segments.iter_mut().zip(work).enumerate() {
        let mut prev_start = f64::NEG_INFINITY;
        for (w, a) in seg.words.iter_mut().zip(done.words) {
            // The word contract `ot_engine_asr::validate_words` holds the recogniser to; the
            // aligner keeps it by construction, so a violation is a bug, not a bad chunk.
            if !(a.start_s < a.end_s && a.start_s >= prev_start) {
                return Err(EngineError::Internal(format!(
                    "alignment broke the word order of segment {si}: {a:?}"
                )));
            }
            prev_start = a.start_s;
            w.start_s = a.start_s;
            w.end_s = a.end_s;
        }
    }
    Ok(report)
}
