//! The checks every `Text` call goes through before it is queued and after its backend
//! answers: model lookup, option bounds, one result per input, spans inside their text.

use std::sync::Arc;

use ot_engine_core::{EngineError, UserMessage};

use crate::backend::{CodePointRange, ModelInfo, NerOptions, TextSpan};
use crate::error::TextError;
use crate::limits::check_texts;
use crate::roles::Role;

pub(crate) fn invalid(message: impl Into<String>) -> TextError {
    TextError::Engine(EngineError::InvalidArgument(UserMessage(message.into())))
}

pub(crate) fn internal(message: impl Into<String>) -> EngineError {
    EngineError::Internal(message.into())
}

pub(crate) fn find<T: ?Sized>(
    models: &[Arc<T>],
    role: Role,
    id: &str,
    info: impl Fn(&T) -> &ModelInfo,
) -> Result<Arc<T>, TextError> {
    if id.is_empty() {
        return Err(invalid("model_id is required"));
    }
    models
        .iter()
        .find(|m| info(m).id == id)
        .cloned()
        .ok_or_else(|| TextError::ModelNotServed {
            role,
            model: id.to_owned(),
        })
}

pub(crate) fn same_count<T>(what: &str, got: &[T], want: usize) -> Result<(), EngineError> {
    if got.len() == want {
        Ok(())
    } else {
        Err(internal(format!(
            "the {what} backend returned {} results for {want} inputs",
            got.len()
        )))
    }
}

/// Every span lies inside its text, in code points (a byte offset past the text is caught here
/// before it reaches a client).
pub(crate) fn spans_inside(
    texts: &[String],
    spans: &[Vec<CodePointRange>],
) -> Result<(), EngineError> {
    for (text, ranges) in texts.iter().zip(spans) {
        let len = text.chars().count();
        if let Some(bad) = ranges
            .iter()
            .find(|r| r.start > r.end || r.end as usize > len)
        {
            return Err(internal(format!(
                "a backend returned the span {}..{} for a text of {len} code points",
                bad.start, bad.end
            )));
        }
    }
    Ok(())
}

fn ranges(spans: &[Vec<TextSpan>]) -> Vec<Vec<CodePointRange>> {
    spans
        .iter()
        .map(|s| {
            s.iter()
                .map(|t| CodePointRange {
                    start: t.start,
                    end: t.end,
                })
                .collect()
        })
        .collect()
}

pub(crate) fn checked_spans(
    what: &str,
    texts: &[String],
    spans: Vec<Vec<TextSpan>>,
) -> Result<Vec<Vec<TextSpan>>, EngineError> {
    same_count(what, &spans, texts.len())?;
    spans_inside(texts, &ranges(&spans))?;
    Ok(spans)
}

pub(crate) fn check_ner_options(o: &NerOptions) -> Result<(), TextError> {
    if o.labels.is_empty() {
        return Err(invalid("labels must name at least one entity"));
    }
    check_texts("labels", &o.labels)?;
    if !(0.0..=1.0).contains(&o.threshold) {
        return Err(invalid("threshold must be between 0 and 1"));
    }
    Ok(())
}
