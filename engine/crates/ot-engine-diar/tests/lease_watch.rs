//! What a model really takes of the card is read after the jobs it runs, not after its load:
//! speakrs' arenas grow with the audio, so a figure taken right after a one-chunk warm-up reads
//! far under the peak (GPUM, 2026-12-06: 738 MiB at load, 2082 to 2214 MiB at the peak, against a
//! lease of 2593 MiB) and advised a lease 1.4 GiB too small.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::sync::{Arc, Mutex, PoisonError};

use ot_engine_diar::DiarBackend;
use ot_engine_diar::fake::{FakeBackend, FakeLog, FakeScript};
use ot_engine_diar::lease_watch::{LeasePeak, LeasePeakSink, LeaseWatch};
use ot_engine_diar::types::DiarInput;
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, Governor, ModelId, Residency, VramBudget};

const MIB: u64 = 1 << 20;
const TOTAL: u64 = 12_288 * MIB;
/// The speakrs lease GPUM measured against: 33 MiB of weights and 2560 MiB of workspace.
const LEASE: u64 = 2593 * MIB;

#[derive(Default)]
struct Peaks(Mutex<Vec<LeasePeak>>);

impl LeasePeakSink for Peaks {
    fn peak(&self, peak: LeasePeak) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(peak);
    }
}

impl Peaks {
    fn taken_mib(&self) -> Vec<u64> {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .map(|p| p.taken_bytes / MIB)
            .collect()
    }
}

struct Rig {
    probe: Arc<FakeProbe>,
    peaks: Arc<Peaks>,
    backend: LeaseWatch<FakeBackend>,
}

/// A card with `baseline` free before the model loaded, watched from there.
fn rig(baseline: u64) -> Rig {
    let probe = Arc::new(FakeProbe::new(baseline, TOTAL));
    let peaks = Arc::new(Peaks::default());
    let backend = LeaseWatch::new(
        FakeBackend::new(FakeScript::default(), FakeLog::new()),
        Some((Arc::clone(&probe) as _, baseline)),
        LEASE,
        Arc::clone(&peaks) as _,
    );
    Rig {
        probe,
        peaks,
        backend,
    }
}

fn job(backend: &mut LeaseWatch<FakeBackend>) {
    let audio = [0.0_f32; 16];
    let input = DiarInput {
        audio: &audio,
        file_id: "f",
    };
    for r in backend.infer(&[input]) {
        r.unwrap();
    }
}

#[test]
fn the_figure_is_the_high_water_mark_of_the_jobs_not_the_memory_right_after_load() {
    let mut r = rig(10_000 * MIB);
    // Loaded and warmed up: 738 MiB taken. Nothing reported until a real job has run.
    r.probe.set_free(10_000 * MIB - 738 * MIB);
    assert!(r.peaks.taken_mib().is_empty());
    // The first real job grows the arenas.
    r.probe.set_free(10_000 * MIB - 2_082 * MIB);
    job(&mut r.backend);
    // A longer file grows them more; a shorter one after it does not lower the mark.
    r.probe.set_free(10_000 * MIB - 2_214 * MIB);
    job(&mut r.backend);
    r.probe.set_free(10_000 * MIB - 1_500 * MIB);
    job(&mut r.backend);
    assert_eq!(r.peaks.taken_mib(), [2_082, 2_214]);
}

#[test]
fn an_embed_call_is_a_job_too() {
    let mut r = rig(10_000 * MIB);
    r.probe.set_free(10_000 * MIB - 900 * MIB);
    let window = [0.0_f32; 16];
    r.backend.embed(&[&window]).pop().unwrap().unwrap();
    assert_eq!(r.peaks.taken_mib(), [900]);
}

#[test]
fn the_error_is_measured_beyond_the_lease_and_only_a_taking_beyond_it_is_worth_a_warning() {
    let under = LeasePeak {
        taken_bytes: 2_214 * MIB,
        leased_bytes: LEASE,
    };
    assert_eq!(under.error_bytes(), -379 * i64::try_from(MIB).unwrap());
    assert!(
        !under.overruns(),
        "the lease covers long recordings; a figure under it is no advice to shrink it"
    );
    let near = LeasePeak {
        taken_bytes: LEASE + LEASE / 20,
        leased_bytes: LEASE,
    };
    assert!(!near.overruns(), "5 percent over is inside the headroom");
    let over = LeasePeak {
        taken_bytes: LEASE + LEASE / 5,
        leased_bytes: LEASE,
    };
    assert!(over.overruns());
}

#[test]
fn without_a_card_to_read_nothing_is_reported() {
    let peaks = Arc::new(Peaks::default());
    let mut backend = LeaseWatch::new(
        FakeBackend::new(FakeScript::default(), FakeLog::new()),
        None,
        0,
        Arc::clone(&peaks) as _,
    );
    job(&mut backend);
    assert!(peaks.taken_mib().is_empty());
}

/// On a full engine the card's free memory also fell by the Whisper and text-encoder leases that
/// loaded after speakrs, and the watch read 4,474,601,472 B taken against a 2,718,957,568 B lease.
/// Other models' leases are their own accounting; an allocation nobody leased still counts.
#[test]
fn what_other_models_lease_after_speakrs_is_not_charged_to_it() {
    let baseline = 10_000 * MIB;
    let probe = Arc::new(FakeProbe::new(baseline, TOTAL));
    let budget = VramBudget {
        vram_budget_mb: 11_000,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let governor =
        Arc::new(EvictingGovernor::new(budget, Arc::new(FakeProbe::new(TOTAL, TOTAL))).unwrap());
    let speakrs = ModelId::new("speakrs-community1");
    let _own = governor.lease_workspace(&speakrs, LEASE).unwrap();
    let peaks = Arc::new(Peaks::default());
    let mut backend = LeaseWatch::new(
        FakeBackend::new(FakeScript::default(), FakeLog::new()),
        Some((Arc::clone(&probe) as _, baseline)),
        LEASE,
        Arc::clone(&peaks) as _,
    )
    .excluding_other_leases(Arc::clone(&governor) as Arc<dyn Governor>, speakrs);
    // Whisper leases 1,600 MiB and takes it; speakrs' arenas reach 2,214 MiB.
    let whisper = ModelId::new("whisper-large-v3-turbo");
    let _w = governor
        .lease_weights(&whisper, 1_600 * MIB, Residency::Lazy)
        .unwrap();
    probe.set_free(baseline - 2_214 * MIB - 1_600 * MIB);
    job(&mut backend);
    // An unleased 456 MiB (the gender classifier) still counts.
    probe.set_free(baseline - 2_214 * MIB - 1_600 * MIB - 456 * MIB);
    job(&mut backend);
    assert_eq!(peaks.taken_mib(), [2_214, 2_670]);
}
