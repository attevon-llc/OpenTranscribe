//! A presigned URL, read with ranged GETs.
//!
//! The client is built to be hard to aim: redirects are refused, there is no proxy, the resolver
//! applies the SSRF policy to every address it returns, and every call has a connect, a read and
//! a total timeout. Size comes from `Range: bytes=0-0` (a presigned URL signs one method, so a
//! `HEAD` would fail its signature) and the `Content-Range` total.

use std::sync::Arc;
use std::time::Duration;

use bytes::Bytes;
use reqwest::header::{CONTENT_RANGE, RANGE};
use reqwest::{Client, StatusCode, redirect, retry};
use url::Url;

use super::{ByteCounter, FetchError, MediaSource, clamp_range};
use crate::ssrf::{PolicyResolver, SsrfPolicy};

/// The three timeouts every network call carries, plus the retry bound.
#[derive(Debug, Clone, Copy)]
pub struct HttpTimeouts {
    /// Time to establish a connection.
    pub connect: Duration,
    /// Time between two chunks of a response body.
    pub read: Duration,
    /// Time for one whole request.
    pub total: Duration,
    /// Extra attempts after a connection error or a 5xx answer.
    pub max_retries: u32,
}

/// Ranged reads of one object behind a presigned URL.
pub struct PresignedUrlSource {
    client: Client,
    url: Url,
    size: u64,
    read: Arc<ByteCounter>,
}

impl std::fmt::Debug for PresignedUrlSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PresignedUrlSource")
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

impl PresignedUrlSource {
    /// Checks the URL against `policy`, then learns the object size with a one-byte range read.
    ///
    /// # Errors
    /// [`FetchError::Ssrf`] when the policy refuses the URL, [`FetchError::Redirect`] on a 3xx,
    /// [`FetchError::RangeNotHonoured`] when the server ignores ranges, otherwise the transport
    /// or status error.
    pub async fn open(
        url: &str,
        policy: Arc<SsrfPolicy>,
        timeouts: HttpTimeouts,
        read: Arc<ByteCounter>,
    ) -> Result<Self, FetchError> {
        let url = Url::parse(url).map_err(|e| FetchError::Transport(format!("url: {e}")))?;
        policy.check_url(&url)?;
        let host = url.host_str().unwrap_or_default().to_owned();
        let client = Client::builder()
            .redirect(redirect::Policy::none())
            .no_proxy()
            .dns_resolver(Arc::new(PolicyResolver::new(policy)))
            .connect_timeout(timeouts.connect)
            .read_timeout(timeouts.read)
            .timeout(timeouts.total)
            .retry(
                retry::for_host(host)
                    .max_retries_per_request(timeouts.max_retries)
                    .classify_fn(|r| match r.status() {
                        Some(status) if status.is_server_error() => r.retryable(),
                        Some(_) => r.success(),
                        None => r.retryable(),
                    }),
            )
            .build()
            .map_err(|e| FetchError::Transport(e.to_string()))?;
        let mut source = Self {
            client,
            url,
            size: 0,
            read,
        };
        let (_, total) = source.get_range(0, 1).await?;
        source.size = total;
        Ok(source)
    }

    async fn get_range(&self, offset: u64, len: u64) -> Result<(Bytes, u64), FetchError> {
        let last = offset + len - 1;
        let response = self
            .client
            .get(self.url.clone())
            .header(RANGE, format!("bytes={offset}-{last}"))
            .send()
            .await
            .map_err(map_error)?;
        let status = response.status();
        if status.is_redirection() {
            return Err(FetchError::Redirect);
        }
        if status == StatusCode::NOT_FOUND {
            return Err(FetchError::NotFound);
        }
        if status != StatusCode::PARTIAL_CONTENT {
            return Err(if status.is_success() {
                FetchError::RangeNotHonoured
            } else {
                FetchError::Status(status.as_u16())
            });
        }
        let (start, total) = response
            .headers()
            .get(CONTENT_RANGE)
            .and_then(|v| v.to_str().ok())
            .and_then(parse_content_range)
            .ok_or(FetchError::RangeNotHonoured)?;
        if start != offset {
            return Err(FetchError::RangeNotHonoured);
        }
        let body = response.bytes().await.map_err(map_error)?;
        if body.len() as u64 > len {
            return Err(FetchError::RangeNotHonoured);
        }
        self.read.add(body.len());
        Ok((body, total))
    }
}

