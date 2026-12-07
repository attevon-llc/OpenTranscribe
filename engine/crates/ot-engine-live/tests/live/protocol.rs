//! Wire types: every message round-trips, unknown fields are refused, the schema check bites.

use std::process::Command;

use ot_engine_live::protocol::*;

fn word() -> Word {
    Word {
        w: "hi".into(),
        start: 0.5,
        end: 0.75,
        conf: 0.9,
        speaker: None,
    }
}

fn every_event() -> Vec<ServerEvent> {
    vec![
        ServerEvent::Ready {
            session_uuid: "s".into(),
            engine: Some(LiveEngineKind::Parakeet),
            engine_reason: "auto".into(),
            model: "m".into(),
            tick_ms: 320,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::Medium,
            voiceprints: VoiceprintState::Loading,
            identity_display: IdentityDisplay::NameUnconfirmed,
            captions: Captions::Live,
            limits: Limits {
                max_s: 7200,
                max_frame_ms: 200,
                send_buffer_ms: 2000,
            },
        },
        ServerEvent::Partial {
            utt: 1,
            rev: 2,
            text: "hi".into(),
            words: vec![word()],
        },
        ServerEvent::Final {
            utt: 1,
            idx: 0,
            words: vec![word()],
            speaker: Some(1),
            eou: true,
        },
        ServerEvent::Turn {
            start: 0.0,
            end: 1.0,
            speaker: 1,
            provisional: true,
        },
        ServerEvent::Speaker {
            speaker: 2,
            first_heard: 3.5,
        },
        ServerEvent::SpeakerRelabel {
            from: 2,
            to: 1,
            reason: RelabelReason::Merge,
        },
        ServerEvent::SpeakerIdentity {
            speaker: 1,
            profile_uuid: "p".into(),
            confidence: 0.8,
            unconfirmed: true,
        },
        ServerEvent::SpeakerSuggestion {
            speaker: 1,
            profile_uuid: "p".into(),
            confidence: 0.6,
            band: Band::Medium,
            margin: 0.1,
            evidence_s: 4.0,
        },
        ServerEvent::SpeakerIdentityWithdrawn {
            speaker: 1,
            profile_uuid: "p".into(),
            reason: WithdrawReason::ProfileDeleted,
        },
        ServerEvent::Voiceprints {
            state: VoiceprintState::Paused,
            profiles: 12,
        },
        ServerEvent::Degraded {
            what: DegradedWhat::AsrSkipped,
            from: Some(1.0),
            to: Some(2.0),
        },
        ServerEvent::Clock {
            t0_us: 1,
            t1_us: 2,
            t2_us: 3,
        },
        ServerEvent::Busy {
            retry_after_ms: 5000,
            reason: BusyReason::LiveSlots,
        },
        ServerEvent::Error {
            code: "x".into(),
            message: "y".into(),
            fatal: false,
        },
        ServerEvent::Ended {
            reason: EndReason::ClientStop,
            duration_s: 1.5,
            file_uuid: "f".into(),
            final_words: 3,
        },
    ]
}

#[test]
fn every_server_event_round_trips_with_seq_and_t_beside_its_type() {
    for (seq, event) in every_event().into_iter().enumerate() {
        let frame = ServerFrame {
            seq: seq as u64,
            t: 1.25,
            event,
        };
        let json = serde_json::to_value(&frame).unwrap();
        assert_eq!(json["seq"], seq as u64);
        assert!(json["type"].is_string(), "{json}");
        let back: ServerFrame = serde_json::from_value(json).unwrap();
        assert_eq!(back, frame);
    }
}

#[test]
fn client_messages_round_trip_and_unknown_fields_are_refused() {
    let start = r#"{"type":"start","v":1,"language":"en","engine":"auto","lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40}"#;
    let msgs = [
        start,
        r#"{"type":"clock","t0_us":5}"#,
        r#"{"type":"pin","speaker":2,"profile_uuid":null}"#,
        r#"{"type":"stop"}"#,
    ];
    for m in msgs {
        let parsed: ClientMsg = serde_json::from_str(m).unwrap();
        let again: ClientMsg =
            serde_json::from_str(&serde_json::to_string(&parsed).unwrap()).unwrap();
        assert_eq!(parsed, again);
    }
    assert!(serde_json::from_str::<ClientMsg>(r#"{"type":"stop","extra":1}"#).is_err());
    assert!(
        serde_json::from_str::<ClientMsg>(&start.replace("\"v\":1", "\"v\":1,\"x\":0")).is_err()
    );
}

#[test]
fn the_audio_header_parses_and_bounds_the_payload() {
    let h = AudioHeader {
        first_sample_index: 320,
        send_unix_us: 99,
    };
    let mut frame = h.encode().to_vec();
    frame.extend(vec![0_u8; 640]);
    let (got, payload) = AudioHeader::parse(&frame).unwrap();
    assert_eq!((got, payload.len()), (h, 640));
    let mut big = h.encode().to_vec();
    big.extend(vec![0_u8; 7000]);
    assert_eq!(
        AudioHeader::parse(&big).unwrap_err().close_code(),
        CloseCode::TooLarge
    );
    let mut odd = h.encode().to_vec();
    odd.extend(vec![0_u8; 641]);
    assert_eq!(
        AudioHeader::parse(&odd).unwrap_err().close_code(),
        CloseCode::Protocol
    );
    let mut wrong_kind = frame.clone();
    wrong_kind[0] = 2;
    assert_eq!(AudioHeader::parse(&wrong_kind), Err(FrameError::Malformed));
}

const COMMITTED: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../proto/ot_engine/live/v1/live.schema.json"
);

#[test]
fn the_committed_schema_is_current_and_a_stale_one_fails_the_check() {
    let bin = env!("CARGO_BIN_EXE_live_schema");
    let ok = Command::new(bin)
        .args(["--check", COMMITTED])
        .status()
        .unwrap();
    assert!(
        ok.success(),
        "live.schema.json is stale; regenerate it with live_schema"
    );
    let dir = tempfile::tempdir().unwrap();
    let stale = dir.path().join("live.schema.json");
    let text = std::fs::read_to_string(COMMITTED).unwrap();
    std::fs::write(&stale, text.replace("\"lookahead_ms\"", "\"lookahead\"")).unwrap();
    let st = Command::new(bin)
        .args(["--check", stale.to_str().unwrap()])
        .status()
        .unwrap();
    assert_eq!(st.code(), Some(1));
}
