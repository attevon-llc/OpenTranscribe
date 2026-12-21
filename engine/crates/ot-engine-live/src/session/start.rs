//! The start handshake of a live session: the `start` message read and validated, the engine
//! resolved, and the refusals a session gets before it takes a slot.

use std::time::{Duration, Instant};

use axum::extract::ws::{Message, WebSocket};
use futures_util::StreamExt;
use futures_util::stream::SplitStream;

use super::Ending;
use crate::asr::{self, AsrSession, AsrSessionCfg};
use crate::auth::LiveClaims;
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::protocol::{
    AudioFormat, BusyReason, ClientMsg, CloseCode, EndReason, LiveEngineKind, SAMPLE_RATE,
    STREAMING_LOOKAHEADS, ServerEvent, VERSION,
};
use crate::service::LiveService;
use crate::sink::EventSink;
use crate::slots::SlotLease;
use crate::ws::MAX_FRAME_MS;

/// The validated `start` message.
#[derive(Debug, Clone)]
pub(super) struct Start {
    pub(super) language: String,
    pub(super) engine: Option<LiveEngineKind>,
    pub(super) lookahead_ms: u32,
    pub(super) lookahead: Option<u32>,
}

pub(super) async fn await_start(
    rx: &mut SplitStream<WebSocket>,
    within: Duration,
) -> Result<Start, Ending> {
    let timeout = Ending::new(
        EndReason::ClientLost,
        CloseCode::Timeout,
        "no start in time",
    );
    let protocol = Ending::new(EndReason::ClientLost, CloseCode::Protocol, "start expected");
    let deadline = tokio::time::sleep(within);
    tokio::pin!(deadline);
    loop {
        let msg = tokio::select! {
            () = &mut deadline => return Err(timeout),
            m = rx.next() => m,
        };
        match msg {
            Some(Ok(Message::Text(t))) => return parse_start(t.as_str()).ok_or(protocol),
            Some(Ok(Message::Ping(_) | Message::Pong(_))) => {}
            Some(Ok(_)) => return Err(protocol),
            Some(Err(_)) | None => return Err(Ending::normal(EndReason::ClientLost)),
        }
    }
}

fn parse_start(text: &str) -> Option<Start> {
    let Ok(ClientMsg::Start {
        v,
        language,
        engine,
        lookahead_ms,
        lookahead,
        sample_rate,
        format: AudioFormat::PcmS16le,
        frame_ms,
    }) = serde_json::from_str::<ClientMsg>(text)
    else {
        return None;
    };
    let ok = v == VERSION
        && sample_rate == SAMPLE_RATE
        && (20..=MAX_FRAME_MS).contains(&frame_ms)
        && lookahead.is_none_or(|l| STREAMING_LOOKAHEADS.contains(&l));
    ok.then(|| Start {
        language,
        engine: engine.kind(),
        lookahead_ms,
        lookahead,
    })
}

/// The engine the session runs on: the one asked for, or the `auto` table's pick. A kind has a
/// slot for the session when one is free and its model has room for this session's language,
/// lookahead and chosen offline model ([`asr::LiveAsr::has_room_for`]): the kind's slots are
/// offered when any of its models has room, which need not be this session's.
pub(super) fn resolve_engine(
    svc: &LiveService,
    claims: &LiveClaims,
    start: &Start,
) -> Result<(LiveEngineKind, &'static str), asr::ResolveError> {
    let serves = |k: LiveEngineKind| {
        svc.parts
            .asr
            .iter()
            .any(|a| a.kind() == k && a.serves(&start.language))
    };
    let ask = asr::RoomAsk {
        language: &start.language,
        lookahead: start.lookahead,
        whisper_model: claims.wm.as_deref(),
    };
    let has_slot = |k: LiveEngineKind| {
        svc.slots.free(k) > 0
            && svc
                .parts
                .asr
                .iter()
                .filter(|a| a.kind() == k)
                .all(|a| a.has_room_for(&ask))
    };
    match asr::resolve(
        start.engine,
        &start.language,
        &claims.engs,
        serves,
        has_slot,
    ) {
        // No engine serves the language: the session still runs, diarization only, on a slot
        // of the first engine kind the token allows.
        Err(asr::ResolveError::NoEngine) => claims
            .engs
            .iter()
            .copied()
            .find(|k| has_slot(*k))
            .map(|k| (k, "no_engine_for_language"))
            .ok_or(asr::ResolveError::NoSlot),
        resolved => resolved,
    }
}

/// The session's ASR as it opened: the engine and reason `ready` reports, what it reports of the
/// model, and the slot the session holds.
pub(super) struct OpenedAsr {
    pub(super) asr: Option<Box<dyn AsrSession>>,
    pub(super) kind: LiveEngineKind,
    pub(super) why: &'static str,
    pub(super) info: Option<asr::AsrInfo>,
    pub(super) lease: SlotLease<LiveEngineKind>,
}

