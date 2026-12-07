//! ALIGN-VRAM: the alignment model is a model of the card's registry. On the fake governor and
//! the tiny CTC fixture (host reference): nothing loads at registration, the first alignment
//! loads it, a budget that can never hold it is refused before any work with the answer every
//! other model of the card gives, its role is in the health report, and it is evicted for
//! another model like its peers.

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_align::{AlignDevice, AlignProvenance, device_bytes};
use ot_engine_core::metrics::{RoleLabel, RoleStateLabel};
use ot_engine_core::{EngineError, RejectReason};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{
    EvictingGovernor, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry,
    ModelSpec, ModelState, RegistrySettings, Residency, SystemClock, VramBudget,
};

use super::{AlignModel, Alignment};
use crate::role_health::{RoleHealth, RoleSet};

const MIB: u64 = 1 << 20;
const ID: &str = "align-en";

fn model() -> AlignModel {
    AlignModel {
        dir: PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-ctc"),
        provenance: AlignProvenance {
            repository: "ot-encoder-fixtures/w2v-ctc".into(),
            revision: "wav2vec2_refs.py".into(),
            license: "Apache-2.0".into(),
        },
        device: AlignDevice::Host,
        max_chunk_s: 10.0,
    }
}

fn registry(budget_mb: u64) -> ModelRegistry {
    let budget = VramBudget {
        vram_budget_mb: budget_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(1 << 40, 1 << 40));
    let gov = Arc::new(EvictingGovernor::new(budget, probe).unwrap());
    let settings = RegistrySettings {
        min_residency: Duration::ZERO,
        load_wait: Duration::ZERO,
        load_order: Vec::new(),
    };
    ModelRegistry::new(gov, Arc::new(SystemClock), settings)
}

fn served(reg: &ModelRegistry) -> Alignment {
    Alignment::default()
        .with_registry("en", (reg, ID), model(), "ctc-align:fixture".into())
        .unwrap()
}

/// The aligner's lease in whole MiB, rounded up.
fn lease_mb() -> u64 {
    let m = model();
    device_bytes(&m.dir, &m.provenance).unwrap().div_ceil(MIB)
}

#[test]
fn the_first_alignment_loads_the_model_through_the_registry() {
    let reg = registry(lease_mb() + 1);
    let align = served(&reg);
    let id = ModelId::new(ID);
    assert_eq!(
        reg.state(&id),
        Some(ModelState::Absent),
        "lazy: nothing loads at start"
    );

    let served = align.get("en").unwrap();
    served.admit().unwrap();
    let held = served.acquire().unwrap();
    assert_eq!(reg.state(&id), Some(ModelState::Ready));
    let mut segments = [ot_engine_proto::v1::Segment {
        start_s: 0.0,
        end_s: 1.0,
        words: vec![ot_engine_proto::v1::Word {
            word: "hello".into(),
            start_s: 0.0,
            end_s: 1.0,
            ..Default::default()
        }],
        ..Default::default()
    }];
    let pcm = vec![0.0_f32; 16_000];
    super::align_segments(held.aligner().unwrap(), &pcm, &mut segments).unwrap();

    let mut roles = RoleSet::default();
    align.report_roles(&mut roles);
    let reports = RoleHealth::new(roles, Some(reg.clone())).report();
    let role = reports
        .iter()
        .find(|r| r.role == RoleLabel::JobsAlign)
        .unwrap();
    assert_eq!(role.state, RoleStateLabel::Ready);
    assert_eq!(role.models, vec![ID.to_owned()]);
    let json = RoleHealth::json(&reports);
    assert_eq!(json["jobs.align"]["models"][0], ID);
}

#[test]
fn a_budget_that_cannot_hold_it_refuses_before_any_work_as_for_every_model() {
    let mb = lease_mb();
    assert!(
        mb > 1,
        "the fixture's lease must exceed the 1 MB budget below: {mb} MiB"
    );
    let reg = registry(1);
    let align = served(&reg);
    let served = align.get("en").unwrap();
    let refused = served.admit().unwrap_err();
    assert!(
        matches!(
            refused,
            EngineError::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                ..
            }
        ),
        "{refused:?}"
    );
    // The answer a registry model of any other role gets for the same refusal.
    let other = EngineError::from(reg.admit(&ModelId::new(ID)).unwrap_err());
    assert_eq!(format!("{refused:?}"), format!("{other:?}"));
    assert!(matches!(
        served.acquire().err(),
        Some(EngineError::ResourceExhausted {
            reason: RejectReason::DeviceBytes,
            ..
        })
    ));
    assert_eq!(reg.state(&ModelId::new(ID)), Some(ModelState::Absent));
}

struct Peer;
impl LoadedModel for Peer {
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// A lazy model as big as the aligner, of the bulk class.
struct PeerLoader(u64);
impl ModelLoader for PeerLoader {
    fn weights_bytes(&self) -> u64 {
        self.0
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(Peer))
    }
    fn unload(&self, model: Arc<dyn LoadedModel>) {
        drop(model);
    }
}

#[test]
fn an_idle_aligner_is_evicted_for_another_model_like_its_peers() {
    let mb = lease_mb();
    // Room for one of the two, not both.
    let reg = registry(mb + mb / 2);
    let align = served(&reg);
    let peer = ModelId::new("peer");
    reg.register(ModelSpec {
        id: peer.clone(),
        residency: Residency::Lazy,
        loader: Arc::new(PeerLoader(mb * MIB)),
    })
    .unwrap();
    let served = align.get("en").unwrap();
    let held = served.acquire().unwrap();
    assert!(
        reg.acquire(&peer, reg.now()).is_err(),
        "never evicted while an alignment holds it"
    );
    drop(held);
    let _peer = reg.acquire(&peer, reg.now()).unwrap();
    assert_eq!(reg.state(&ModelId::new(ID)), Some(ModelState::Absent));
    assert_eq!(reg.state(&peer), Some(ModelState::Ready));
}
