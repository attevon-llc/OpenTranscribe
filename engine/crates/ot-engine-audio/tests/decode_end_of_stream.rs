//! A decode that dies half way fails the job: the reader never takes a closed block stream for a
//! complete recording. No ffmpeg: a fake decoder sends two blocks and then its task panics or
//! returns without ending the stream.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]
#![expect(
    clippy::panic,
    reason = "the fake decode task panics on purpose: the case under test"
)]

use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::decoder::{
    CodecKind, ContainerKind, DecodeRequest, DecodeSession, Decoder, MAX_BLOCK_SAMPLES, PcmBlock,
    StreamProbe, block_channel,
};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ingest::{
    DecodeParams, Ingest, IngestConfig, IngestError, JobHandle, SourceSpec,
};
use ot_engine_audio::metrics::NoMetrics;
use ot_engine_audio::source::{HttpTimeouts, MediaSource};
use ot_engine_audio::spool::{PcmFormat, SpoolDir};
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_core::AudioSeconds;
use tokio::sync::oneshot;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

/// How the fake decode task stops after its two blocks.
#[derive(Clone, Copy, Debug)]
enum Death {
    /// It panics, as a bug in the decode loop would.
    Panic,
    /// It returns without a word, as an early `return` would.
    Return,
}

struct DiesHalfWay(Death);

impl Decoder for DiesHalfWay {
    fn start(
        &self,
        _req: DecodeRequest,
        _source: Arc<dyn MediaSource>,
    ) -> Result<DecodeSession, DecodeError> {
        let (probe_tx, probe) = oneshot::channel();
        let (blocks_tx, blocks) = block_channel();
        let _ = probe_tx.send(Ok(StreamProbe {
            container: ContainerKind::Other,
            audio_streams: 1,
            selected: 0,
            duration: Some(AudioSeconds(10.0)),
            opened_decoders: vec![CodecKind::Pcm],
        }));
        let death = self.0;
        tokio::spawn(async move {
            for index in 0..2 {
                let block = PcmBlock {
                    index,
                    samples: vec![7_i16; MAX_BLOCK_SAMPLES].into(),
                };
                if blocks_tx.send(block).await.is_err() {
                    return;
                }
            }
            match death {
                Death::Panic => panic!("the decode loop broke half way"),
                Death::Return => drop(blocks_tx),
            }
        });
        Ok(DecodeSession { probe, blocks })
    }
}

fn job() -> JobHandle {
    JobHandle {
        cancel: CancellationToken::new(),
        deadline: Instant::now() + Duration::from_secs(30),
        progress: Box::new(|_| {}),
        correct_duration: Box::new(|_| {}),
    }
}

async fn decode_with(death: Death) -> Result<u64, IngestError> {
    let scratch = tempfile::tempdir().unwrap();
    let spool = tempfile::tempdir().unwrap();
    // Not a WAV, so ingest hands it to the decoder rather than the WAV fast path.
    let media = scratch.path().join("talk.mp4");
    std::fs::write(&media, b"not a wav, any container").unwrap();
    let cfg = IngestConfig {
        scratch_root: scratch.path().to_path_buf(),
        upload_root: None,
        ssrf: Arc::new(SsrfPolicy::default()),
        http: HttpTimeouts {
            connect: Duration::from_secs(1),
            read: Duration::from_secs(1),
            total: Duration::from_secs(2),
            max_retries: 0,
        },
        object_store: None,
        min_rt_factor: 20.0,
        unknown_duration: AudioSeconds(3600.0),
        address_space_mib: 1024,
        wall_clock: Duration::from_secs(30),
        max_samples: u64::MAX,
    };
    let ingest = Ingest::new(
        cfg,
        Arc::new(DiesHalfWay(death)),
        SpoolDir::new(spool.path().to_path_buf(), 1 << 26, Duration::from_secs(2)),
        Arc::new(NoMetrics),
    );
    let job = job();
    let fetched = ingest
        .fetch(&SourceSpec::ScratchPath(media), &job)
        .await
        .unwrap();
    let params = DecodeParams {
        audio_stream_index: 0,
        declared_duration: None,
        spool_format: PcmFormat::S16,
    };
    let decoded = ingest.decode(fetched, params, &job).await?;
    Ok(decoded.spool.len_samples())
}

#[tokio::test]
async fn a_decode_task_that_panics_half_way_fails_the_decode() {
    let result = decode_with(Death::Panic).await;
    assert!(
        matches!(result, Err(IngestError::Decode(DecodeError::Interrupted))),
        "a truncated decode passed as whole: {result:?}"
    );
}

#[tokio::test]
async fn a_decode_task_that_returns_without_ending_the_stream_fails_the_decode() {
    let result = decode_with(Death::Return).await;
    assert!(
        matches!(result, Err(IngestError::Decode(DecodeError::Interrupted))),
        "a truncated decode passed as whole: {result:?}"
    );
}
