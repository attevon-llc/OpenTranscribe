//! A refused token's 4003 close follows the closing handshake: after sending Close the engine
//! waits for the client's Close (bounded by `close_grace`) before it closes the connection.
//!
//! Closing a TCP socket that holds unread data resets the connection, and the peer discards the
//! close frame it had not yet read, which is how audio sent right after the upgrade used to eat
//! the 4003. The client here is raw TCP so it can withhold its Close and show whether the engine
//! waits for it. RFC 6455 §7.1.1; tungstenite's `WebSocket::close` docs: after sending Close,
//! keep reading until the peer's Close.

use std::time::{Duration, Instant};

use ot_engine_live::parts::LiveParts;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

use crate::common::{ORIGIN, serve, settings};

/// A masked Close frame with status 1000 (the mask is all zero, which RFC 6455 permits).
const CLIENT_CLOSE: [u8; 8] = [0x88, 0x82, 0, 0, 0, 0, 0x03, 0xe8];
/// The server's Close frame: opcode, length, status 4003 (0x0fa3), then the reason.
const CLOSE_4003: [u8; 4] = [0x88, 0x0f, 0x0f, 0xa3];

async fn upgraded(addr: std::net::SocketAddr) -> (TcpStream, Vec<u8>) {
    let mut s = TcpStream::connect(addr).await.unwrap();
    let req = format!(
        "GET /v1/live HTTP/1.1\r\nHost: {addr}\r\nOrigin: {ORIGIN}\r\nUpgrade: websocket\r\n\
         Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n\
         Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\
         Sec-WebSocket-Protocol: ot-live.v1, ot-live.token.not.a.token\r\n\r\n"
    );
    s.write_all(req.as_bytes()).await.unwrap();
    let mut seen = Vec::new();
    let mut buf = [0_u8; 512];
    while !seen.windows(4).any(|w| w == CLOSE_4003) {
        let n = tokio::time::timeout(Duration::from_secs(5), s.read(&mut buf))
            .await
            .expect("no 4003 within 5 s")
            .expect("read");
        assert!(n > 0, "closed before the 4003 arrived: {seen:?}");
        seen.extend_from_slice(&buf[..n]);
    }
    (s, seen)
}

/// Reads to the end of the stream; how long that took.
async fn until_eof(s: &mut TcpStream) -> Duration {
    let started = Instant::now();
    let mut buf = [0_u8; 512];
    loop {
        match tokio::time::timeout(Duration::from_secs(5), s.read(&mut buf)).await {
            Ok(Ok(0) | Err(_)) => return started.elapsed(),
            Ok(Ok(_)) => {}
            Err(_) => panic!("the engine never closed the connection"),
        }
    }
}

#[tokio::test]
async fn the_engine_waits_for_the_clients_close_after_a_4003() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let grace = h.svc.settings.close_grace;

    // A client that never answers: the connection stays up until the grace period ends.
    let (mut silent, _) = upgraded(h.addr).await;
    let waited = until_eof(&mut silent).await;
    assert!(
        waited >= grace / 2,
        "closed after {waited:?}, grace {grace:?}"
    );

    // A client that answers: the connection closes at once, not at the end of the grace.
    let (mut polite, _) = upgraded(h.addr).await;
    polite.write_all(&CLIENT_CLOSE).await.unwrap();
    let waited = until_eof(&mut polite).await;
    assert!(
        waited < grace / 2,
        "closed after {waited:?}, grace {grace:?}"
    );
}
