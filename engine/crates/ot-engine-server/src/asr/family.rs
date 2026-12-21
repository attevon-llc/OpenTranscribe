//! Which model family transcribes a job: the language-ID routing table, as pure functions the
//! recogniser calls.
//!
//! Parakeet has no "none of my languages" answer: given Japanese it writes fluent wrong text. So
//! whenever Parakeet could run, the language is identified first, and Parakeet runs only when
//! the language is one of its own. The decision has two steps: [`first`] settles everything the
//! request alone decides (rows 1 to 3 and 9 of the table) and otherwise asks for a probe;
//! [`after_probe`] settles the rest (rows 4 to 8) from the identified language; [`contradicts`]
//! is the check on probes spread over the recording (row 10). Row 11 (the token-confidence
//! safety net after decoding) is not built: nothing here reroutes a job that has started.
//!
//! | # | asked | task | language setting | LID on probe 0 | result | reason |
//! |---|---|---|---|---|---|---|
//! | 1 | whisper | any | any | not run | Whisper | `user_choice` |
//! | 2 | auto | translate | any | not run | Whisper | `auto_task_translate` |
//! | 2b | auto | transcribe | any | not run | Whisper, when the job has hotwords and Parakeet cannot boost them | `auto_vocabulary` |
//! | 3 | auto | transcribe | a code not in P | not run | Whisper | `auto_language_not_supported` |
//! | 4 | auto | transcribe | auto or a code in P | in P, confident | Parakeet | `auto_speed` |
//! | 5 | parakeet | transcribe | auto or a code in P | in P, confident | Parakeet | `user_choice` |
//! | 6 | auto or parakeet | transcribe | any | not in P, confident | reroute: Whisper; fail: refused | `lid_unsupported_language` |
//! | 7 | auto | transcribe | auto or a code in P | not confident | Whisper | `lid_low_confidence` |
//! | 8 | parakeet | transcribe | any | not confident | reroute: Whisper; fail: Parakeet | `lid_low_confidence` or `user_choice` |
//! | 9 | parakeet | translate, or a code not in P | any | not run | as row 6 | `lid_unsupported_language` |
//! | 10 | on Parakeet | | | most verify probes say not in P | Whisper | `lid_recheck` |
//!
//! `P` is the language set of the Parakeet model's descriptor.

use ot_engine_asr::{LanguageScore, ModelDescriptor, Task};
use ot_engine_core::EngineError;

use crate::ingest;

/// `Provenance.asr_routing_reason`: the family was the user's choice, nothing was rerouted.
pub(super) const USER_CHOICE: &str = "user_choice";
/// Auto asked for a translation, which Parakeet cannot do.
pub(super) const AUTO_TASK_TRANSLATE: &str = "auto_task_translate";
/// Auto with a language setting Parakeet does not have.
pub(super) const AUTO_LANGUAGE_NOT_SUPPORTED: &str = "auto_language_not_supported";
/// Auto, the language is Parakeet's: it ran for speed.
pub(super) const AUTO_SPEED: &str = "auto_speed";
/// Auto, the job carries a custom vocabulary, and Parakeet would drop it.
pub(super) const AUTO_VOCABULARY: &str = "auto_vocabulary";
/// The language is not Parakeet's (identified, or the one the request named).
pub(super) const LID_UNSUPPORTED_LANGUAGE: &str = "lid_unsupported_language";
/// The language could not be identified with confidence.
pub(super) const LID_LOW_CONFIDENCE: &str = "lid_low_confidence";
/// Probes spread over the recording found another language.
pub(super) const LID_RECHECK: &str = "lid_recheck";
/// Auto, and this engine serves no Parakeet model.
pub(super) const PARAKEET_NOT_SERVED: &str = "parakeet_not_served";

/// The family the request asked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Asked {
    /// Parakeet when it supports the language, else Whisper.
    Auto,
    /// Parakeet.
    Parakeet,
    /// Whisper.
    Whisper,
}

