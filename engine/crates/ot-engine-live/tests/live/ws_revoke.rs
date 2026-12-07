//! A revoked session still delivers its 4004 close when the client's audio is in flight.
//!
//! Closing a TCP socket that holds unread data resets the connection (RST), and the peer discards
//! what it had not yet read, the close frame included. RFC 6455 §7.1.1 and tungstenite's
//! `WebSocket::close` docs: after sending Close, keep reading until the peer's Close.

use std::time::Duration;

use futures_util::stream::SplitStream;
use futures_util::{SinkExt, StreamExt};
use ot_engine_live::parts::LiveParts;
use tokio_tungstenite::tungstenite::Message;

use crate::common::{claims, serve, settings};
use crate::ws::{Ws, audio, started};

/// The next frame of the read half; `Err(code)` when the socket closed (`None`: no close frame).
async fn next_frame(rx: &mut SplitStream<Ws>) -> Result<Message, Option<u16>> {
    match tokio::time::timeout(Duration::from_secs(5), rx.next())
        .await
        .expect("no frame within 5 s")
    {
        Some(Ok(Message::Close(f))) => Err(f.map(|f| u16::from(f.code))),
        Some(Ok(m)) => Ok(m),
        Some(Err(_)) | None => Err(None),
    }
}

/// Sessions opened per run: the race window is microseconds wide, so one session proves nothing.
const ROUNDS: u32 = 40;

#[tokio::test]
async fn a_revoked_session_closes_4004_with_audio_in_flight() {
    let h = serve(ROUNDS, LiveParts::default(), settings(), false).await;
    let mut lost = Vec::new();
    for round in 0..ROUNDS {
        let c = claims();
        let ws = started(&h, &c).await;
        let (mut tx, mut rx) = ws.split();
        // The client has not heard of the revocation yet: it keeps sending frames.
        let sender = tokio::spawn(async move {
            for k in 0..40 {
                if tx.send(audio(k * 320, 640)).await.is_err() {
                    break;
                }
                tokio::time::sleep(Duration::from_micros(200)).await;
            }
            tx
        });
        tokio::time::sleep(Duration::from_millis(2)).await;
        let msg = format!(r#"{{"v":1,"sid":"{}"}}"#, c.sid);
        assert_eq!(h.svc.revocations.apply(msg.as_bytes()), 1);
        let code = loop {
            match next_frame(&mut rx).await {
                Ok(_) => {}
                Err(code) => break code,
            }
        };
        if code != Some(4004) {
            lost.push((round, code));
        }
        drop(sender.await);
    }
    assert!(lost.is_empty(), "no 4004 close frame in rounds {lost:?}");
}

#[tokio::test]
async fn the_wait_for_the_clients_close_is_bounded() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let c = claims();
    // A client that never reads, so it never answers the Close.
    let _ws = started(&h, &c).await;
    let msg = format!(r#"{{"v":1,"sid":"{}"}}"#, c.sid);
    assert_eq!(h.svc.revocations.apply(msg.as_bytes()), 1);
    // The session stays registered while it waits for the client's Close.
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert_eq!(h.svc.revocations.apply(msg.as_bytes()), 1, "left too early");
    // `settings()` gives the client 500 ms.
    tokio::time::sleep(Duration::from_millis(800)).await;
    assert_eq!(
        h.svc.revocations.apply(msg.as_bytes()),
        0,
        "waited past the grace"
    );
}
