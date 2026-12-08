//! The Wave 1 ledger tests, kept and run against the evicting governor (wave-2 plan section 5.3:
//! the governor that replaces `StaticLedger` must still pass them).

use std::sync::Arc;

use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{
    EvictingGovernor, Governor, LeaseKind, ModelId, Residency, VramBudget, VramError,
};
use proptest::prelude::*;

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;

/// 12 000 MiB budget, 1 000 headroom, 1 000 external: 10 000 MiB usable.
fn budget() -> VramBudget {
    VramBudget {
        vram_budget_mb: 12_000,
        headroom_mb: 1_000,
        reserved_external_mb: 1_000,
        pcm_arena_mb: 0,
    }
}

fn ledger_with(probe: Arc<FakeProbe>) -> Result<EvictingGovernor, VramError> {
    EvictingGovernor::new(budget(), probe)
}

fn roomy_probe() -> Arc<FakeProbe> {
    Arc::new(FakeProbe::new(64 * GIB, 64 * GIB))
}

#[test]
fn usable_budget_deducts_headroom_external_and_arena() {
    let b = VramBudget {
        pcm_arena_mb: 500,
        ..budget()
    };
    assert_eq!(b.usable_bytes().unwrap(), 9_500 * MIB);
    let too_small = VramBudget {
        vram_budget_mb: 1_000,
        ..budget()
    };
    assert!(matches!(
        too_small.usable_bytes(),
        Err(VramError::BudgetTooSmall { .. })
    ));
}

#[test]
fn lease_refused_over_budget() {
    let ledger = ledger_with(roomy_probe()).unwrap();
    let m = ModelId::new("speakrs-community1");
    let _w = ledger
        .lease_weights(&m, 6_000 * MIB, Residency::Pinned)
        .unwrap();
    let err = ledger.lease_workspace(&m, 4_001 * MIB).unwrap_err();
    match err {
        VramError::OverBudget {
            requested,
            leased,
            usable,
            ..
        } => {
            assert_eq!(requested, 4_001 * MIB);
            assert_eq!(leased, 6_000 * MIB);
            assert_eq!(usable, 10_000 * MIB);
        }
        other => panic!("expected OverBudget, got {other:?}"),
    }
    // Exactly the rest of the budget still fits.
    assert!(ledger.lease_workspace(&m, 4_000 * MIB).is_ok());
}

#[test]
fn lease_refused_when_device_has_less_free_than_declared() {
    // The budget has room, but another process took more than the profile declared.
    let probe = roomy_probe();
    let ledger = ledger_with(Arc::clone(&probe)).unwrap();
    probe.set_free(500 * MIB);
    let err = ledger
        .lease_weights(&ModelId::new("m"), 600 * MIB, Residency::Lazy)
        .unwrap_err();
    match &err {
        VramError::DeviceFull {
            requested, free, ..
        } => {
            assert_eq!(*requested, 600 * MIB);
            assert_eq!(*free, 500 * MIB);
        }
        other => panic!("expected DeviceFull, got {other:?}"),
    }
    let text = err.to_string();
    assert!(text.contains(&(600 * MIB).to_string()) && text.contains(&(500 * MIB).to_string()));
    assert!(ledger.snapshot().leases.is_empty());
}

#[test]
fn leases_release_on_drop() {
    let ledger = ledger_with(roomy_probe()).unwrap();
    let m = ModelId::new("m");
    let lease = ledger.lease_workspace(&m, 10_000 * MIB).unwrap();
    assert!(ledger.lease_workspace(&m, 1).is_err());
    drop(lease);
    assert_eq!(ledger.snapshot().leased_bytes(), 0);
    assert!(ledger.lease_workspace(&m, 10_000 * MIB).is_ok());
}

