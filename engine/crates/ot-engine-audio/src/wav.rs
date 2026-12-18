//! The handoff fast path: a canonical WAV (16 kHz, mono, signed 16-bit) is copied into the spool
//! block by block with no child process.
//!
//! The Python workers already write exactly this format to the scratch volume, so decoding it
//! again would only cost a process and a sandbox. `hound` parses the header and validates the
//! chunk sizes; anything that is not canonical returns `None` and takes the decoder path.

use std::io::{BufReader, Read, Seek};

use ot_engine_core::AudioSeconds;
use tokio::sync::oneshot;

use crate::decoder::{
    BlockSender, CodecKind, ContainerKind, DecodeRequest, DecodeSession, MAX_BLOCK_SAMPLES,
    PcmBlock, StreamProbe, block_channel,
};
use crate::errors::DecodeError;
use crate::spool::SAMPLE_RATE;

/// A canonical WAV, ready to stream into a spool.
pub(crate) struct WavHandoff<R> {
    reader: hound::WavReader<BufReader<R>>,
    samples: u64,
}

impl<R> std::fmt::Debug for WavHandoff<R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WavHandoff")
            .field("samples", &self.samples)
            .finish_non_exhaustive()
    }
}

impl<R: Read + Seek> WavHandoff<R> {
    /// Parses the header. `Ok(None)` when the file is a valid WAV in another format.
    ///
    /// # Errors
    /// [`DecodeError::Corrupt`] when the bytes are not a valid WAV at all.
    pub(crate) fn open(input: R) -> Result<Option<Self>, DecodeError> {
        let reader =
            hound::WavReader::new(BufReader::new(input)).map_err(|_| DecodeError::Corrupt)?;
        let spec = reader.spec();
        let canonical = spec.channels == 1
            && spec.sample_rate == SAMPLE_RATE
            && spec.bits_per_sample == 16
            && spec.sample_format == hound::SampleFormat::Int;
        Ok(canonical.then(|| {
            let samples = u64::from(reader.len());
            Self { reader, samples }
        }))
    }

    /// Number of samples the header declares.
    #[cfg(test)]
    pub(crate) fn len_samples(&self) -> u64 {
        self.samples
    }
}

impl<R: Read + Seek + Send + 'static> WavHandoff<R> {
    /// Streams the samples as blocks on the blocking pool, with the same session shape a decoder
    /// child gives. Dropping the session stops the copy.
    ///
    /// # Errors
    /// [`DecodeError::ZeroDuration`] for a WAV without samples.
    pub(crate) fn start(self, req: &DecodeRequest) -> Result<DecodeSession, DecodeError> {
        if self.samples == 0 {
            return Err(DecodeError::ZeroDuration);
        }
        if self.samples > req.limits.max_samples {
            return Err(DecodeError::TooLong);
        }
        let (probe_tx, probe) = oneshot::channel();
        let (blocks_tx, blocks) = block_channel();
        let probe_value = StreamProbe {
            container: ContainerKind::Wav,
            audio_streams: 1,
            selected: 0,
            #[expect(
                clippy::cast_precision_loss,
                reason = "sample counts stay far below 2^52"
            )]
            duration: Some(AudioSeconds(self.samples as f64 / f64::from(SAMPLE_RATE))),
            opened_decoders: vec![CodecKind::Pcm],
        };
        let _ = probe_tx.send(Ok(probe_value));
        tokio::task::spawn_blocking(move || copy_blocks(self.reader, &blocks_tx));
        Ok(DecodeSession { probe, blocks })
    }
}

