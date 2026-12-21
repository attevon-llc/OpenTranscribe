//! A request's `AsrOptions` as what the recogniser is asked ([`Want`]) and the options it decodes
//! with.
//!
//! Which model runs is not decided here: that needs the models this engine loaded and, for
//! Parakeet, the language of the audio (`family`). Field mapping follows v0.7.0's transcriber:
//! hotwords joined with `", "`, an empty language detected, the model's beam when none is given.

use ot_engine_asr::{AsrOptions, Task, VadOptions};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

use super::family::{Asked, Want};
use crate::ingest;

/// What a request asks: the decode options and the family and model wanted.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Ask {
    /// The decode options.
    pub(super) opts: AsrOptions,
    /// The family and model, the language setting, the task and whether to reroute.
    pub(super) want: Want,
}

fn asked(req: &pb::AsrOptions) -> Result<Asked, EngineError> {
    match req.family() {
        pb::AsrFamily::Unspecified => Err(ingest::invalid("asr.family is unspecified")),
        pb::AsrFamily::External => Err(ingest::invalid(
            "asr.family EXTERNAL has no recogniser to route to",
        )),
        pb::AsrFamily::Auto => Ok(Asked::Auto),
        pb::AsrFamily::Parakeet => Ok(Asked::Parakeet),
        pb::AsrFamily::Whisper => Ok(Asked::Whisper),
    }
}

fn vad(v: Option<&pb::Vad>) -> Result<VadOptions, EngineError> {
    let d = VadOptions::default();
    let Some(v) = v else {
        return Ok(d);
    };
    if !v.enabled {
        return Err(ingest::invalid(
            "asr.vad.enabled = false: the batched Whisper pipeline windows the audio by speech",
        ));
    }
    if v.offset.is_some() {
        return Err(ingest::invalid(
            "asr.vad.offset is not served: the offset is the onset minus 0.15, as in v0.7.0",
        ));
    }
    #[expect(
        clippy::cast_possible_truncation,
        reason = "a probability threshold; faster-whisper compares it in float32"
    )]
    let threshold = v.onset.map_or(d.threshold, |t| t as f32);
    Ok(VadOptions {
        enabled: true,
        threshold,
        min_silence_ms: v.min_silence_ms.unwrap_or(d.min_silence_ms),
        min_speech_ms: v.min_speech_ms.unwrap_or(d.min_speech_ms),
        speech_pad_ms: v.speech_pad_ms.unwrap_or(d.speech_pad_ms),
    })
}

/// v0.7.0's `hotwords`: the terms trimmed, empty ones dropped, joined with `", "`.
fn hotwords(terms: &[String]) -> Option<String> {
    let terms: Vec<&str> = terms
        .iter()
        .map(|t| t.trim())
        .filter(|t| !t.is_empty())
        .collect();
    (!terms.is_empty()).then(|| terms.join(", "))
}

/// Reads what `req` asks.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for an unspecified family or policy, or options out of range.
#[expect(
    clippy::cast_possible_truncation,
    reason = "thresholds and penalties are small; the decoder takes them as f32"
)]
pub(super) fn ask(req: &pb::AsrOptions) -> Result<Ask, EngineError> {
    let reroute = match req.on_unsupported() {
        pb::OnUnsupported::Unspecified => {
            return Err(ingest::invalid("asr.on_unsupported is unspecified"));
        }
        pb::OnUnsupported::Reroute => true,
        pb::OnUnsupported::Fail => false,
    };
    let family = asked(req)?;
    let task = match req.task() {
        pb::AsrTask::Translate => Task::Translate,
        pb::AsrTask::Transcribe | pb::AsrTask::Unspecified => Task::Transcribe,
    };
    let defaults = AsrOptions::default();
    let opts = AsrOptions {
        language: (!req.language.is_empty()).then(|| req.language.clone()),
        task,
        beam: if req.beam == 0 {
            defaults.beam
        } else {
            req.beam
        },
        batch_class_cap: (req.batch_class_cap != 0).then_some(req.batch_class_cap),
        vad: vad(req.vad.as_ref())?,
        hotwords: hotwords(&req.hotwords),
        initial_prompt: (!req.initial_prompt.is_empty()).then(|| req.initial_prompt.clone()),
        hallucination_silence_threshold: req.hallucination_silence_threshold.map(|t| t as f32),
        repetition_penalty: req
            .repetition_penalty
            .map_or(defaults.repetition_penalty, |p| p as f32),
        word_timestamps: req.word_timestamps,
        // Live sessions only: a batch request is never decoded under a streaming policy.
        alignatt: None,
    };
    opts.validate().map_err(EngineError::from)?;
    let want = Want {
        asked: family,
        model: req.model.clone(),
        whisper: req.whisper_model.clone(),
        reroute,
        language: opts.language.clone(),
        task,
        hotwords: opts.hotwords.is_some(),
    };
    Ok(Ask { opts, want })
}