#[test]
fn snapshot_sums_by_kind() {
    let probe = Arc::new(FakeProbe::new(8 * GIB, 12 * GIB));
    let ledger = ledger_with(probe).unwrap();
    let a = ModelId::new("a");
    let b = ModelId::new("b");
    let _a_weights = ledger
        .lease_weights(&a, 40 * MIB, Residency::Pinned)
        .unwrap();
    let _a_workspace = ledger.lease_workspace(&a, 1_000 * MIB).unwrap();
    let _b_weights = ledger
        .lease_weights(&b, 3_000 * MIB, Residency::Lazy)
        .unwrap();
    let s = ledger.snapshot();
    assert_eq!(s.leased_weights_bytes, 3_040 * MIB);
    assert_eq!(s.leased_workspace_bytes, 1_000 * MIB);
    assert_eq!(s.usable_bytes, 10_000 * MIB);
    assert_eq!(s.device, Some((8 * GIB, 12 * GIB)));
    // 4 GiB used on the device, 4 040 MiB of it leased.
    assert_eq!(s.held_by_others_bytes(), Some(4 * GIB - 4_040 * MIB));
    let kinds: Vec<_> = s
        .leases
        .iter()
        .map(|l| (l.model.as_str(), l.kind))
        .collect();
    assert_eq!(
        kinds,
        [
            ("a", LeaseKind::Weights),
            ("a", LeaseKind::Workspace),
            ("b", LeaseKind::Weights)
        ]
    );
}

#[derive(Debug, Clone)]
enum Op {
    Lease { weights: bool, mib: u64 },
    Drop(usize),
    DeviceFree(u64),
}

fn op() -> impl Strategy<Value = Op> {
    prop_oneof![
        (any::<bool>(), 0u64..6_000).prop_map(|(weights, mib)| Op::Lease { weights, mib }),
        (0usize..16).prop_map(Op::Drop),
        (0u64..16_000).prop_map(Op::DeviceFree),
    ]
}

proptest! {
    #[test]
    fn ledger_never_exceeds_budget(ops in proptest::collection::vec(op(), 1..64)) {
        let probe = roomy_probe();
        let ledger = ledger_with(Arc::clone(&probe)).unwrap();
        let usable = budget().usable_bytes().unwrap();
        let m = ModelId::new("m");
        let mut live = Vec::new();
        for op in ops {
            match op {
                Op::Lease { weights, mib } => {
                    let r = if weights {
                        ledger.lease_weights(&m, mib * MIB, Residency::Pinned)
                    } else {
                        ledger.lease_workspace(&m, mib * MIB)
                    };
                    if let Ok(lease) = r {
                        live.push(lease);
                    }
                }
                Op::Drop(i) => {
                    if !live.is_empty() {
                        drop(live.remove(i % live.len()));
                    }
                }
                Op::DeviceFree(mib) => probe.set_free(mib * MIB),
            }
            let s = ledger.snapshot();
            let held: u64 = live.iter().map(|l| l.bytes()).sum();
            prop_assert!(s.leased_bytes() <= usable);
            prop_assert_eq!(s.leased_bytes(), held);
        }
    }
}

#[test]
fn an_index_lease_is_its_own_kind_counts_against_the_budget_and_is_never_evictable() {
    let probe = Arc::new(FakeProbe::new(8 * GIB, 12 * GIB));
    let ledger = ledger_with(probe).unwrap();
    let scope = ModelId::new("voiceprint-index");
    let index = ledger.lease_index(&scope, 600 * MIB).unwrap();
    let _workspace = ledger
        .lease_workspace(&ModelId::new("a"), 400 * MIB)
        .unwrap();
    let s = ledger.snapshot();
    assert_eq!(s.leased_index_bytes, 600 * MIB);
    assert_eq!(s.leased_workspace_bytes, 400 * MIB);
    assert_eq!(s.leased_bytes(), 1_000 * MIB);
    assert_eq!(s.held_by_others_bytes(), Some(4 * GIB - 1_000 * MIB));
    assert_eq!(s.leases[0].kind, LeaseKind::Index);
    assert_eq!(LeaseKind::Index.to_string(), "index");
    // The registry cannot give an index back: only the workspace is evictable.
    assert_eq!(ledger.room(0).evictable_bytes, 400 * MIB);
    assert!(matches!(
        ledger.lease_index(&scope, 9_001 * MIB),
        Err(VramError::OverBudget {
            kind: LeaseKind::Index,
            ..
        })
    ));
    drop(index);
    assert_eq!(ledger.snapshot().leased_index_bytes, 0);
}
