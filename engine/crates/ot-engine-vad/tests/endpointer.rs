//! The `Endpointer` as the engines use it: Silero's iterator and sherpa's rules over a probability
//! stream, with the pre-roll.

use ot_engine_vad::endpoint::{
    EndpointConfig, EndpointError, Endpointer, Rule, VadEvent, VadIterParams,
};

const QUIET: f32 = 0.01;
const LOUD: f32 = 0.9;

fn config(min_silence_ms: u32, rule2_silence_s: f32) -> EndpointConfig {
    EndpointConfig {
        vad: VadIterParams {
            min_silence_ms,
            ..VadIterParams::default()
        },
        rule2_silence_s,
        ..EndpointConfig::default()
    }
}

/// The index of every window on which an endpoint fired, with the rule. As an engine does,
/// `decoded` is cleared once an endpoint has ended the utterance that held the decoded word.
fn endpoints(
    ep: &mut Endpointer,
    probs: impl Iterator<Item = f32>,
    mut decoded: bool,
) -> Vec<(usize, Rule)> {
    let mut fired = Vec::new();
    for (i, p) in probs.enumerate() {
        if let Some(rule) = ep.push(p, decoded).endpoint {
            fired.push((i, rule));
            decoded = false;
        }
    }
    fired
}

#[test]
fn silence_alone_ends_an_utterance_by_rule_one_only() -> Result<(), EndpointError> {
    let mut ep = Endpointer::new(&config(320, 0.32))?;

    let fired = endpoints(&mut ep, std::iter::repeat_n(QUIET, 160), false);

    // 2.4 s is 75 windows: the 75th window (index 74) completes it, and again 75 windows later.
    assert_eq!(
        fired,
        [(74, Rule::SilenceTimeout), (149, Rule::SilenceTimeout)]
    );
    Ok(())
}

#[test]
fn rule_two_ends_an_utterance_only_after_a_decoded_word() -> Result<(), EndpointError> {
    let stream = || std::iter::repeat_n(LOUD, 20).chain(std::iter::repeat_n(QUIET, 40));

    let decoded = endpoints(&mut Endpointer::new(&config(320, 0.32))?, stream(), true);
    let undecoded = endpoints(&mut Endpointer::new(&config(320, 0.32))?, stream(), false);

    // Silence starts at window 20; the iterator's silence runs from the end of that window
    // (sample 21 * 512), so 0.32 s (10 windows) later is window 30.
    assert_eq!(decoded, [(30, Rule::SilenceAfterSpeech)]);
    assert_eq!(
        undecoded,
        [],
        "nothing decoded: neither rule 1 (2.4 s) nor rule 2 fires yet"
    );
    Ok(())
}

#[test]
fn rule_three_ends_a_long_utterance_and_the_next_one_starts_there() -> Result<(), EndpointError> {
    let mut ep = Endpointer::new(&EndpointConfig::default())?;

    let fired = endpoints(&mut ep, std::iter::repeat_n(LOUD, 1300), true);

    // 20 s is 625 windows.
    assert_eq!(
        fired,
        [(624, Rule::MaxUtterance), (1249, Rule::MaxUtterance)]
    );
    Ok(())
}

#[test]
fn speech_events_come_through_with_the_endpoint() -> Result<(), EndpointError> {
    let mut ep = Endpointer::new(&config(320, 0.32))?;
    let mut events = Vec::new();
    for p in std::iter::repeat_n(QUIET, 4)
        .chain(std::iter::repeat_n(LOUD, 10))
        .chain(std::iter::repeat_n(QUIET, 30))
    {
        if let Some(e) = ep.push(p, true).vad {
            events.push(e);
        }
    }
    // Start: window 4 ends at sample 5 * 512; pad 480 and one window back. End: silence began
    // after window 14 (sample 15 * 512); the 320 ms of silence complete on window 24, and the end
    // is that silence start plus the pad, less a window.
    assert_eq!(events, [VadEvent::Start(1568), VadEvent::End(7648)]);
    Ok(())
}

#[test]
fn the_session_keeps_the_preroll_outside_speech_and_the_speech_inside_it()
-> Result<(), EndpointError> {
    let mut ep = Endpointer::new(&config(320, 0.32))?;
    for _ in 0..100 {
        ep.push(QUIET, false);
    }
    // One second of pre-roll, 16000 samples, before sample 100 * 512.
    assert_eq!(ep.keep_from(), 100 * 512 - 16_000);

    for _ in 0..10 {
        ep.push(LOUD, false);
    }
    let speech_start = 100 * 512 + 512 - 480 - 512;
    assert_eq!(ep.keep_from(), speech_start);
    for _ in 0..50 {
        ep.push(LOUD, false);
    }
    assert_eq!(
        ep.keep_from(),
        speech_start,
        "stays at the start while the speech goes on"
    );
    assert_eq!(ep.current_sample(), 160 * 512);
    Ok(())
}

#[test]
fn bad_values_are_refused_by_name() {
    let bad = |edit: fn(&mut EndpointConfig)| {
        let mut c = EndpointConfig::default();
        edit(&mut c);
        Endpointer::new(&c).map(|_| ()).unwrap_err()
    };
    let field = |e: EndpointError| match e {
        EndpointError::Invalid { field, .. } => field,
    };
    assert_eq!(field(bad(|c| c.vad.threshold = 0.0)), "vad.threshold");
    assert_eq!(
        field(bad(|c| c.vad.neg_threshold = Some(0.9))),
        "vad.neg_threshold"
    );
    assert_eq!(
        field(bad(|c| c.rule1_silence_s = f32::NAN)),
        "rule1_silence_s"
    );
    assert_eq!(field(bad(|c| c.rule2_silence_s = -1.0)), "rule2_silence_s");
    assert_eq!(
        field(bad(|c| c.rule3_max_utterance_s = 0.0)),
        "rule3_max_utterance_s"
    );
    assert_eq!(field(bad(|c| c.preroll_s = f32::INFINITY)), "preroll_s");
}