#[cfg(test)]
mod tests {
    use super::*;

    type Res = Result<(), Box<dyn std::error::Error>>;

    /// What v0.7.0's request builder sends for a Whisper job.
    fn app_request() -> pb::AsrOptions {
        pb::AsrOptions {
            family: pb::AsrFamily::Whisper.into(),
            model: "whisper-large-v3-turbo".into(),
            on_unsupported: pb::OnUnsupported::Fail.into(),
            task: pb::AsrTask::Transcribe.into(),
            hotwords: vec!["Karpathy".into(), " nanoGPT ".into(), " ".into()],
            vad: Some(pb::Vad {
                enabled: true,
                onset: Some(0.5),
                min_silence_ms: Some(2000),
                min_speech_ms: Some(250),
                speech_pad_ms: Some(400),
                ..Default::default()
            }),
            word_timestamps: true,
            ..Default::default()
        }
    }

    #[test]
    fn a_request_reads_as_v070s_options_and_the_family_wanted() -> Res {
        let got = ask(&app_request())?;
        let o = got.opts;
        assert_eq!(o.language, None, "an empty language is detected");
        assert_eq!(o.beam, 5, "beam 0 takes the model's default");
        assert_eq!(o.hotwords.as_deref(), Some("Karpathy, nanoGPT"));
        assert_eq!(o.initial_prompt, None);
        assert_eq!(o.batch_class_cap, None);
        assert_eq!(
            o.vad,
            VadOptions {
                enabled: true,
                threshold: 0.5,
                min_silence_ms: 2000,
                min_speech_ms: 250,
                speech_pad_ms: 400,
            }
        );
        assert_eq!(
            got.want,
            Want {
                asked: Asked::Whisper,
                model: "whisper-large-v3-turbo".into(),
                whisper: String::new(),
                reroute: false,
                language: None,
                task: Task::Transcribe,
                hotwords: true,
            }
        );
        let auto = pb::AsrOptions {
            family: pb::AsrFamily::Auto.into(),
            model: String::new(),
            on_unsupported: pb::OnUnsupported::Reroute.into(),
            language: "de".into(),
            task: pb::AsrTask::Translate.into(),
            ..app_request()
        };
        let want = ask(&auto)?.want;
        assert_eq!(
            (
                want.asked,
                want.reroute,
                want.language.as_deref(),
                want.task
            ),
            (Asked::Auto, true, Some("de"), Task::Translate)
        );
        Ok(())
    }

    #[test]
    fn what_cannot_be_decoded_is_invalid() {
        let mut cases = vec![
            pb::AsrOptions {
                family: pb::AsrFamily::Unspecified.into(),
                ..app_request()
            },
            pb::AsrOptions {
                family: pb::AsrFamily::External.into(),
                ..app_request()
            },
            pb::AsrOptions {
                on_unsupported: pb::OnUnsupported::Unspecified.into(),
                ..app_request()
            },
            pb::AsrOptions {
                word_timestamps: false,
                ..app_request()
            },
        ];
        for vad in [
            pb::Vad {
                enabled: false,
                ..Default::default()
            },
            pb::Vad {
                enabled: true,
                offset: Some(0.3),
                ..Default::default()
            },
        ] {
            cases.push(pb::AsrOptions {
                vad: Some(vad),
                ..app_request()
            });
        }
        for case in cases {
            let refused = ask(&case);
            assert!(
                matches!(refused, Err(EngineError::InvalidArgument(_))),
                "{case:?}: {refused:?}"
            );
        }
    }
}