/// What the request asks of the recogniser, before anything is known about the audio.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Want {
    /// The family.
    pub(super) asked: Asked,
    /// An engine model id inside the family, empty for the family's default.
    pub(super) model: String,
    /// `AsrOptions.whisper_model`: the Whisper model a route that settles on Whisper runs when
    /// `model` is empty; empty for the slot's.
    pub(super) whisper: String,
    /// `ON_UNSUPPORTED_REROUTE`: run another family instead of refusing.
    pub(super) reroute: bool,
    /// The language setting, `None` for "detect".
    pub(super) language: Option<String>,
    /// Transcribe or translate.
    pub(super) task: Task,
    /// The job carries a custom vocabulary (hotwords).
    pub(super) hotwords: bool,
}

/// Which loaded models bias decoding towards hotwords (`AsrCapabilities::vocabulary_boost`),
/// which the descriptors do not carry.
#[derive(Debug, Clone, Copy)]
pub(super) struct Boost<'a> {
    /// The Whisper model of the slot.
    pub(super) whisper: bool,
    /// The loaded Parakeet models, in the order `first` is given them.
    pub(super) parakeet: &'a [bool],
}

/// The model that runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Target {
    /// The Whisper model of the slot.
    Whisper,
    /// The on-demand Whisper model at this index of the served ones, named by the request.
    WhisperOn(usize),
    /// The Parakeet model at this index of the loaded ones.
    Parakeet(usize),
}

/// A settled route.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Choice {
    /// What runs.
    pub(super) target: Target,
    /// `Provenance.asr_routing_reason`.
    pub(super) reason: String,
    /// The language setting is dropped and Whisper identifies the language itself.
    pub(super) redetect: bool,
}

/// What [`first`] settles.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum First {
    /// The request alone decided.
    Done(Choice),
    /// Parakeet could run: identify the language first.
    Probe(Probe),
}

/// A route waiting for the language of the audio.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Probe {
    asked: Asked,
    parakeet: usize,
    reroute: bool,
}

impl Probe {
    /// The Parakeet model the route would use: an index into the loaded ones.
    #[must_use]
    pub(super) fn parakeet(&self) -> usize {
        self.parakeet
    }
}

/// `Provenance.asr_warnings`: the job had a custom vocabulary and the model that ran cannot use
/// one (Parakeet).
pub(super) const WARN_VOCABULARY_NOT_APPLIED: &str = "vocabulary_not_applied";

/// Whether a job's custom vocabulary is lost: it has one and the model that runs cannot use it.
#[must_use]
pub(super) fn vocabulary_dropped(hotwords: bool, model_boosts: bool) -> bool {
    hotwords && !model_boosts
}

/// The language an English-only model decodes in, and the warning when another was named.
///
/// An English-only model has no language token: whatever the request says, it decodes English
/// (v0.7.0 forced `en` for it), so the result is labelled `en`, not the language asked for.
/// `Provenance.asr_warnings` carries `language_forced:<asked>` for the file's reader.
#[must_use]
pub(super) fn english_only_language(named: Option<&str>) -> (String, Option<String>) {
    let warning = named
        .filter(|code| *code != "en")
        .map(|code| format!("language_forced:{code}"));
    ("en".to_owned(), warning)
}

fn choice(target: Target, reason: &str) -> Choice {
    Choice {
        target,
        reason: reason.to_owned(),
        redetect: false,
    }
}

pub(super) fn not_served(
    what: &str,
    whisper: &ModelDescriptor,
    reroute: bool,
) -> Result<First, EngineError> {
    if reroute {
        Ok(First::Done(choice(
            Target::Whisper,
            &format!(
                "{what} is not served by this engine; ran {}",
                whisper.engine_id
            ),
        )))
    } else {
        Err(EngineError::ModelNotServed(format!(
            "{what} is not served by this engine (it serves {})",
            whisper.engine_id
        )))
    }
}