/// `bytes 10-19/1000` -> `(10, 1000)`.
fn parse_content_range(value: &str) -> Option<(u64, u64)> {
    let rest = value.strip_prefix("bytes ")?;
    let (span, total) = rest.split_once('/')?;
    let (start, _end) = span.split_once('-')?;
    Some((start.parse().ok()?, total.parse().ok()?))
}

fn map_error(error: reqwest::Error) -> FetchError {
    if error.is_timeout() {
        FetchError::Timeout
    } else if error.is_redirect() {
        FetchError::Redirect
    } else {
        FetchError::Transport(error.without_url().to_string())
    }
}

#[async_trait::async_trait]
impl MediaSource for PresignedUrlSource {
    fn len(&self) -> Option<u64> {
        Some(self.size)
    }

    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        let Some(range) = clamp_range(offset, len, self.size) else {
            return Ok(Bytes::new());
        };
        let want = range.end - range.start;
        let (body, _) = self.get_range(range.start, want).await?;
        Ok(body)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering};

    use tokio::io::{AsyncReadExt as _, AsyncWriteExt as _};
    use tokio::net::TcpListener;

    use super::*;

    const TIMEOUTS: HttpTimeouts = HttpTimeouts {
        connect: Duration::from_secs(2),
        read: Duration::from_secs(2),
        total: Duration::from_secs(5),
        max_retries: 1,
    };

    /// A one-object HTTP server on loopback: honours `Range`, or redirects, or ignores ranges.
    #[derive(Clone, Copy)]
    enum Mode {
        Ranges,
        Redirect,
        IgnoreRange,
        Flaky,
    }

    async fn serve(data: Vec<u8>, mode: Mode) -> (String, Arc<AtomicUsize>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let hits = Arc::new(AtomicUsize::new(0));
        let seen = Arc::clone(&hits);
        tokio::spawn(async move {
            loop {
                let Ok((mut stream, _)) = listener.accept().await else {
                    return;
                };
                let data = data.clone();
                let hits = Arc::clone(&seen);
                tokio::spawn(async move {
                    let mut buf = vec![0u8; 4096];
                    let n = stream.read(&mut buf).await.unwrap_or(0);
                    let request = String::from_utf8_lossy(&buf[..n]).to_string();
                    let attempt = hits.fetch_add(1, Ordering::SeqCst);
                    let range = request
                        .lines()
                        .find_map(|l| {
                            l.to_ascii_lowercase()
                                .strip_prefix("range: bytes=")
                                .map(str::to_owned)
                        })
                        .and_then(|r| {
                            let (a, b) = r.split_once('-')?;
                            Some((a.parse::<usize>().ok()?, b.trim().parse::<usize>().ok()?))
                        });
                    let reply: Vec<u8> = match (mode, range) {
                        (Mode::Redirect, _) => b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".to_vec(),
                        (Mode::Flaky, _) if attempt == 0 => b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".to_vec(),
                        (Mode::IgnoreRange, _) | (_, None) => {
                            let mut r = format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", data.len()).into_bytes();
                            r.extend_from_slice(&data);
                            r
                        }
                        (_, Some((a, b))) => {
                            let end = b.min(data.len() - 1);
                            let mut r = format!(
                                "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {a}-{end}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                data.len(),
                                end + 1 - a
                            )
                            .into_bytes();
                            r.extend_from_slice(&data[a..=end]);
                            r
                        }
                    };
                    let _ = stream.write_all(&reply).await;
                });
            }
        });
        (
            format!("http://localhost:{port}/obj?X-Amz-Signature=abc"),
            hits,
        )
    }

    fn policy() -> Arc<SsrfPolicy> {
        // the test server is on loopback, which is a private network
        Arc::new(SsrfPolicy::new(["localhost".to_owned()], true))
    }

    #[tokio::test]
    async fn reads_ranges_and_learns_the_size_from_content_range() {
        let data: Vec<u8> = (0..200u8).collect();
        let (url, _) = serve(data.clone(), Mode::Ranges).await;
        let counter = Arc::new(ByteCounter::default());
        let src = PresignedUrlSource::open(&url, policy(), TIMEOUTS, counter.clone())
            .await
            .unwrap();
        assert_eq!(src.len(), Some(200));
        assert_eq!(&src.read_at(10, 20).await.unwrap()[..], &data[10..30]);
        assert_eq!(&src.read_at(190, 100).await.unwrap()[..], &data[190..]);
        assert!(src.read_at(200, 5).await.unwrap().is_empty());
        assert_eq!(counter.total(), 1 + 20 + 10);
    }

    #[tokio::test]
    async fn debug_output_never_shows_the_signed_url() {
        let (url, _) = serve(vec![0; 10], Mode::Ranges).await;
        let signed = format!("{url}?X-Amz-Signature=sekret");
        let src = PresignedUrlSource::open(&signed, policy(), TIMEOUTS, Arc::default())
            .await
            .unwrap();
        let shown = format!("{src:?}");
        assert!(!shown.contains("sekret"), "{shown}");
        assert!(shown.contains("size: 10"), "{shown}");
    }

    #[tokio::test]
    async fn ssrf_refuses_redirect() {
        let (url, _) = serve(vec![0; 10], Mode::Redirect).await;
        let err = PresignedUrlSource::open(&url, policy(), TIMEOUTS, Arc::default())
            .await
            .err();
        assert!(matches!(err, Some(FetchError::Redirect)), "{err:?}");
    }

    #[tokio::test]
    async fn a_server_that_ignores_ranges_is_refused_not_downloaded() {
        let (url, _) = serve(vec![0; 10], Mode::IgnoreRange).await;
        let err = PresignedUrlSource::open(&url, policy(), TIMEOUTS, Arc::default())
            .await
            .err();
        assert!(matches!(err, Some(FetchError::RangeNotHonoured)), "{err:?}");
    }

    #[tokio::test]
    async fn an_unlisted_host_or_a_private_resolution_never_connects() {
        let (url, hits) = serve(vec![0; 10], Mode::Ranges).await;
        let unlisted = Arc::new(SsrfPolicy::new(["other".to_owned()], true));
        let err = PresignedUrlSource::open(&url, unlisted, TIMEOUTS, Arc::default())
            .await
            .err();
        assert!(matches!(err, Some(FetchError::Ssrf(_))), "{err:?}");
        let strict = Arc::new(SsrfPolicy::new(["localhost".to_owned()], false));
        let err = PresignedUrlSource::open(&url, strict, TIMEOUTS, Arc::default())
            .await
            .err();
        assert!(err.is_some());
        assert_eq!(
            hits.load(Ordering::SeqCst),
            0,
            "no request reached the server"
        );
    }

    #[tokio::test]
    async fn a_5xx_is_retried_within_the_bound() {
        let (url, hits) = serve((0..50u8).collect(), Mode::Flaky).await;
        let src = PresignedUrlSource::open(&url, policy(), TIMEOUTS, Arc::default())
            .await
            .unwrap();
        assert_eq!(src.len(), Some(50));
        assert_eq!(hits.load(Ordering::SeqCst), 2);
    }

    #[test]
    fn content_range_parsing() {
        assert_eq!(parse_content_range("bytes 0-0/1234"), Some((0, 1234)));
        assert_eq!(parse_content_range("bytes 5-9/*"), None);
        assert_eq!(parse_content_range("items 0-0/1"), None);
    }
}