fn copy_blocks<R: Read + Seek>(mut reader: hound::WavReader<BufReader<R>>, out: &BlockSender) {
    let mut samples = reader.samples::<i16>();
    let mut index = 0u64;
    loop {
        let mut block = Vec::with_capacity(MAX_BLOCK_SAMPLES);
        let mut failed = false;
        for sample in samples.by_ref().take(MAX_BLOCK_SAMPLES) {
            match sample {
                Ok(s) => block.push(s),
                Err(_) => {
                    failed = true;
                    break;
                }
            }
        }
        if failed {
            out.blocking_fail(DecodeError::Corrupt);
            return;
        }
        if block.is_empty() {
            out.blocking_finish();
            return;
        }
        let item = PcmBlock {
            index,
            samples: block.into(),
        };
        if out.blocking_send(item).is_err() {
            return;
        }
        index += 1;
    }
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;
    use std::time::Duration;

    use super::*;
    use crate::decoder::DecodeLimits;
    use crate::spool::PcmFormat;

    fn wav(channels: u16, rate: u32, samples: &[i16]) -> Vec<u8> {
        let mut out = Cursor::new(Vec::new());
        let spec = hound::WavSpec {
            channels,
            sample_rate: rate,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        };
        let mut writer = hound::WavWriter::new(&mut out, spec).unwrap();
        for &s in samples {
            writer.write_sample(s).unwrap();
        }
        writer.finalize().unwrap();
        out.into_inner()
    }

    fn request(max_samples: u64) -> DecodeRequest {
        DecodeRequest {
            audio_stream_index: 0,
            declared_duration: None,
            limits: DecodeLimits {
                cpu_seconds: 30,
                address_space_mib: 1024,
                wall_clock: Duration::from_secs(60),
                max_samples,
            },
            spool_format: PcmFormat::S16,
        }
    }

    #[tokio::test]
    async fn a_canonical_wav_streams_in_one_second_blocks() {
        let samples: Vec<i16> = (0..40_000).map(|i| (i % 3000) as i16 - 1500).collect();
        let handoff = WavHandoff::open(Cursor::new(wav(1, 16_000, &samples)))
            .unwrap()
            .unwrap();
        assert_eq!(handoff.len_samples(), 40_000);
        let mut session = handoff.start(&request(u64::MAX)).unwrap();
        assert_eq!(
            session.probe.await.unwrap().unwrap().container,
            ContainerKind::Wav
        );
        let mut got = Vec::new();
        let mut sizes = Vec::new();
        while let Some(block) = session.blocks.recv().await {
            let block = block.unwrap();
            assert_eq!(block.index, sizes.len() as u64);
            sizes.push(block.samples.len());
            got.extend_from_slice(&block.samples);
        }
        assert_eq!(sizes, [16_000, 16_000, 8_000]);
        assert_eq!(got, samples);
    }

    #[test]
    fn other_formats_take_the_decoder_path_and_garbage_is_corrupt() {
        for (channels, rate) in [(2, 16_000), (1, 44_100)] {
            assert!(
                WavHandoff::open(Cursor::new(wav(channels, rate, &[1, 2, 3, 4])))
                    .unwrap()
                    .is_none()
            );
        }
        assert!(matches!(
            WavHandoff::open(Cursor::new(b"not a wav".to_vec())),
            Err(DecodeError::Corrupt)
        ));
        assert!(matches!(
            WavHandoff::open(Cursor::new(Vec::new())),
            Err(DecodeError::Corrupt)
        ));
    }

    #[test]
    fn empty_and_oversize_recordings_are_refused() {
        let empty = WavHandoff::open(Cursor::new(wav(1, 16_000, &[])))
            .unwrap()
            .unwrap();
        assert!(matches!(
            empty.start(&request(u64::MAX)).err(),
            Some(DecodeError::ZeroDuration)
        ));
        let long = WavHandoff::open(Cursor::new(wav(1, 16_000, &[1; 100])))
            .unwrap()
            .unwrap();
        assert!(matches!(
            long.start(&request(50)).err(),
            Some(DecodeError::TooLong)
        ));
    }

    #[tokio::test]
    async fn a_truncated_data_chunk_ends_the_stream_with_corrupt() {
        let mut bytes = wav(1, 16_000, &[7; 1000]);
        bytes.truncate(bytes.len() - 600);
        let handoff = WavHandoff::open(Cursor::new(bytes)).unwrap().unwrap();
        let mut session = handoff.start(&request(u64::MAX)).unwrap();
        let mut last = None;
        while let Some(item) = session.blocks.recv().await {
            last = Some(item);
        }
        assert!(matches!(last, Some(Err(DecodeError::Corrupt))), "{last:?}");
    }
}
