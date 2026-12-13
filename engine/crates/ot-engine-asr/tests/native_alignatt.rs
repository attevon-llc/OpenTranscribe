//! Live AlignAtt updates on the native backend, end to end on the CPU: the synthetic Whisper of
//! O-synth-T on the FP32 host reference lane, over real audio
//! (`backend/tests/fixtures/media/sample_short.wav`). The synthetic model's words are not
//! language; what is checked is the path:
//!
//! - an update comes back with the policy's outcome, and its words are the kept tokens' words,
//!   ordered, inside the audio;
//! - the utterance's last update keeps at least what an earlier one would of the same audio (the
//!   last update's threshold is the smaller and it never rewinds);
//! - the retired tokens' text joins the context the next update gets;
//! - a beam search or several windows are refused before anything is queued.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::testing::{FakePcm, job_ctx};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_asr::{
    AlignAttRequest, AsrBackend, AsrError, AsrOptions, PcmSource, Submission, WindowResult,
    WindowSpec, window_channel,
};
use tokio_util::sync::CancellationToken;

#[expect(dead_code, reason = "helpers of the other native tests")]
mod native_support;

use native_support::{Res, audio, batcher, descriptor, model};

fn backend(dir: &Path) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 2,
            width: 2,
            steps_per_check: 8,
            decode_capture: true,
        },
        batcher: batcher(16),
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    Ok(NativeWhisper::start(
        descriptor()?,
        &config,
        Arc::new(|_| {}),
    )?)
}

fn options(request: AlignAttRequest) -> AsrOptions {
    AsrOptions {
        language: Some("en".into()),
        beam: 1,
        alignatt: Some(request),
        ..AsrOptions::default()
    }
}

fn first(is_last: bool) -> AlignAttRequest {
    AlignAttRequest {
        last_attend_frame: -200,
        is_last,
        frame_threshold: 25,
        ..AlignAttRequest::default()
    }
}

/// One update over `span` of `pcm`.
fn update(
    whisper: &NativeWhisper,
    pcm: &FakePcm,
    span: std::ops::Range<u64>,
    request: AlignAttRequest,
) -> Res<WindowResult> {
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (sink, mut stream) = window_channel(1);
    let windows = vec![WindowSpec {
        index: 0,
        spans: vec![span],
    }];
    whisper.submit(
        &ctx,
        PcmSource::Host(pcm),
        &options(request),
        Submission { windows, sink },
    )?;
    let outcome = stream.blocking_recv().ok_or("no answer")?;
    Ok(outcome?)
}

/// The first speech chunk, at least 3 s long.
fn speech(chunks: &[std::ops::Range<u64>]) -> Res<std::ops::Range<u64>> {
    let c = chunks.first().ok_or("no speech")?;
    Ok(c.start..c.end.max(c.start + 48_000))
}

