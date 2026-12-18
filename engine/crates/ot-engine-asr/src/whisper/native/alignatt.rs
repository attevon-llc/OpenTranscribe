//! A live update decoded under AlignAtt ([`AlignAttRequest`]) on the native backend: the decoder
//! input `ufal/SimulStreaming`'s `PaddedAlignAttWhisper` builds, and the words of the tokens
//! [`ot_whisper::alignatt::decide`] keeps (`simul_whisper.py` and `simulstreaming_whisper.py` at
//! commit `077ea37d5ab4ff98bc567e4507f140dc4e5d5ad6`, MIT).
//!
//! - **Input.** `[<|startofprev|> context]`, the start sequence and `<|notimestamps|>`, then the
//!   forced tokens (`_current_tokens`). The context first takes the text of the retired tokens
//!   (`TokenBuffer.append_token_ids`), then loses whole words from its start while it holds more
//!   than 448 tokens or the input more than 428 (`trim_context`, `trim_words`).
//! - **Decode.** Greedy, the lane's suppression, the alignment heads captured at every fed
//!   position ([`ot_whisper::lane::LaneWindow::capture`]); the audio is zero-padded to 30 s before
//!   the log-mel, as `openai/whisper` pads it (`PadMode::AudioZero`).
//! - **Words.** The kept tokens split as the tokenizer splits them; a word starts at the attended
//!   frame of its first token's step and ends at its last token's (`timestamped_text`).
//!
//! Deviations from the reference:
//!
//! | Deviation | Why |
//! |---|---|
//! | The lane's suppression list (faster-whisper's `suppress_tokens=[-1]` set) instead of the reference's special tokens | a lane shares one list; the reference's adds the language tokens and `<|notimestamps|>`, which never follow the start sequence, and lacks the non-speech symbols |
//! | A word lasts at least one frame and starts no earlier than the word before it | word times must be ordered and of positive length ([`crate::validate_words`]); the reference's may not be |
//! | A word's confidence is the window's mean token probability | the decode keeps no per-token probability |
//! | The step limit leaves the input room in the decoder's 448 positions | the lane's rows hold 448 positions; the reference's loop stops at 448 tokens in all |
//! | No end-of-word model (CIF) | the reference's default without a checkpoint never truncates the last word (`always_fire`) |

use ot_whisper::align::HeadAttention;
use ot_whisper::alignatt::{AlignAttConfig, Decode, FRAMES_PER_SECOND, decide};
use ot_whisper::reference::search::WindowResult as LaneResult;

use super::text::{Prompt, WhisperText};
use crate::error::AsrError;
use crate::options::AlignAttRequest;
use crate::types::{AlignAttOutcome, Segment, Task, Word};
use crate::whisper::{WordSpacing, join_pauses, split_to_word_tokens};

/// The decoder's positions (`n_text_ctx`).
const MAX_TEXT: usize = 448;

/// The input may fill the decoder's positions but for this many (`max_text_len - 20`).
const ROOM: usize = 20;

/// Samples per encoder frame.
const SAMPLES_PER_FRAME: usize = 320;

/// What a job decoded under AlignAtt carries to its result.
#[derive(Debug, Clone)]
pub(crate) struct AlignAttJob {
    /// The request.
    pub request: AlignAttRequest,
    /// The context the decode was conditioned on, after the retired text was added and trimmed.
    pub context: String,
}

/// The decoder input of `request` in `language`, and the context it holds.
///
/// # Errors
///
/// [`AsrError::Unsupported`] for an unknown language, [`AsrError::Backend`] when the tokenizer
/// fails.
pub(super) fn prompt(
    text: &WhisperText,
    language: &str,
    task: Task,
    request: &AlignAttRequest,
) -> Result<(Prompt, String), AsrError> {
    let start_sequence = text.start_sequence(language, task)?;
    let t = text.manifest().tokens;
    let mut context = request.context.clone();
    if !request.retire.is_empty() {
        context.push_str(&text.decode(&request.retire)?);
    }
    let fixed = start_sequence.len() + 1 + request.forced.len();
    let context = trim_context(text, language, context, fixed)?;
    let mut tokens = Vec::new();
    if !context.is_empty() {
        tokens.push(t.sot_prev);
        tokens.extend(text.encode(&context)?);
    }
    tokens.extend(&start_sequence);
    tokens.push(t.no_timestamps);
    tokens.extend(&request.forced);
    Ok((
        Prompt {
            tokens,
            start_sequence,
        },
        context,
    ))
}