fn refused(why: &str) -> EngineError {
    ingest::invalid(&format!(
        "{why}, and the request does not allow another model"
    ))
}

/// Parakeet cannot take the job and the request is for it by name: Whisper, or a refusal.
fn unsupported_language(want: &Want, detail: &str) -> Result<First, EngineError> {
    if want.reroute {
        Ok(First::Done(choice(
            Target::Whisper,
            LID_UNSUPPORTED_LANGUAGE,
        )))
    } else {
        Err(refused(detail))
    }
}

/// The route of a request before the audio is looked at.
///
/// `parakeet` holds the loaded Parakeet models, the default first.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for a model of another family than asked or a task the model does not do,
/// or a language Parakeet lacks when the request forbids rerouting; `FAILED_PRECONDITION` for a
/// model this engine does not serve when it forbids rerouting.
pub(super) fn first(
    want: &Want,
    whisper: &ModelDescriptor,
    parakeet: &[&ModelDescriptor],
    boost: Boost<'_>,
) -> Result<First, EngineError> {
    let named_parakeet = parakeet.iter().position(|d| d.engine_id == want.model);
    let named_whisper = want.model == whisper.engine_id;
    if !want.model.is_empty() && !named_whisper && named_parakeet.is_none() {
        return not_served(&format!("model {:?}", want.model), whisper, want.reroute);
    }
    let asked = match (want.asked, named_whisper, named_parakeet) {
        (Asked::Whisper, _, Some(_)) => {
            return Err(ingest::invalid(&format!(
                "model {:?} is not a Whisper model",
                want.model
            )));
        }
        (Asked::Parakeet, true, _) => {
            return Err(ingest::invalid(&format!(
                "model {:?} is not a Parakeet model",
                want.model
            )));
        }
        (Asked::Auto, true, _) => Asked::Whisper,
        (asked, _, _) => asked,
    };
    if asked == Asked::Whisper {
        return whisper_run(want, whisper, USER_CHOICE);
    }
    let Some(index) = named_parakeet.or_else(|| (!parakeet.is_empty()).then_some(0)) else {
        return match asked {
            Asked::Parakeet => not_served("Parakeet", whisper, want.reroute),
            _ => whisper_run(want, whisper, PARAKEET_NOT_SERVED),
        };
    };
    if want.task == Task::Translate {
        return match asked {
            Asked::Auto => whisper_run(want, whisper, AUTO_TASK_TRANSLATE),
            _ => unsupported_language(want, "Parakeet does not translate"),
        };
    }
    // A vocabulary Parakeet would drop is worth more than its speed: Whisper biases decoding
    // with it. A job that names Parakeet (by family or by model) keeps it.
    if asked == Asked::Auto
        && want.hotwords
        && named_parakeet.is_none()
        && boost.whisper
        && !boost.parakeet.get(index).copied().unwrap_or(false)
    {
        return whisper_run(want, whisper, AUTO_VOCABULARY);
    }
    if let Some(code) = want.language.as_deref()
        && !parakeet[index].speaks(code)
    {
        return match asked {
            Asked::Auto => whisper_run(want, whisper, AUTO_LANGUAGE_NOT_SUPPORTED),
            _ => unsupported_language(want, &format!("Parakeet does not transcribe {code:?}")),
        };
    }
    Ok(First::Probe(Probe {
        asked,
        parakeet: index,
        reroute: want.reroute,
    }))
}

/// The route of a request that names an on-demand Whisper model (`index` of the served ones,
/// `model` its descriptor): that model runs, the user's choice, whatever the family asked.
///
/// # Errors
///
/// `INVALID_ARGUMENT` when the request asks for Parakeet by name or for a task the model's
/// weights do not do.
pub(super) fn on_demand(
    want: &Want,
    model: &ModelDescriptor,
    index: usize,
) -> Result<First, EngineError> {
    if want.asked == Asked::Parakeet {
        return Err(ingest::invalid(&format!(
            "model {:?} is not a Parakeet model",
            want.model
        )));
    }
    if !model.supports(want.task) {
        return Err(ingest::invalid(&format!(
            "{} does not translate",
            model.engine_id
        )));
    }
    Ok(First::Done(choice(Target::WhisperOn(index), USER_CHOICE)))
}