#[test]
fn an_update_returns_the_words_of_the_tokens_the_policy_kept() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let span = speech(&chunks)?;
    let seconds = (span.end - span.start) as f64 / 16_000.0;
    let got = update(&whisper, &pcm, span, first(true))?;
    let outcome = got.alignatt.as_ref().ok_or("no AlignAtt outcome")?;
    assert!(outcome.context.is_empty());
    assert!(outcome.last_attend_frame >= -200);
    assert!(
        !outcome.tokens.is_empty(),
        "the last update keeps something"
    );
    let words: Vec<&str> = got
        .segments
        .as_slice()
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| w.text.as_str())
        .collect();
    assert_eq!(words.concat(), whisper.text().decode(&outcome.tokens)?);
    let mut previous = 0.0;
    for w in got.segments.as_slice().iter().flat_map(|s| &s.words) {
        assert!(w.start_s >= previous && w.end_s > w.start_s, "{w:?}");
        assert!(w.end_s <= seconds + 0.5, "{w:?} past {seconds} s");
        previous = w.start_s;
    }
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn the_last_update_keeps_at_least_what_an_earlier_one_keeps() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let span = speech(&chunks)?;
    let partial = update(&whisper, &pcm, span.clone(), first(false))?;
    let last = update(&whisper, &pcm, span, first(true))?;
    let (p, l) = (
        partial.alignatt.ok_or("no outcome")?,
        last.alignatt.ok_or("no outcome")?,
    );
    assert!(
        l.tokens.starts_with(&p.tokens),
        "{:?} then {:?}",
        p.tokens,
        l.tokens
    );
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn retired_tokens_join_the_context_of_the_next_update() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let retire = whisper.text().encode(" hello there")?;
    let request = AlignAttRequest {
        context: " so".into(),
        retire,
        ..first(false)
    };
    let got = update(&whisper, &pcm, speech(&chunks)?, request)?;
    assert_eq!(got.alignatt.ok_or("no outcome")?.context, " so hello there");
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn a_context_too_long_for_the_decoder_loses_words_from_its_start() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let long: String = (0..400).map(|i| format!(" word{i}")).collect();
    let request = AlignAttRequest {
        context: long.clone(),
        ..first(false)
    };
    let got = update(&whisper, &pcm, speech(&chunks)?, request)?;
    let context = got.alignatt.ok_or("no outcome")?.context;
    assert!(long.ends_with(&context) && context.len() < long.len());
    assert!(
        context.starts_with(" word"),
        "cut between words: {context:?}"
    );
    // The context, the start sequence and `<|notimestamps|>` within 428 (the reference does
    // not count `<|startofprev|>`), and the word before the cut would not have fitted.
    let held = whisper.text().encode(&context)?.len();
    assert!(held + 4 <= 428, "{held} tokens of context");
    let cut = long.len() - context.len();
    let one_more = &long[long[..cut].rfind(' ').ok_or("no word before")?..];
    assert!(whisper.text().encode(one_more)?.len() + 4 > 428);
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn a_beam_or_several_windows_are_refused() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let span = speech(&chunks)?;
    let window = |index| WindowSpec {
        index,
        spans: vec![span.clone()],
    };
    let beam = AsrOptions {
        beam: 2,
        ..options(first(false))
    };
    for (opts, windows) in [
        (beam, vec![window(0)]),
        (options(first(false)), vec![window(0), window(1)]),
    ] {
        let (sink, _stream) = window_channel(2);
        let refused = whisper.submit(
            &ctx,
            PcmSource::Host(&*pcm),
            &opts,
            Submission { windows, sink },
        );
        assert!(
            matches!(refused, Err(AsrError::Unsupported(_))),
            "{refused:?}"
        );
    }
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn an_update_decodes_after_the_tokens_earlier_updates_emitted() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let span = speech(&chunks)?;
    let half = span.start..span.start + (span.end - span.start) / 2;
    let earlier = update(&whisper, &pcm, half, first(true))?;
    let forced = earlier.alignatt.ok_or("no outcome")?.tokens;
    assert!(!forced.is_empty(), "the first update keeps something");
    let request = AlignAttRequest {
        forced: forced.clone(),
        ..first(true)
    };
    // The forced tokens are decoder input, not output: what comes back follows them.
    let got = update(&whisper, &pcm, span, request)?;
    let outcome = got.alignatt.ok_or("no outcome")?;
    let words: String = got
        .segments
        .as_slice()
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| w.text.as_str())
        .collect();
    assert_eq!(words, whisper.text().decode(&outcome.tokens)?);
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

/// A live utterance as the session drives it: an update per second of audio, each forcing the
/// tokens every earlier update kept. Every update must decode, and the utterance must keep text.
#[test]
fn an_utterance_of_updates_keeps_text_through_its_last_update() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let span = speech(&chunks)?;
    let mut forced: Vec<u32> = Vec::new();
    let mut last_attend_frame = -200;
    let mut end = span.start;
    let mut updates = 0;
    while end < span.end {
        end = (end + 16_000).min(span.end);
        let request = AlignAttRequest {
            forced: forced.clone(),
            last_attend_frame,
            is_last: end == span.end,
            frame_threshold: 25,
            ..AlignAttRequest::default()
        };
        let got = update(&whisper, &pcm, span.start..end, request)?;
        let outcome = got.alignatt.ok_or("no outcome")?;
        forced.extend(&outcome.tokens);
        last_attend_frame = outcome.last_attend_frame;
        updates += 1;
    }
    assert!(updates >= 3, "{updates} updates");
    assert!(!forced.is_empty(), "the utterance kept nothing");
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}
