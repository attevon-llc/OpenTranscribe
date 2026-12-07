//! A live session with the online diarizer, end to end over the socket: the audio carries one
//! voice, the stub models embed it as profile 2's voiceprint, and the session emits `speaker`
//! and `turn` events and then a `speaker_suggestion` for profile 2 from the real matcher. The
//! suggestion is never applied (`suggestion_only`). With an ASR beside it, the words of a
//! `final` carry the speaker whose turn they overlap, and so do the segments the session ends
//! with.

use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::diar::OnlineDiarizer;
use ot_engine_live::error::LiveError;
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::{
    AudioHeader, CommitPolicy, LatencyClass, LiveEngineKind, ServerEvent, Word,
};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::SlotLease;
use serde_json::Value;
use tokio_tungstenite::tungstenite::Message;

use crate::common::{claims, serve, settings};
use crate::diar_online::{VOICE, Voices};
use crate::voiceprint_common::{unit, uuid};
use crate::ws::{close_code, started};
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

/// An ASR that commits two words of the first second and a half once 4 s of audio are in, so
/// the diarizer has settled their time by then.
struct LateFinal;
struct LateFinalSession(EventSink, bool);

impl LiveAsr for LateFinal {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "late-final".into(),
            tick_ms: 40,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::Medium,
        }
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn open(
        &self,
        cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(LateFinalSession(cfg.sink.clone(), false)))
    }
}

impl AsrSession for LateFinalSession {
    fn on_audio(&mut self, _ring: &PcmRing, now: SessionTime) {
        if now.seconds() < 4.0 || std::mem::replace(&mut self.1, true) {
            return;
        }
        let word = |w: &str, start, end| Word {
            w: w.into(),
            start,
            end,
            conf: 0.9,
            speaker: None,
        };
        self.0.emit(
            ServerEvent::Final {
                utt: 0,
                idx: 0,
                words: vec![word("hello", 1.0, 1.4), word("world", 1.4, 1.8)],
                speaker: None,
                eou: true,
            },
            now,
        );
    }
    fn on_stop(&mut self) {}
}

#[tokio::test]
async fn the_words_of_a_final_carry_the_speaker_of_their_turn() {
    let models = Arc::new(Voices::new(vec![unit(7)]));
    let diar = OnlineDiarizer::start(
        models,
        crate::diar_online::settings(Duration::from_millis(20)),
        Arc::new(EngineMetrics::default()),
        &tokio::runtime::Handle::current(),
    )
    .unwrap();
    let parts = LiveParts {
        asr: vec![Arc::new(LateFinal)],
        diar: Some(Arc::new(diar)),
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    let mut seen: Vec<Value> = Vec::new();
    let mut fin = None;
    for frame in 0..200_u64 {
        ws.send(voiced(frame * 640, 640)).await.unwrap();
        while let Ok(Some(Ok(Message::Text(t)))) =
            tokio::time::timeout(Duration::from_millis(40), ws.next()).await
        {
            let v: Value = serde_json::from_str(t.as_str()).unwrap();
            if v["type"] == "final" {
                fin = Some(v.clone());
            }
            seen.push(v);
        }
        if fin.is_some() {
            break;
        }
    }
    let fin = fin.unwrap_or_else(|| panic!("no final; saw {seen:?}"));
    let speakers: Vec<&Value> = fin["words"]
        .as_array()
        .unwrap()
        .iter()
        .map(|w| &w["speaker"])
        .collect();
    assert_eq!(speakers, [1, 1], "{fin}");
    assert_eq!(fin["speaker"], 1, "{fin}");

    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    close_code(&mut ws).await;
    for _ in 0..100 {
        if !h.control.ended.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    let ended = h.control.ended.lock().unwrap();
    let tail = &ended.first().expect("the session ended").1.tail;
    assert_eq!(tail.len(), 1, "{tail:?}");
    assert_eq!(tail[0].text, "hello world");
    assert_eq!(tail[0].speaker, Some(1));
    assert!(
        tail[0].words.iter().all(|w| w.speaker == Some(1)),
        "{tail:?}"
    );
}
