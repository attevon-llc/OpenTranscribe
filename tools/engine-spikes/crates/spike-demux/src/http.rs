//! Ranged GETs over a presigned URL as a [`RangeSource`], plus a plain streaming GET.
//!
//! A presigned GET URL is valid for GET only, so the size comes from a `Range: bytes=0-0` GET and
//! its `Content-Range` total, never a HEAD.

use std::io::Read;
use std::time::Duration;

use crate::range::{RangeSource, SourceError};

const TIMEOUT: Duration = Duration::from_secs(60);

fn agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(TIMEOUT))
        .build()
        .into()
}

fn err(e: impl std::fmt::Display) -> SourceError {
    SourceError(e.to_string())
}

/// Parses the total from a `Content-Range: bytes a-b/total` value.
#[must_use]
pub fn content_range_total(value: &str) -> Option<u64> {
    value.rsplit('/').next()?.trim().parse().ok()
}

/// A presigned object read by ranged GETs.
pub struct HttpRange {
    url: String,
    agent: ureq::Agent,
}

impl HttpRange {
    /// A source over `url`.
    #[must_use]
    pub fn new(url: &str) -> Self {
        Self {
            url: url.to_owned(),
            agent: agent(),
        }
    }
}

impl RangeSource for HttpRange {
    fn size(&mut self) -> Result<u64, SourceError> {
        let response = self
            .agent
            .get(&self.url)
            .header("Range", "bytes=0-0")
            .call()
            .map_err(err)?;
        let value = response
            .headers()
            .get("content-range")
            .and_then(|v| v.to_str().ok())
            .ok_or_else(|| err("no Content-Range on a ranged GET; the server ignores Range"))?;
        content_range_total(value)
            .ok_or_else(|| err(format!("unparseable Content-Range {value:?}")))
    }

    fn get(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError> {
        let range = format!("bytes={offset}-{}", offset + len as u64 - 1);
        let mut response = self
            .agent
            .get(&self.url)
            .header("Range", &range)
            .call()
            .map_err(err)?;
        response
            .body_mut()
            .with_config()
            .limit(len as u64)
            .read_to_vec()
            .map_err(err)
    }
}

/// Opens a front-to-back streaming GET of the whole object.
///
/// # Errors
/// Transport failure.
pub fn open_stream(url: &str) -> Result<impl Read + use<>, SourceError> {
    let response = agent().get(url).call().map_err(err)?;
    Ok(response.into_body().into_reader())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_total_is_the_number_after_the_slash() {
        assert_eq!(
            content_range_total("bytes 0-0/5368709120"),
            Some(5_368_709_120)
        );
        assert_eq!(content_range_total("bytes 0-0/*"), None);
        assert_eq!(content_range_total("garbage"), None);
    }
}
