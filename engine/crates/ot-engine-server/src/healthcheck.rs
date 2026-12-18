//! `ot-engine healthcheck`: the image's `HEALTHCHECK` (the runtime image has no curl).
//!
//! One HTTP/1.1 GET to the engine's own `/healthz` (or `/readyz`) on loopback, through hyper's
//! documented low-level client (`hyper::client::conn::http1`), under one overall timeout.
//! Exit 0 on a 200, 1 otherwise.
//!
//! Docs: <https://docs.rs/hyper/1.13.0/hyper/client/conn/http1/index.html>,
//! <https://hyper.rs/guides/1/client/basic/>.

use std::net::SocketAddr;
use std::time::Duration;

use http_body_util::Empty;
use hyper::body::Bytes;
use hyper::{Request, StatusCode};
use hyper_util::rt::TokioIo;
use tokio::net::TcpStream;

/// The whole check (connect, request, response) must finish within this.
pub(crate) const TIMEOUT: Duration = Duration::from_secs(3);

/// Why the check failed.
#[derive(Debug, thiserror::Error)]
pub enum CheckError {
    /// No answer within `TIMEOUT`.
    #[error("no answer from {0} within {TIMEOUT:?}")]
    Timeout(SocketAddr),
    /// Could not connect.
    #[error("cannot connect to {addr}: {source}")]
    Connect {
        /// The address.
        addr: SocketAddr,
        /// The I/O error.
        source: std::io::Error,
    },
    /// The HTTP exchange failed.
    #[error("HTTP error: {0}")]
    Http(#[from] hyper::Error),
    /// The request could not be built.
    #[error("bad request: {0}")]
    Request(#[from] hyper::http::Error),
}

/// The address to check: the configured HTTP listener, on loopback when it binds every
/// interface.
#[must_use]
pub fn loopback(bind: SocketAddr) -> SocketAddr {
    let ip = if bind.ip().is_unspecified() {
        if bind.is_ipv4() {
            std::net::IpAddr::V4(std::net::Ipv4Addr::LOCALHOST)
        } else {
            std::net::IpAddr::V6(std::net::Ipv6Addr::LOCALHOST)
        }
    } else {
        bind.ip()
    };
    SocketAddr::new(ip, bind.port())
}

/// GETs `path` from `addr` and returns the status.
///
/// # Errors
///
/// [`CheckError`] on a timeout, a refused connection or an HTTP failure.
pub async fn get_status(addr: SocketAddr, path: &str) -> Result<StatusCode, CheckError> {
    tokio::time::timeout(TIMEOUT, exchange(addr, path))
        .await
        .map_err(|_| CheckError::Timeout(addr))?
}

async fn exchange(addr: SocketAddr, path: &str) -> Result<StatusCode, CheckError> {
    let stream = TcpStream::connect(addr)
        .await
        .map_err(|source| CheckError::Connect { addr, source })?;
    let (mut sender, conn) = hyper::client::conn::http1::handshake(TokioIo::new(stream)).await?;
    // The connection future drives the socket; it ends once the sender is dropped, and the
    // whole check is under one timeout, so this task is bounded.
    let driver = tokio::spawn(conn);
    let request = Request::get(path)
        .header(hyper::header::HOST, addr.to_string())
        .body(Empty::<Bytes>::new())?;
    let status = sender.send_request(request).await?.status();
    drop(sender);
    // A connection error after the response does not change the answer.
    let _ = driver.await;
    Ok(status)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unspecified_binds_are_checked_on_loopback() {
        assert_eq!(
            loopback("0.0.0.0:8710".parse().unwrap()),
            "127.0.0.1:8710".parse().unwrap()
        );
        assert_eq!(
            loopback("10.0.0.5:8710".parse().unwrap()),
            "10.0.0.5:8710".parse().unwrap()
        );
    }
}
