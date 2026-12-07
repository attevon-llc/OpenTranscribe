//! A live session with the online diarizer, end to end over the socket: the audio carries one
//! voice, the stub models embed it as profile 2's voiceprint, and the session emits `speaker`
//! and `turn` events and then a `speaker_suggestion` for profile 2 from the real matcher. The
//! suggestion is never applied (`suggestion_only`).

use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::diar::OnlineDiarizer;
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::AudioHeader;
use serde_json::Value;
use tokio_tungstenite::tungstenite::Message;

use crate::common::{claims, serve, settings};
use crate::diar_online::{VOICE, Voices};
use crate::voiceprint_common::{unit, uuid};
use crate::ws::started;
use crate::ws_identity::matcher;

/// One audio frame of `n` samples of voice 1, starting at sample `first`.
fn voiced(first: u64, n: usize) -> Message {
    let mut f = AudioHeader {
        first_sample_index: first,
        send_unix_us: 0,
    }
    .encode()
    .to_vec();
    for _ in 0..n {
        f.extend_from_slice(&VOICE.to_le_bytes());
    }
    Message::Binary(f.into())
}

#[tokio::test]
async fn a_voice_gets_a_number_turns_and_a_suggestion_from_the_matcher() {
    let mut c = claims();
    c.vp = true;
    // Voice 1 sounds like profile 2 (the matcher's rows are `unit(100 + n)`).
    let models = Arc::new(Voices::new(vec![unit(102), unit(7)]));
    let diar = OnlineDiarizer::start(
        models,
        crate::diar_online::settings(Duration::from_millis(20)),
        Arc::new(EngineMetrics::default()),
        &tokio::runtime::Handle::current(),
    )
    .unwrap();
    let parts = LiveParts {
        diar: Some(Arc::new(diar)),
        ident: Some(matcher(&c.fk) as _),
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &c).await;
    let mut seen: Vec<Value> = Vec::new();
    let mut suggestion = None;
    for frame in 0..400_u64 {
        ws.send(voiced(frame * 640, 640)).await.unwrap();
        // At least 40 ms of wall time per 40 ms frame: never faster than real time.
        while let Ok(Some(Ok(Message::Text(t)))) =
            tokio::time::timeout(Duration::from_millis(40), ws.next()).await
        {
            let v: Value = serde_json::from_str(t.as_str()).unwrap();
            if v["type"] == "speaker_suggestion" {
                suggestion = Some(v.clone());
            }
            seen.push(v);
        }
        if suggestion.is_some() {
            break;
        }
    }
    let kinds = |t: &str| seen.iter().filter(|v| v["type"] == t).count();
    let suggestion = suggestion.unwrap_or_else(|| panic!("no suggestion; saw {seen:?}"));
    assert_eq!(suggestion["speaker"], 1);
    assert_eq!(suggestion["profile_uuid"], uuid(2).to_string());
    assert_eq!(kinds("speaker"), 1, "one voice, one number: {seen:?}");
    assert!(
        seen.iter()
            .any(|v| v["type"] == "speaker" && v["speaker"] == 1),
        "{seen:?}"
    );
    assert!(kinds("turn") > 0, "turns of speaker 1: {seen:?}");
    assert_eq!(kinds("speaker_identity"), 0, "suggestion only: {seen:?}");
}
