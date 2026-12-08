//! A live session's diarization ticks reach the voiceprint matcher: the session forwards each
//! centroid tick its diarizer publishes, and a known voice comes back as a suggestion, which is
//! never applied (`suggestion_only` is the default display).

use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::parts::{
    CentroidFeed, DiarSession, DiarSessionCfg, LiveDiarizer, LiveParts, SpeakerCentroid,
};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::voiceprint::VoiceprintMatcher;
use ot_engine_live::voiceprint::store::IndexStore;
use ot_engine_live::voiceprint::sync::IndexSync;
use serde_json::Value;
use tokio_tungstenite::tungstenite::Message;

use crate::common::{claims, serve, settings};
use crate::voiceprint_common::{FakeControl, rows, unit, uuid};
use crate::ws::{audio, started};

/// A diarizer that hears profile 2's voice as speaker 1 on every tick (one tick per frame).
struct OneVoice;

struct OneVoiceSession(CentroidFeed);

impl LiveDiarizer for OneVoice {
    fn open(&self, cfg: &DiarSessionCfg) -> Box<dyn DiarSession> {
        Box::new(OneVoiceSession(cfg.centroids.clone()))
    }
}

impl DiarSession for OneVoiceSession {
    fn on_audio(&mut self, _ring: &PcmRing, now: SessionTime) {
        // A running sum, not a unit vector: the matcher normalises it.
        let sum = unit(102).iter().map(|x| x * 11.0).collect();
        self.0.publish(
            now,
            vec![SpeakerCentroid {
                speaker: 1,
                sum,
                evidence_s: 5.0,
            }],
        );
    }
    fn on_stop(&mut self) {}
}

pub(crate) fn matcher(owner: &str) -> Arc<VoiceprintMatcher> {
    let metrics = Arc::new(EngineMetrics::default());
    let vp = crate::voiceprint_common::settings();
    let store = IndexStore::new(vp.store, Arc::clone(&metrics));
    let control = Arc::new(FakeControl::new(&format!("{owner}:-"), rows(6)));
    let sync = IndexSync::new(store, control as _, vp, Arc::clone(&metrics));
    Arc::new(VoiceprintMatcher::new(sync, metrics, tokio::runtime::Handle::current()).unwrap())
}

#[tokio::test]
async fn a_diarization_tick_reaches_the_matcher_and_comes_back_as_a_suggestion_only() {
    let mut c = claims();
    c.vp = true;
    let parts = LiveParts {
        diar: Some(Arc::new(OneVoice)),
        ident: Some(matcher(&c.fk) as _),
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &c).await;
    let mut seen: Vec<Value> = Vec::new();
    let mut suggestion = None;
    for frame in 0..100_u64 {
        ws.send(audio(frame * 320, 640)).await.unwrap();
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
    let suggestion = suggestion.unwrap_or_else(|| panic!("no suggestion; saw {seen:?}"));
    assert_eq!(suggestion["speaker"], 1);
    assert_eq!(suggestion["profile_uuid"], uuid(2).to_string());
    assert!(
        seen.iter().all(|v| v["type"] != "speaker_identity"),
        "nothing is shown as an identity under suggestion_only: {seen:?}"
    );
}

/// A diarizer that records the pins its session is told about.
struct PinLog(Arc<std::sync::Mutex<Vec<(u32, bool)>>>);

struct PinLogSession(Arc<std::sync::Mutex<Vec<(u32, bool)>>>);

impl LiveDiarizer for PinLog {
    fn open(&self, _cfg: &DiarSessionCfg) -> Box<dyn DiarSession> {
        Box::new(PinLogSession(Arc::clone(&self.0)))
    }
}

impl DiarSession for PinLogSession {
    fn on_audio(&mut self, _ring: &PcmRing, _now: SessionTime) {}
    fn on_pin(&mut self, speaker: u32, pinned: bool) {
        self.0.lock().unwrap().push((speaker, pinned));
    }
    fn on_stop(&mut self) {}
}

#[tokio::test]
async fn a_pin_reaches_the_diarizer_so_consolidation_leaves_that_speaker_alone() {
    let log = Arc::new(std::sync::Mutex::new(Vec::new()));
    let parts = LiveParts {
        diar: Some(Arc::new(PinLog(Arc::clone(&log)))),
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    let pin = format!(
        r#"{{"type":"pin","speaker":2,"profile_uuid":"{}"}}"#,
        uuid(2)
    );
    ws.send(Message::text(pin)).await.unwrap();
    ws.send(Message::text(
        r#"{"type":"pin","speaker":2,"profile_uuid":null}"#,
    ))
    .await
    .unwrap();
    for _ in 0..50 {
        if log.lock().unwrap().len() == 2 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert_eq!(*log.lock().unwrap(), vec![(2, true), (2, false)]);
}
