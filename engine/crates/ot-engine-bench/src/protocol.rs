//! The client's half of protocol v1: the frames a client sends.
//!
//! Server events are not typed here. The harness records each one as the JSON the server sent
//! and the scorer reads the fields it needs, so a field added to the protocol never breaks a run,
//! and a field removed shows up as a scorer error rather than as a silent default.

use serde::Serialize;

/// The subprotocol the engine answers with.
pub(crate) const SUBPROTOCOL: &str = "ot-live.v1";
/// Prefix of the subprotocol that carries the token (`ot-live.token.<JWS>`).
pub(crate) const TOKEN_SUBPROTOCOL_PREFIX: &str = "ot-live.token.";
/// Sample rate of the stream.
pub(crate) const SAMPLE_RATE: u32 = 16_000;
/// Length of the little-endian header before each audio payload.
pub(crate) const AUDIO_HEADER_LEN: usize = 20;
/// Frame kind of PCM audio.
pub(crate) const KIND_AUDIO: u8 = 1;
/// Protocol version in the header.
pub(crate) const VERSION: u8 = 1;

/// The `start` frame.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct Start<'a> {
    /// Always `start`.
    #[serde(rename = "type")]
    pub kind: &'static str,
    /// Protocol version.
    pub v: u8,
    /// Language code or `auto`.
    pub language: &'a str,
    /// Engine id or `auto`.
    pub engine: &'a str,
    /// Look-ahead the client allows, milliseconds.
    pub lookahead_ms: u32,
    /// Sample rate.
    pub sample_rate: u32,
    /// Always `pcm_s16le`.
    pub format: &'static str,
    /// Frame length in milliseconds.
    pub frame_ms: u32,
}

impl<'a> Start<'a> {
    /// A `start` for a stream of `frame_ms` frames.
    #[must_use]
    pub(crate) const fn new(language: &'a str, engine: &'a str, frame_ms: u32) -> Self {
        Self {
            kind: "start",
            v: 1,
            language,
            engine,
            lookahead_ms: 160,
            sample_rate: SAMPLE_RATE,
            format: "pcm_s16le",
            frame_ms,
        }
    }
}

/// A `clock` frame (the estimate of the offset between the two clocks starts here).
#[must_use]
pub(crate) fn clock_frame(t0_us: u64) -> String {
    format!(r#"{{"type":"clock","t0_us":{t0_us}}}"#)
}

/// The `stop` frame.
pub(crate) const STOP_FRAME: &str = r#"{"type":"stop"}"#;

/// An audio frame: the 20-byte header (`u8 kind`, `u8 version`, `u16 flags`, `u64
/// first_sample_index`, `u64 send_unix_us`, all little-endian) then the PCM.
#[must_use]
pub(crate) fn audio_frame(first_sample_index: u64, send_unix_us: u64, pcm: &[i16]) -> Vec<u8> {
    let mut out = Vec::with_capacity(AUDIO_HEADER_LEN + pcm.len() * 2);
    out.push(KIND_AUDIO);
    out.push(VERSION);
    out.extend_from_slice(&0_u16.to_le_bytes());
    out.extend_from_slice(&first_sample_index.to_le_bytes());
    out.extend_from_slice(&send_unix_us.to_le_bytes());
    for sample in pcm {
        out.extend_from_slice(&sample.to_le_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_audio_header_is_twenty_little_endian_bytes_then_the_samples() {
        let frame = audio_frame(0x0102_0304_0506_0708, 0x1112_1314_1516_1718, &[1, -2]);
        assert_eq!(frame.len(), AUDIO_HEADER_LEN + 4);
        assert_eq!(&frame[..4], [1, 1, 0, 0]);
        assert_eq!(&frame[4..12], 0x0102_0304_0506_0708_u64.to_le_bytes());
        assert_eq!(&frame[12..20], 0x1112_1314_1516_1718_u64.to_le_bytes());
        assert_eq!(&frame[20..], [1, 0, 0xfe, 0xff]);
    }

    #[test]
    fn start_serialises_to_the_documented_fields() {
        let json = serde_json::to_value(Start::new("en", "auto", 40)).unwrap_or_default();
        assert_eq!(
            json,
            serde_json::json!({"type":"start","v":1,"language":"en","engine":"auto",
                "lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40})
        );
    }
}
