//! GPU parity of the NVIDIA streaming live engine: the words the live
//! path finalises for a recording equal the words of NeMo's own cache-aware streaming tokens for
//! it, at the same lookahead and FP32 (scriptrs: "streams give NeMo's streaming tokens exactly").
//! The engine's tick, its batching and its catch-up must add no drift.
//!
//! The reference is scriptrs' `dev-tools/nemo/stream_ref.py --dump N` output: `r<L>.dump.safetensors`
//! holds each dumped utterance's audio (`utt<i>.audio`, f32 at 16 kHz) and NeMo's final tokens
//! (`utt<i>.tokens`). Needs a CUDA card, the converted set and the references, so it is ignored.
//! English (lookahead 6):
//!
//! ```text
//! OT_NEMOTRON_DIR=<models root>/nemotron-speech-streaming-en-0_6b/<revision> \
//! OT_NEMOTRON_STREAM_REF=<stream_ref.py --out>/nemotron-speech-streaming-en-0.6b \
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<card> \
//! cargo test -p ot-engine-server --features parakeet --test live_streaming_gpu -- --ignored
//! ```
//!
//! Multilingual, in `en-US` at lookahead 3 (320 ms, where scriptrs gives NeMo's tokens exactly for
//! Nemotron 3.5): `OT_NEMOTRON35_DIR` (`nemotron-3_5-asr-streaming-0_6b/<revision>`) and
//! `OT_NEMOTRON35_STREAM_REF` (`stream_ref.py --model nemotron-3.5 --lang en-US --lookahead 3`).
//! NeMo keeps the language tag the model emits (`<en-US>`) in its tokens; it is a special token,
//! which scriptrs and therefore the live words leave out, and so does the reference here.

#![cfg(feature = "parakeet")]
#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers: a failure there is a failed test"
)]

use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_config::{LiveStreamingPrecision, LiveStreamingSet};
use ot_engine_live::asr::redecode::{SpeechFactory, SpeechSource};
use ot_engine_live::asr::streaming::{BackendFactory, Lookaheads, StreamingEngine, TickSettings};
use ot_engine_live::asr::window::SpeechPoll;
use ot_engine_live::asr::{AsrSessionCfg, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::protocol::{Captions, LiveEngineKind, ServerEvent};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::SlotTable;
use ot_engine_server::live_stream::{ScriptrsStreaming, StreamingSettings, languages};
use safetensors::SafeTensors;

/// One 40 ms socket frame of 16 kHz audio.
const FRAME: usize = 640;

/// A voice activity source that never ends an utterance: the reference streams each recording
/// whole.
struct Never;

impl SpeechSource for Never {
    fn poll(&mut self, _ring: &PcmRing, _now: SessionTime) -> SpeechPoll {
        SpeechPoll::default()
    }
}

fn env_path(name: &str) -> PathBuf {
    PathBuf::from(std::env::var_os(name).unwrap_or_else(|| panic!("{name} is not set")))
}

/// The vocabulary of the converted set, id to piece.
fn vocab(dir: &std::path::Path) -> Vec<String> {
    std::fs::read_to_string(dir.join("vocab.txt"))
        .unwrap()
        .lines()
        .map(|line| line.rsplit_once(' ').unwrap().0.to_owned())
        .collect()
}

/// NeMo's tokens as words: SentencePiece pieces joined, `▁` opening a word, special tokens
/// (`<en-US>`, scriptrs' rule: in angle brackets and not `<unk>`) left out.
fn reference_words(tokens: &[i64], pieces: &[String]) -> Vec<String> {
    let text: String = tokens
        .iter()
        .map(|&t| pieces[usize::try_from(t).unwrap()].as_str())
        .filter(|p| !(p.starts_with('<') && p.ends_with('>') && *p != "<unk>"))
        .map(|p| p.replace('\u{2581}', " "))
        .collect();
    text.split_whitespace().map(str::to_owned).collect()
}

fn f32s(bytes: &[u8]) -> Vec<f32> {
    bytes
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes(b.try_into().unwrap()))
        .collect()
}

fn i64s(bytes: &[u8]) -> Vec<i64> {
    bytes
        .chunks_exact(8)
        .map(|b| i64::from_le_bytes(b.try_into().unwrap()))
        .collect()
}

