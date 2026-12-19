//! Reading the events of a `/v1/live` test client.

use std::time::Duration;

use futures_util::StreamExt;
use serde_json::Value;
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

/// The client socket of the live tests.
pub type Ws = WebSocketStream<MaybeTlsStream<TcpStream>>;

/// The next server event, skipping pings; `Err(code)` when the socket closed. Fails the test when
/// no frame arrives within `within`.
///
/// # Errors
/// The close code (`None` for a dropped socket) once the socket closes.
///
/// # Panics
/// When no frame arrives within `within`, or a text frame is not JSON.
pub async fn next_event(ws: &mut Ws, within: Duration) -> Result<Value, Option<u16>> {
    loop {
        let msg = tokio::time::timeout(within, ws.next())
            .await
            .expect("no frame within the time limit");
        match msg {
            Some(Ok(Message::Text(t))) => {
                return Ok(serde_json::from_str(t.as_str()).expect("a server event is JSON"));
            }
            Some(Ok(Message::Close(f))) => return Err(f.map(|f| u16::from(f.code))),
            Some(Ok(_)) => {}
            Some(Err(_)) | None => return Err(None),
        }
    }
}

/// Reads until the close; returns its code and the events seen.
pub async fn until_close(ws: &mut Ws, within: Duration) -> (Option<u16>, Vec<Value>) {
    let mut seen = Vec::new();
    loop {
        match next_event(ws, within).await {
            Ok(v) => seen.push(v),
            Err(code) => return (code, seen),
        }
    }
}
