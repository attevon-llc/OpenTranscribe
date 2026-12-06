//! The native backend's lane leases from the engine's VRAM governor: a lane whose parts do not
//! fit the budget is built at half the groups, and every lease goes back to the governor when the
//! lane is dropped or a build fails. A fake card, no GPU.

#![cfg(feature = "native")]

use std::sync::Arc;

use ot_engine_asr::whisper::native::GovernorLeases;
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, Governor, ModelId, VramBudget};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::lane::LaneShape;
use ot_whisper::residency::{Build, LaneLeaseError, lease_lane};

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

const MIB: u64 = 1024 * 1024;

/// A governor whose leases may sum to `usable_mib`.
fn governor(usable_mib: u64) -> Res<Arc<EvictingGovernor>> {
    let budget = VramBudget {
        vram_budget_mb: usable_mib,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(64 * 1024 * MIB, 64 * 1024 * MIB));
    Ok(Arc::new(EvictingGovernor::new(budget, probe)?))
}

fn shape(groups: usize) -> LaneShape {
    LaneShape {
        groups,
        width: 5,
        positions: 448,
        layers: 4,
        d_model: 1280,
        capture_heads: 0,
        frames: 1500,
        replay_rows: 0,
        patience: 1.0,
    }
}

/// 100 MiB of lane state and 20 MiB of encoder scratch per group.
fn footprint(s: &LaneShape) -> Result<LaneFootprint, DeviceError> {
    let g = s.groups as u64;
    Ok(LaneFootprint {
        lane: 100 * MIB * g,
        encoder: 20 * MIB * g,
        replay: 0,
    })
}

fn leases(governor: &Arc<EvictingGovernor>) -> GovernorLeases {
    let governor: Arc<dyn Governor> = governor.clone();
    GovernorLeases {
        governor,
        model: ModelId::new("whisper-large-v3-turbo"),
    }
}

#[test]
fn a_lane_that_does_not_fit_is_built_at_half_the_groups_and_gives_its_leases_back() -> Res {
    let g = governor(600)?;
    let built = lease_lane(&leases(&g), shape(8), footprint, |s| {
        Ok::<_, Build<DeviceError>>(s.groups)
    })?;
    assert_eq!((built.lane, built.shape.groups), (4, 4));
    assert_eq!(g.snapshot().leased_workspace_bytes, 480 * MIB);
    drop(built);
    assert_eq!(g.snapshot().leased_workspace_bytes, 0);
    Ok(())
}

#[test]
fn a_lane_refused_twice_holds_no_lease() -> Res {
    let g = governor(100)?;
    let refused = lease_lane(&leases(&g), shape(8), footprint, |s| {
        Ok::<_, Build<DeviceError>>(s.groups)
    });
    assert!(
        matches!(refused, Err(LaneLeaseError::Refused { groups: 4, .. })),
        "{refused:?}"
    );
    assert_eq!(g.snapshot().leased_workspace_bytes, 0);
    Ok(())
}
