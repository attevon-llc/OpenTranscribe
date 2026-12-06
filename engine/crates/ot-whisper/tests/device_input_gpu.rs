//! The device input (D16) and the persisted algorithms (WN-9) on the GPU, on the synthetic
//! Whisper of O-synth-T (WN plan section 5.10):
//!
//! - windows of device PCM (several ranges, across a page boundary) encode to the cross K/V their
//!   host features give, within the front end's FP16 noise, and upload no feature;
//! - a model with a tune file plans every product, writes the file, and a second load uses it.
//!
//! GPU only, under the guard of `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`, never GPU 0):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test -p ot-whisper --features kernels --test device_input_gpu -- --nocapture

#[expect(
    dead_code,
    reason = "the shared synthetic-model helpers of every test binary; this one needs the loader \
              and one input's features only"
)]
mod common;
mod gpu;

use std::ops::Range;
use std::sync::Arc;

use common::{TestResult, loaded};
use cudakit::cudarc::driver::{CudaSlice, CudaView};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::DeviceModel;
use ot_whisper::cuda::encoder::{CrossSlots, DeviceEncoder};
use ot_whisper::cuda::model::{ModelOptions, TuneOptions};
use ot_whisper::input::{DevicePages, PcmSource, PcmWindow, WindowSource};
use ot_whisper::mel::PadMode;
use ot_whisper::observe::{Direction, ModelObserver, TransferCounts, TransferKind};
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::tune::Origin;
use ot_whisper::xkv::XkvLayout;

/// The largest relative L2 between the cross K/V of device PCM and of the same audio's host
/// features: the device log-mel is within the front-end class (1e-3 in the normalised domain) of
/// the f64 reference, which the encoder's FP16 storage then carries.
const FRONT_END_REL_L2: f64 = 1e-2;

const PAGE: usize = 480_000;
const SR: u64 = 16_000;

/// PCM pages on the device, as the engine's arena holds them.
struct Pages(Vec<CudaSlice<u8>>);

impl std::fmt::Debug for Pages {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Pages")
    }
}

impl PcmSource for Pages {
    fn page_samples(&self) -> usize {
        PAGE
    }

    fn with_device_pages(
        &self,
        pages: Range<usize>,
        read: &mut dyn FnMut(DevicePages<'_>) -> Result<(), DeviceError>,
    ) -> Result<(), DeviceError> {
        let views: Vec<CudaView<'_, u8>> = self.0[pages.clone()]
            .iter()
            .map(CudaSlice::as_view)
            .collect();
        read(DevicePages {
            first_page: pages.start,
            pages: &views,
            uploaded: None,
        })
    }
}

fn audio() -> Vec<i16> {
    (0..45 * SR)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let tone = (2.0 * std::f64::consts::PI * (180.0 + 30.0 * (t / 5.0).floor()) * t).sin();
            let noise = ((i.wrapping_mul(2_654_435_761) >> 7) % 2001) as f64 / 1000.0 - 1.0;
            ((0.4 * tone + 0.02 * noise) * 12_000.0) as i16
        })
        .collect()
}

fn windows() -> Vec<Vec<Range<u64>>> {
    vec![
        vec![0..12 * SR],
        vec![20 * SR..29 * SR, 31 * SR..44 * SR + 77],
    ]
}

fn cross_kv(model: &DeviceModel<'_>, input: &WindowSource, front: bool) -> TestResult<Vec<f32>> {
    let dims = model.dims();
    let mut encoder = DeviceEncoder::new(model, 1)?;
    if front {
        encoder.with_device_input(model)?;
    }
    let mut slots = CrossSlots::new(model.runtime(), XkvLayout::new(&dims, 1))?;
    encoder.encode(model, &[input], &[0], &mut slots)?;
    let bits = model.runtime().stream().clone_dtoh(&slots.kv)?;
    Ok(bits
        .iter()
        .map(|b| half::f16::from_bits(*b).to_f32())
        .collect())
}

#[test]
fn device_pcm_encodes_as_its_host_features_and_uploads_no_feature() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let counts = Arc::new(TransferCounts::default());
    let options = ModelOptions {
        observer: Arc::clone(&counts) as Arc<dyn ModelObserver>,
        tune: None,
    };
    let model = DeviceModel::with_options(&runtime, &loaded.weights, options)?;
    let audio = audio();
    let stream = runtime.stream();
    let pages = audio
        .chunks(PAGE)
        .map(|p| stream.clone_htod(&p.iter().flat_map(|s| s.to_le_bytes()).collect::<Vec<u8>>()))
        .collect::<Result<Vec<_>, _>>()?;
    let source: Arc<dyn PcmSource> = Arc::new(Pages(pages));
    let n_mels = model.dims().num_mel_bins;
    for ranges in windows() {
        let clip: Vec<i16> = ranges
            .iter()
            .flat_map(|r| audio[r.start as usize..r.end as usize].iter().copied())
            .collect();
        let features: Arc<[f32]> = log_mel(&clip, n_mels, PadMode::FeaturesZero)?
            .into_iter()
            .map(|v| v as f32)
            .collect();
        let before = counts.bytes(Direction::H2d, TransferKind::Features);
        let device = cross_kv(
            &model,
            &PcmWindow {
                source: Arc::clone(&source),
                ranges,
            }
            .into(),
            true,
        )?;
        assert_eq!(
            counts.bytes(Direction::H2d, TransferKind::Features),
            before,
            "a device window uploaded features"
        );
        let host = cross_kv(&model, &features.into(), false)?;
        assert!(counts.bytes(Direction::H2d, TransferKind::Features) > before);
        let agreement = compare_f32(&device, &host)?;
        eprintln!("device PCM against host features: {agreement:?}");
        assert!(agreement.rel_l2 <= FRONT_END_REL_L2, "{agreement:?}");
    }
    Ok(())
}

#[test]
fn a_tune_file_is_written_once_and_used_by_the_next_load() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let dir = tempfile::tempdir()?;
    let options = || ModelOptions {
        observer: Arc::new(TransferCounts::default()),
        tune: Some(TuneOptions {
            models: dir.path().to_owned(),
            tuning: Some(cudakit::Tuning::default()),
        }),
    };
    let features: Arc<[f32]> = Arc::from(common::features(0)?);
    let input: WindowSource = features.into();

    let first = DeviceModel::with_options(&runtime, &loaded.weights, options())?;
    assert_eq!(first.tune_origin(), Some(Origin::Missing));
    let kv_first = cross_kv(&first, &input, false)?;
    assert!(first.save_tuning()?, "nothing was tuned");
    assert!(
        !first.save_tuning()?,
        "a second save with nothing new wrote"
    );
    drop(first);

    let second = DeviceModel::with_options(&runtime, &loaded.weights, options())?;
    let Some(Origin::Loaded(n)) = second.tune_origin() else {
        panic!(
            "the second load did not use the file: {:?}",
            second.tune_origin()
        );
    };
    assert!(n > 0);
    let kv_second = cross_kv(&second, &input, false)?;
    assert!(
        !second.save_tuning()?,
        "the stored algorithms were tuned again"
    );
    assert_eq!(
        kv_first, kv_second,
        "the same algorithms gave different bits"
    );
    Ok(())
}