/// The on-demand Whisper model a request's route runs whenever it settles on Whisper
/// (`AsrOptions.whisper_model`), given `served`, that name's index among the on-demand models.
///
/// `None` for the slot's model: the request names a `model` itself, names no Whisper, or names
/// the slot's.
///
/// # Errors
///
/// `FAILED_PRECONDITION` (`MODEL_NOT_SERVED`) for a Whisper model this engine does not serve,
/// whatever the request's `on_unsupported`: the deployment chose that model, and another one running in its place would
/// hide that it is missing.
pub(super) fn whisper_choice(
    want: &Want,
    slot: &ModelDescriptor,
    served: Option<usize>,
) -> Result<Option<usize>, EngineError> {
    if !want.model.is_empty() || want.whisper.is_empty() || want.whisper == slot.engine_id {
        return Ok(None);
    }
    served.map(Some).ok_or_else(|| {
        EngineError::ModelNotServed(format!(
            "Whisper model {:?} is not served by this engine (it serves {} and its installed \
             models)",
            want.whisper, slot.engine_id
        ))
    })
}

/// Whisper runs: refused when its weights cannot do the task.
fn whisper_run(want: &Want, whisper: &ModelDescriptor, reason: &str) -> Result<First, EngineError> {
    if !whisper.supports(want.task) {
        return Err(ingest::invalid(&format!(
            "{} does not translate, and this engine serves no model that does",
            whisper.engine_id
        )));
    }
    Ok(First::Done(choice(Target::Whisper, reason)))
}

/// The route once the language of the first speech is known.
///
/// `lid` is the language Whisper identified and its probability; `min_confidence` is
/// `[lid] min_confidence`.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for a confident language Parakeet lacks when the request forbids
/// rerouting.
pub(super) fn after_probe(
    probe: &Probe,
    lid: &LanguageScore,
    parakeet: &ModelDescriptor,
    min_confidence: f32,
) -> Result<Choice, EngineError> {
    let confident = lid.probability >= min_confidence;
    let target = Target::Parakeet(probe.parakeet);
    match (confident, parakeet.speaks(&lid.code), probe.asked) {
        (true, true, Asked::Auto) => Ok(choice(target, AUTO_SPEED)),
        (true, true, _) => Ok(choice(target, USER_CHOICE)),
        (true, false, _) if probe.reroute => Ok(Choice {
            redetect: true,
            ..choice(Target::Whisper, LID_UNSUPPORTED_LANGUAGE)
        }),
        (true, false, _) => Err(refused(&format!(
            "the audio is {:?}, which Parakeet does not transcribe",
            lid.code
        ))),
        (false, _, Asked::Auto) => Ok(choice(Target::Whisper, LID_LOW_CONFIDENCE)),
        (false, _, _) if probe.reroute => Ok(choice(Target::Whisper, LID_LOW_CONFIDENCE)),
        (false, _, _) => Ok(choice(target, USER_CHOICE)),
    }
}

/// Whether probes spread over the recording say the language is not Parakeet's: most of them
/// name a language outside its set, each with at least `min_confidence`.
#[must_use]
pub(super) fn contradicts(
    parakeet: &ModelDescriptor,
    probes: &[LanguageScore],
    min_confidence: f32,
) -> bool {
    let against = probes
        .iter()
        .filter(|p| p.probability >= min_confidence && !parakeet.speaks(&p.code))
        .count();
    against > 0 && 2 * against > probes.len()
}

#[cfg(test)]
mod tests;
