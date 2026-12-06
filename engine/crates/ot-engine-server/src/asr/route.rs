//! A request's `AsrOptions` to the model this engine serves and the options it decodes with.
//!
//! The engine serves one recogniser (the native Whisper model of the configuration). A request
//! for it, for its family's default or for `AUTO` runs it. A request for anything else is
//! refused, or, with `ON_UNSUPPORTED_REROUTE`, runs it with the reason in
//! `Provenance.asr_routing_reason` (contract `AsrFamily` and `OnUnsupported`). Field mapping
//! follows v0.7.0's transcriber: hotwords joined with `", "`, an empty language detected, the
//! model's beam when none is given.

use ot_engine_asr::{AsrOptions, ModelDescriptor, Task, VadOptions};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

use crate::ingest;

/// What a routed request runs.
#[derive(Debug, Clone, PartialEq)]
pub struct Routed {
    /// The decode options.
    pub opts: AsrOptions,
    /// Why the model differs from the one asked for; empty when it does not.
    pub reason: String,
}

fn not_served(what: &str, served: &ModelDescriptor, reroute: bool) -> Result<String, EngineError> {
    if reroute {
        Ok(format!(
            "{what} is not served by this engine; ran {}",
            served.engine_id
        ))
    } else {
        Err(EngineError::FailedPrecondition(format!(
            "{what} is not served by this engine (it serves {})",
            served.engine_id
        )))
    }
}

/// The routing reason, or the refusal, of the family and model asked for.
fn model(
    req: &pb::AsrOptions,
    served: &ModelDescriptor,
    reroute: bool,
) -> Result<String, EngineError> {
    match req.family() {
        pb::AsrFamily::Unspecified => Err(ingest::invalid("asr.family is unspecified")),
        pb::AsrFamily::External => Err(ingest::invalid(
            "asr.family EXTERNAL has no recogniser to route to",
        )),
        pb::AsrFamily::Parakeet => not_served("Parakeet", served, reroute),
        pb::AsrFamily::Whisper | pb::AsrFamily::Auto => {
            if req.model.is_empty() || req.model == served.engine_id {
                Ok(String::new())
            } else {
                not_served(&format!("model {:?}", req.model), served, reroute)
            }
        }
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

/// Routes `req` to `served`.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for an unspecified family or policy, a task the model does not do, or
/// options out of range; `FAILED_PRECONDITION` for a model this engine does not serve when the
/// request does not allow a reroute.
#[expect(
    clippy::cast_possible_truncation,
    reason = "thresholds and penalties are small; the decoder takes them as f32"
)]
pub fn route(req: &pb::AsrOptions, served: &ModelDescriptor) -> Result<Routed, EngineError> {
    let reroute = match req.on_unsupported() {
        pb::OnUnsupported::Unspecified => {
            return Err(ingest::invalid("asr.on_unsupported is unspecified"));
        }
        pb::OnUnsupported::Reroute => true,
        pb::OnUnsupported::Fail => false,
    };
    let reason = model(req, served, reroute)?;
    let task = match req.task() {
        pb::AsrTask::Translate => Task::Translate,
        pb::AsrTask::Transcribe | pb::AsrTask::Unspecified => Task::Transcribe,
    };
    if !served.supports(task) {
        return Err(ingest::invalid(&format!(
            "{} does not translate, and this engine serves no model that does",
            served.engine_id
        )));
    }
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
    };
    opts.validate().map_err(EngineError::from)?;
    Ok(Routed { opts, reason })
}

#[cfg(test)]
mod tests {
    use ot_engine_asr::Descriptors;

    use super::*;

    type Res = Result<(), Box<dyn std::error::Error>>;

    fn turbo() -> Result<ModelDescriptor, Box<dyn std::error::Error>> {
        Ok(Descriptors::embedded()?
            .by_engine_id("whisper-large-v3-turbo")?
            .clone())
    }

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
    fn the_served_model_runs_with_v070s_options() -> Res {
        let routed = route(&app_request(), &turbo()?)?;
        assert_eq!(routed.reason, "");
        let o = routed.opts;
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
        let auto = pb::AsrOptions {
            family: pb::AsrFamily::Auto.into(),
            model: String::new(),
            ..app_request()
        };
        assert_eq!(route(&auto, &turbo()?)?.reason, "");
        Ok(())
    }

    #[test]
    fn another_model_is_rerouted_with_a_reason_or_refused() -> Res {
        let served = turbo()?;
        for (family, model) in [
            (pb::AsrFamily::Parakeet, "parakeet-tdt-0.6b-v3"),
            (pb::AsrFamily::Whisper, "whisper-large-v3"),
        ] {
            let ask = |policy: pb::OnUnsupported| pb::AsrOptions {
                family: family.into(),
                model: model.into(),
                on_unsupported: policy.into(),
                ..app_request()
            };
            let routed = route(&ask(pb::OnUnsupported::Reroute), &served)?;
            assert!(
                routed.reason.ends_with("ran whisper-large-v3-turbo"),
                "{}",
                routed.reason
            );
            let refused = route(&ask(pb::OnUnsupported::Fail), &served);
            assert!(
                matches!(refused, Err(EngineError::FailedPrecondition(_))),
                "{refused:?}"
            );
        }
        Ok(())
    }

    #[test]
    fn what_cannot_be_decoded_is_invalid() -> Res {
        let served = turbo()?;
        let mut cases = vec![
            pb::AsrOptions {
                family: pb::AsrFamily::Unspecified.into(),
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
            let refused = route(&case, &served);
            assert!(
                matches!(refused, Err(EngineError::InvalidArgument(_))),
                "{case:?}: {refused:?}"
            );
        }
        Ok(())
    }
}