/// Opens the session's ASR on `kind` (the slot `lease`) and waits for its model, which `ready`
/// follows. A model that does not load (its room taken since the placement, a failed load) is not
/// waited on further: a streaming session moves to Whisper ([`whisper_fallback`]); any other
/// runs diarization only, as one whose engine failed to open.
///
/// # Errors
///
/// The engine's `busy` reason.
pub(super) async fn open_asr(
    svc: &LiveService,
    claims: &LiveClaims,
    cfg: &AsrSessionCfg,
    (kind, why): (LiveEngineKind, &'static str),
    lease: SlotLease<LiveEngineKind>,
) -> Result<OpenedAsr, BusyReason> {
    let engine = svc.parts.asr.iter().find(|a| a.kind() == kind);
    let info = engine.map(|e| e.session_info(cfg));
    let asr = match engine.map(|e| e.open(cfg, &lease)).transpose() {
        Ok(a) => a,
        Err(LiveError::Busy(r)) => return Err(r),
        Err(LiveError::Failed(m)) => {
            tracing::warn!(error = %m, "live ASR failed to open; diarization only");
            None
        }
    };
    let mut opened = OpenedAsr {
        asr,
        kind,
        why,
        info,
        lease,
    };
    if let Some(a) = opened.asr.as_mut()
        && let Err(e) = a.loaded().await
    {
        tracing::warn!(error = %e, sid = %claims.sid, ?kind, "the live model did not load");
        opened.asr = None;
        if kind == LiveEngineKind::NvidiaStreaming
            && let Some((a, lease, info)) = whisper_fallback(svc, claims, cfg)
        {
            opened = OpenedAsr {
                asr: Some(a),
                kind: LiveEngineKind::Whisper,
                why: "streaming_load_failed",
                info: Some(info),
                lease,
            };
            svc.publish_slots();
        }
    }
    Ok(opened)
}

/// The Whisper engine a streaming session moves to when its model did not load (its room was
/// taken between the placement and the load, or the load failed): the session's audio is
/// re-decoded on the chosen offline model instead of dropped. `None` when the token does not allow
/// Whisper, it does not serve the language, or it has no free slot.
fn whisper_fallback(
    svc: &LiveService,
    claims: &LiveClaims,
    cfg: &AsrSessionCfg,
) -> Option<(Box<dyn AsrSession>, SlotLease<LiveEngineKind>, asr::AsrInfo)> {
    let kind = LiveEngineKind::Whisper;
    if !claims.engs.contains(&kind) {
        return None;
    }
    let engine = svc
        .parts
        .asr
        .iter()
        .find(|a| a.kind() == kind && a.serves(&cfg.language))?;
    let lease = svc.slots.reserve(kind, &claims.sid, Instant::now()).ok()?;
    let info = engine.session_info(cfg);
    match engine.open(cfg, &lease) {
        Ok(asr) => Some((asr, lease, info)),
        Err(e) => {
            tracing::warn!(error = %e, sid = %claims.sid, "the Whisper fallback did not open");
            None
        }
    }
}

/// An engine asked for that cannot serve the language is refused, never swapped for another.
pub(super) fn refuse_engine_language(sink: &EventSink) -> Ending {
    sink.emit(
        ServerEvent::Error {
            code: "engine_language".to_owned(),
            message: "the engine asked for cannot serve the session language".to_owned(),
            fatal: true,
        },
        SessionTime::default(),
    );
    Ending::new(
        EndReason::ClientLost,
        CloseCode::Protocol,
        "engine cannot serve the language",
    )
}

/// Refuses a `start.lookahead` the resolved engine's model does not run at, before a slot is
/// taken.
pub(super) fn check_lookahead(
    svc: &LiveService,
    kind: LiveEngineKind,
    start: &Start,
    sink: &EventSink,
) -> Result<(), Ending> {
    let engine = svc.parts.asr.iter().find(|a| a.kind() == kind);
    match (engine, start.lookahead) {
        (Some(e), Some(lookahead)) if !e.offers_lookahead(lookahead) => Err(refuse_lookahead(sink)),
        _ => Ok(()),
    }
}

fn refuse_lookahead(sink: &EventSink) -> Ending {
    sink.emit(
        ServerEvent::Error {
            code: "lookahead".to_owned(),
            message: "the engine's model does not run at the lookahead asked for".to_owned(),
            fatal: true,
        },
        SessionTime::default(),
    );
    Ending::new(
        EndReason::ClientLost,
        CloseCode::Protocol,
        "lookahead not offered",
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn start(extra: &str) -> String {
        format!(
            r#"{{"type":"start","v":1,"language":"en","engine":"nvidia_streaming","lookahead_ms":560,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40{extra}}}"#
        )
    }

    #[test]
    fn a_start_may_ask_for_a_lookahead_the_streaming_model_was_trained_with() {
        assert_eq!(parse_start(&start("")).unwrap().lookahead, None);
        for l in STREAMING_LOOKAHEADS {
            let asked = parse_start(&start(&format!(r#","lookahead":{l}"#))).unwrap();
            assert_eq!(asked.lookahead, Some(l));
        }
        assert_eq!(
            STREAMING_LOOKAHEADS,
            [0, 1, 3, 6, 13],
            "every set's, together"
        );
        for l in [2, 4, 7, 14] {
            assert!(
                parse_start(&start(&format!(r#","lookahead":{l}"#))).is_none(),
                "{l} is refused"
            );
        }
    }
}