/// The words the engine finalises for `audio`, fed as 40 ms frames as fast as they can be.
fn live_words(
    engine: &StreamingEngine<ScriptrsStreaming>,
    id: &str,
    language: &str,
    audio: &[f32],
) -> Vec<String> {
    let ring = Arc::new(PcmRing::new(audio.len() + FRAME));
    let sink = EventSink::new();
    let slots = SlotTable::new(
        [(LiveEngineKind::NvidiaStreaming, 1)],
        Duration::from_secs(60),
    );
    let lease = slots
        .reserve(LiveEngineKind::NvidiaStreaming, id, Instant::now())
        .unwrap();
    let cfg = AsrSessionCfg {
        session_uuid: id.to_owned(),
        language: language.to_owned(),
        lookahead_ms: 560,
        lookahead: None,
        captions: Captions::Live,
        whisper_model: None,
        parakeet_model: None,
        sink: sink.clone(),
        ring: Arc::clone(&ring),
    };
    let mut session = engine.open(&cfg, &lease).unwrap();
    // LibriSpeech is 16-bit audio, so the PCM16 the socket carries is the reference's audio.
    let pcm: Vec<i16> = audio
        .iter()
        .map(|s| (s * 32_768.0).round().clamp(-32_768.0, 32_767.0) as i16)
        .collect();
    for frame in pcm.chunks(FRAME) {
        ring.write(ring.end(), frame, Instant::now()).unwrap();
        session.on_audio(&ring, SessionTime(ring.end()));
    }
    session.on_stop();
    let mut words = Vec::new();
    let give_up = Instant::now() + Duration::from_secs(120);
    loop {
        assert!(Instant::now() < give_up, "no end of utterance for {id}");
        for frame in sink.drain() {
            if let ServerEvent::Final { words: w, eou, .. } = frame.event {
                words.extend(w.into_iter().map(|w| w.w));
                if eou {
                    return words;
                }
            }
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// One set's parity run: its converted set from `dir_env`, its `stream_ref.py` output from
/// `ref_env`, at `lookahead` and FP32, every session in `language`.
fn parity(set: LiveStreamingSet, dir_env: &str, ref_env: &str, lookahead: u32, language: &str) {
    let dir = env_path(dir_env);
    let reference =
        std::fs::read(env_path(ref_env).join(format!("r{lookahead}.dump.safetensors"))).unwrap();
    let dump = SafeTensors::deserialize(&reference).unwrap();
    let pieces = vocab(&dir);
    let settings = StreamingSettings {
        set,
        dir,
        lookahead: usize::try_from(lookahead).unwrap(),
        precision: LiveStreamingPrecision::Fp32,
        max_streams: 1,
        max_batch: 1,
        weights_bytes: 0,
        residency: ot_engine_gpu::Residency::Lazy,
    };
    let make: BackendFactory<ScriptrsStreaming> =
        Box::new(move |_| ScriptrsStreaming::load(&settings));
    let speech: SpeechFactory = Arc::new(|| Ok(Box::new(Never)));
    let engine = StreamingEngine::start(
        make,
        Lookaheads {
            default: lookahead,
            offered: vec![lookahead],
            // The model's own token times, compared with NeMo's: no offset.
            timing_offsets_ms: std::collections::BTreeMap::new(),
        },
        languages(set),
        speech,
        TickSettings::default(),
    )
    .unwrap();
    let mut compared = 0;
    while let Ok(audio) = dump.tensor(&format!("utt{compared}.audio")) {
        let tokens = i64s(
            dump.tensor(&format!("utt{compared}.tokens"))
                .unwrap()
                .data(),
        );
        let id = format!("utt{compared}");
        assert_eq!(
            live_words(&engine, &id, language, &f32s(audio.data())),
            reference_words(&tokens, &pieces),
            "{id}"
        );
        compared += 1;
    }
    assert!(compared > 0, "the dump holds no utterance");
}

#[test]
#[ignore = "needs a CUDA card, the converted Nemotron set and stream_ref.py references"]
fn the_live_path_finalises_nemos_streaming_words_at_fp32() {
    parity(
        LiveStreamingSet::NemotronEn,
        "OT_NEMOTRON_DIR",
        "OT_NEMOTRON_STREAM_REF",
        6,
        "en",
    );
}

#[test]
#[ignore = "needs a CUDA card, the converted Nemotron 3.5 set and stream_ref.py references"]
fn the_multilingual_live_path_finalises_nemos_streaming_words_at_fp32() {
    parity(
        LiveStreamingSet::Nemotron35,
        "OT_NEMOTRON35_DIR",
        "OT_NEMOTRON35_STREAM_REF",
        3,
        "en-US",
    );
}
