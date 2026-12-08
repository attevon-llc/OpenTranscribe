//! Device input (D16, WN plan section 5.10): a job's PCM goes to the device once, through the
//! engine's DevicePcm arena (`ot-engine-gpu`, on its fake device), and the lane decodes windows
//! cut from it, several ranges each and across page boundaries, with no feature upload.
//!
//! The host lane reads the "device" pages back through [`PcmSource::host_samples`] (the fake
//! device's buffers are host memory), so the same windows decode to the same tokens as their
//! host features do: the gather of ranges and pages is the same one the CUDA front end runs.

mod common;

use std::ops::Range;
use std::sync::Arc;

use common::{TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_engine_gpu::fake::FakeDevice;
use ot_engine_gpu::pcm::PAGE_SAMPLES;
use ot_engine_gpu::{ConsumerId, DevicePcm, Direction, PcmArena, PinnedPool, TransferSink, Upload};
use ot_whisper::input::{InputRun, PcmSource, PcmWindow, WindowSource, runs};
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::mel::PadMode;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::search::{Strategy, WindowSearch};

const SR: u64 = 16_000;

/// Counts the arena's pinned copies.
#[derive(Default)]
struct Copies(std::sync::Mutex<Vec<(Direction, u64)>>);

impl TransferSink for Copies {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        self.0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .push((direction, bytes));
    }
}

/// The arena's PCM as the Whisper front end sees it.
struct ArenaPcm(DevicePcm<FakeDevice>);

impl std::fmt::Debug for ArenaPcm {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        self.0.fmt(f)
    }
}

impl PcmSource for ArenaPcm {
    fn page_samples(&self) -> usize {
        PAGE_SAMPLES
    }

    fn host_samples(&self, range: Range<u64>) -> Option<Vec<i16>> {
        let view = self.0.view(range.clone())?;
        let mut out = Vec::new();
        for (k, page) in view.pages.iter().enumerate() {
            let base = (view.first_page + k) as u64 * PAGE_SAMPLES as u64;
            let lo = (range.start.max(base) - base) as usize;
            let hi = (range.end.min(base + PAGE_SAMPLES as u64) - base) as usize;
            out.extend(
                page.bytes()[lo * 2..hi * 2]
                    .chunks_exact(2)
                    .map(|b| i16::from_le_bytes([b[0], b[1]])),
            );
        }
        Some(out)
    }
}

/// 70 s of tones and a little deterministic noise.
fn audio() -> Vec<i16> {
    (0..70 * SR)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let tone = (2.0 * std::f64::consts::PI * (220.0 + 40.0 * (t / 7.0).floor()) * t).sin();
            let noise = ((i.wrapping_mul(2_654_435_761) >> 7) % 2001) as f64 / 1000.0 - 1.0;
            ((0.4 * tone + 0.02 * noise) * 12_000.0) as i16
        })
        .collect()
}

/// Windows as the batched pipeline makes them: one range, two ranges across the first page
/// boundary (30 s), and a range in the last, partial page.
fn windows() -> Vec<Vec<Range<u64>>> {
    vec![
        vec![0..20 * SR],
        vec![25 * SR..32 * SR, 40 * SR..50 * SR],
        vec![55 * SR + 123..70 * SR],
    ]
}

fn decode(inputs: Vec<WindowSource>) -> TestResult<Vec<Vec<u32>>> {
    let loaded = loaded()?;
    let dims = loaded.model.dims();
    let search = WindowSearch {
        rules: logit_rules(&loaded.weights)?,
        strategy: Strategy::Beam {
            width: 1,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(6),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    };
    let shape = LaneShape {
        groups: 2,
        width: 1,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    };
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions);
    let config = LaneConfig {
        steps_per_check: 4,
        rules: rules.clone(),
    };
    let mut lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?;
    let prompt = greedy_oracle()?.sequences[0].prompt.clone();
    let mut out = vec![Vec::new(); inputs.len()];
    let mut queue = inputs.into_iter().enumerate().peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some((tag, input)) = queue.next() else {
                break;
            };
            let window = LaneWindow {
                input,
                prompt: prompt.clone(),
                search: search.clone(),
                align: None,
                capture: false,
                tag,
            };
            lane.admit(window).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            out[done.tag] = done.result?.hypotheses[0].tokens.clone();
        }
    }
    Ok(out)
}

#[test]
fn pcm_crosses_once_and_windows_decode_with_no_feature_upload() -> TestResult {
    let audio = audio();
    let dev = Arc::new(FakeDevice::default());
    let copies = Arc::new(Copies::default());
    let pool = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 1 << 16, 4)?;
    let arena = PcmArena::new(8 * 960_000);
    let mut pcm = DevicePcm::new(
        Arc::clone(&dev),
        arena,
        &[ConsumerId(1)],
        Arc::clone(&copies) as Arc<dyn TransferSink>,
    );
    let rt = tokio::runtime::Builder::new_current_thread().build()?;
    for block in audio.chunks(SR as usize) {
        rt.block_on(pcm.append(&pool, block))?;
    }
    let source: Arc<dyn PcmSource> = Arc::new(ArenaPcm(pcm));

    let device: Vec<WindowSource> = windows()
        .into_iter()
        .map(|ranges| {
            PcmWindow {
                source: Arc::clone(&source),
                ranges,
            }
            .into()
        })
        .collect();
    let n_mels = loaded()?.model.dims().num_mel_bins;
    let host: Vec<WindowSource> = windows()
        .iter()
        .map(|ranges| -> TestResult<WindowSource> {
            let clip: Vec<i16> = ranges
                .iter()
                .flat_map(|r| audio[r.start as usize..r.end as usize].iter().copied())
                .collect();
            let mel = log_mel(&clip, n_mels, PadMode::FeaturesZero)?;
            let features: Arc<[f32]> = mel.into_iter().map(|v| v as f32).collect();
            Ok(features.into())
        })
        .collect::<TestResult<_>>()?;

    // One oracle window of host features rides in the same batch, and decodes as
    // `transformers` does.
    let oracle = greedy_oracle()?;
    let first = oracle
        .sequences
        .iter()
        .find(|s| s.input == 0)
        .ok_or("no oracle input 0")?;
    let oracle_input: WindowSource = Arc::<[f32]>::from(features(first.input)?).into();
    let (mut device, mut host) = (device, host);
    device.push(oracle_input.clone());
    host.push(oracle_input);

    // The encoder stages only the oracle window as a host run: no feature of a device window
    // crosses PCIe.
    let refs: Vec<&WindowSource> = device.iter().collect();
    assert_eq!(
        runs(&refs),
        vec![InputRun::Device(0..3), InputRun::Host(3..4)]
    );
    let (from_device, from_host) = (decode(device)?, decode(host)?);
    assert_eq!(from_device, from_host, "device windows decoded differently");
    let n = from_device[3].len().min(first.tokens.len());
    assert_eq!(from_device[3][..n], first.tokens[..n]);

    // Every sample was uploaded once, as s16, and nothing else crossed.
    let seen = copies
        .0
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    assert!(seen.iter().all(|(d, _)| *d == Direction::Upload));
    assert_eq!(
        seen.iter().map(|(_, b)| b).sum::<u64>(),
        2 * audio.len() as u64
    );
    assert_eq!(dev.copies().len(), seen.len());
    Ok(())
}
