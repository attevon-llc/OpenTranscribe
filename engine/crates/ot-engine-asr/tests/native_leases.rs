//! The native backend's lanes inside the model's resident lease from the card's registry
//! ([`CoveredLeases`]): parts are granted until the lease is covered and refused past it, a lane
//! whose parts do not fit is built at half the groups, and every part's bytes come back when the
//! lane is dropped or a build fails. No GPU.

#![cfg(feature = "native")]

use ot_engine_asr::whisper::native::CoveredLeases;
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::lane::LaneShape;
use ot_whisper::residency::{Build, LaneLeaseError, LeasePart, Leases, lease_lane};

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

const MIB: u64 = 1024 * 1024;

fn shape(groups: usize) -> LaneShape {
    LaneShape {
        groups,
        width: 5,
        positions: 448,
        layers: 4,
        d_model: 1280,
        capture_heads: 0,
        frames: 1500,
        decode_capture: false,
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

#[test]
fn parts_are_granted_until_the_lease_is_covered_and_given_back_on_drop() -> Res {
    let leases = CoveredLeases::new(600 * MIB);
    let lane = leases.lease(LeasePart::Lane, 500 * MIB)?;
    let encoder = leases.lease(LeasePart::Encoder, 100 * MIB)?;
    assert_eq!(leases.left(), 0);
    let refused = leases.lease(LeasePart::Replay, 1);
    assert!(
        matches!(&refused, Err(r) if r.part == LeasePart::Replay && r.bytes == 1),
        "{refused:?}"
    );
    drop(lane);
    assert_eq!(leases.left(), 500 * MIB);
    drop(encoder);
    assert_eq!(leases.left(), 600 * MIB);
    Ok(())
}

#[test]
fn a_lane_that_does_not_fit_is_built_at_half_the_groups_and_gives_its_bytes_back() -> Res {
    let leases = CoveredLeases::new(600 * MIB);
    let built = lease_lane(&leases, shape(8), footprint, |s| {
        Ok::<_, Build<DeviceError>>(s.groups)
    })?;
    assert_eq!((built.lane, built.shape.groups), (4, 4));
    assert_eq!(leases.left(), 120 * MIB);
    drop(built);
    assert_eq!(leases.left(), 600 * MIB);
    Ok(())
}

#[test]
fn a_lane_refused_twice_holds_nothing() -> Res {
    let leases = CoveredLeases::new(100 * MIB);
    let refused = lease_lane(&leases, shape(8), footprint, |s| {
        Ok::<_, Build<DeviceError>>(s.groups)
    });
    assert!(
        matches!(refused, Err(LaneLeaseError::Refused { groups: 4, .. })),
        "{refused:?}"
    );
    assert_eq!(leases.left(), 100 * MIB);
    Ok(())
}