/// `trim_context`: whole words leave the start of `context` while it holds more than
/// [`MAX_TEXT`] tokens or the input (`fixed` tokens besides it) more than `MAX_TEXT - ROOM`. The
/// counts are the reference's: lowered by each dropped word's tokens, not re-measured.
fn trim_context(
    text: &WhisperText,
    language: &str,
    mut context: String,
    fixed: usize,
) -> Result<String, AsrError> {
    let eot = text.manifest().tokens.eot;
    let mut c = text.encode(&context)?.len();
    let mut l = fixed + c;
    while c > MAX_TEXT || l > MAX_TEXT - ROOM {
        let ids = text.encode(&context)?;
        let (words, groups) =
            split_to_word_tokens(&ids, eot, language, text.spacing(), |t| text.decode(t))?;
        let Some(first) = groups.first() else {
            break;
        };
        let dropped = first.len();
        context = words[1..].concat();
        c = c.saturating_sub(dropped);
        l = l.saturating_sub(dropped);
        if dropped == 0 {
            break;
        }
    }
    Ok(context)
}

/// The new-token budget that keeps `prompt_len + step limit` inside the lane's positions: the
/// batch default (224) for a short input, what is left of 448 for a long one.
pub(super) fn max_new_tokens(prompt_len: usize) -> Option<u32> {
    (prompt_len > MAX_TEXT / 2)
        .then(|| u32::try_from(MAX_TEXT.saturating_sub(prompt_len + 1)).unwrap_or(0))
}

/// A decoded update: what it held, as the result needs it.
pub(super) struct Update<'a> {
    /// The job's AlignAtt part.
    pub job: &'a AlignAttJob,
    /// The decoder input.
    pub prompt: &'a [u32],
    /// The language decoded in.
    pub language: &'a str,
    /// The window's samples.
    pub samples: usize,
}

/// The words the policy keeps of `decoded` and what the next update needs.
///
/// # Errors
///
/// [`AsrError::Backend`] for a decode without a hypothesis, a capture that does not fit it, or a
/// tokenizer failure.
pub(super) fn result(
    text: &WhisperText,
    update: &Update<'_>,
    decoded: &LaneResult,
    capture: &HeadAttention,
) -> Result<(Vec<Segment>, AlignAttOutcome), AsrError> {
    let best = decoded
        .hypotheses
        .first()
        .ok_or_else(|| AsrError::Backend("the update has no hypothesis".into()))?;
    let request = &update.job.request;
    let eot = text.manifest().tokens.eot;
    let content = (update.samples / SAMPLES_PER_FRAME).min(capture.frames);
    let cfg = AlignAttConfig {
        frame_threshold: request.frame_threshold,
        ..AlignAttConfig::default()
    };
    let decision = decide(
        &Decode {
            capture,
            prompt: update.prompt,
            generated: &best.tokens,
            content_frames: content,
            is_last: request.is_last,
            last_attend_frame: request.last_attend_frame,
            special_from: eot,
        },
        &cfg,
    )
    .map_err(|e| AsrError::Backend(format!("alignatt: {e}")))?;
    let kept = &best.tokens[..decision.keep];
    #[expect(
        clippy::cast_precision_loss,
        reason = "token counts are far below 2^23"
    )]
    let avg_logprob = best.score / (best.tokens.len().max(1) as f32);
    let confidence = avg_logprob.exp().clamp(0.0, 1.0);
    let words = timed_words(text, update.language, kept, &decision.frames, confidence)?;
    let segments = match (words.first(), words.last()) {
        (Some(first), Some(last)) => vec![Segment {
            text: words.iter().map(|w| w.text.as_str()).collect(),
            start_s: first.start_s,
            end_s: last.end_s,
            avg_logprob: Some(avg_logprob),
            no_speech_prob: Some(decoded.no_speech_prob),
            words,
        }],
        _ => Vec::new(),
    };
    Ok((
        segments,
        AlignAttOutcome {
            tokens: kept.to_vec(),
            last_attend_frame: decision.last_attend_frame,
            context: update.job.context.clone(),
        },
    ))
}

/// `tokens` as words, timed by the attended frame of each token's step (`frames[i]` for
/// `tokens[i]`).
fn timed_words(
    text: &WhisperText,
    language: &str,
    tokens: &[u32],
    frames: &[u32],
    probability: f32,
) -> Result<Vec<Word>, AsrError> {
    let eot = text.manifest().tokens.eot;
    let (words, groups) =
        split_to_word_tokens(tokens, eot, language, text.spacing(), |t| text.decode(t))?;
    let frame_s = 1.0 / f64::from(FRAMES_PER_SECOND);
    let mut out: Vec<Word> = Vec::with_capacity(words.len());
    let mut at = 0;
    for (word, group) in words.into_iter().zip(groups) {
        let first = frames.get(at).copied().unwrap_or(0);
        at += group.len();
        let last = frames.get(at.saturating_sub(1)).copied().unwrap_or(first);
        let floor = out.last().map_or(0.0, |w| w.start_s);
        let start_s = (f64::from(first) * frame_s).max(floor);
        let end_s = (f64::from(last) * frame_s).max(start_s + frame_s);
        out.push(Word {
            text: word,
            start_s,
            end_s,
            probability,
        });
    }
    Ok(match text.spacing() {
        WordSpacing::Separate => join_pauses(out, |w| &mut w.text),
        WordSpacing::Attached => out,
    })
}
