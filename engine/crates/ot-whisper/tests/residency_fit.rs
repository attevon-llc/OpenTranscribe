//! The decode lane a resident Whisper model is loaded with when the card has less room than the
//! slot's lane needs (`ot_whisper::residency::fit_lane`).
//!
//! The figures are the refusals measured on an RTX 3080 Ti 12 GB (profile `rtx3080ti-12g`,
//! 2026-12-08): `need_bytes 9304453120` (large-v3) and `9918331996` (large-v2) for the slot's
//! lane of eight groups of five, against `budget_bytes 10976493568` with `leased 4108320768`
//! pinned and nothing evictable. Dimensions and alignment-head counts are the exported
//! manifests' (`models export-whisper`).

use ot_whisper::cuda::DeviceError;
use ot_whisper::lane::state::LaneShape;
use ot_whisper::manifest::Dims;
use ot_whisper::mel::device::HOST_FEATURES_BATCH;
use ot_whisper::residency::{fit_lane, resident_bytes};

/// What the pinned models left of the 3080 Ti's budget when the large models were refused.
const ROOM_3080TI: u64 = 10_976_493_568 - 4_108_320_768;

/// A Whisper of `layers` encoder and decoder layers, width `d_model`, `mels` mel bins.
fn whisper(d_model: usize, (encoder, decoder): (usize, usize), mels: usize) -> Dims {
    Dims {
        num_mel_bins: mels,
        vocab_size: if mels == 128 { 51_866 } else { 51_865 },
        d_model,
        encoder_layers: encoder,
        encoder_attention_heads: d_model / 64,
        encoder_ffn_dim: 4 * d_model,
        decoder_layers: decoder,
        decoder_attention_heads: d_model / 64,
        decoder_ffn_dim: 4 * d_model,
        max_source_positions: 1500,
        max_target_positions: 448,
    }
}

/// (dims, alignment heads) of each model.
fn large_v3() -> (Dims, usize) {
    (whisper(1280, (32, 32), 128), 10)
}
fn large_v2() -> (Dims, usize) {
    (whisper(1280, (32, 32), 80), 23)
}
fn large_v1() -> (Dims, usize) {
    (whisper(1280, (32, 32), 80), 9)
}
fn medium() -> (Dims, usize) {
    (whisper(1024, (24, 24), 80), 6)
}
fn turbo() -> (Dims, usize) {
    (whisper(1280, (32, 4), 128), 6)
}

/// Whether the slot's lane keeps capture rows for decode capture: `true` is live AlignAtt, as
/// shipped (`EngineConfig::decode_capture`); `false` is batch alignment alone, whose passes hold
/// their own buffers.
type Capture = bool;
const ALIGNATT: Capture = true;
const BATCH_ONLY: Capture = false;

/// The slot's lanes (`native.lane`: eight groups of five, aligning) and the detection lane, as
/// `native::device::shapes` builds them.
fn lanes((dims, heads): &(Dims, usize), capture: Capture) -> (LaneShape, LaneShape) {
    let decode = LaneShape::of_model(dims, 8, 5).aligning(*heads);
    (
        if capture {
            decode.capturing_decode()
        } else {
            decode
        },
        LaneShape::of_model(dims, 1, 1),
    )
}

/// The on-demand model's resident bytes at `groups` (host features: no device front end).
fn resident(model: &(Dims, usize), groups: usize, capture: Capture) -> Result<u64, DeviceError> {
    let (decode, detect) = lanes(model, capture);
    let decode = ot_whisper::residency::with_groups(&decode, groups);
    resident_bytes(&model.0, (&decode, &detect), false, HOST_FEATURES_BATCH)
}

fn fit(
    model: &(Dims, usize),
    room: u64,
    capture: Capture,
) -> Result<Option<(LaneShape, u64)>, DeviceError> {
    let (decode, detect) = lanes(model, capture);
    fit_lane(
        &model.0,
        (&decode, &detect),
        false,
        HOST_FEATURES_BATCH,
        room,
    )
}

/// The groups `model` is loaded with in `room`, held to the rule: its lease fits, and one more
/// group would not.
fn fitted_groups(model: &(Dims, usize), room: u64, capture: Capture) -> Result<usize, DeviceError> {
    let (shape, bytes) = fit(model, room, capture)?
        .ok_or_else(|| DeviceError::Shape(format!("no lane fits in {room} bytes")))?;
    assert_eq!(
        bytes,
        resident(model, shape.groups, capture)?,
        "the lease is the lane's own"
    );
    assert!(bytes <= room, "{bytes} bytes leased in {room}");
    assert_eq!(
        shape.captures_decode(),
        capture,
        "only AlignAtt keeps capture rows"
    );
    assert!(shape.aligns(), "every group aligns");
    if shape.groups < 8 {
        assert!(
            resident(model, shape.groups + 1, capture)? > room,
            "a larger lane fits"
        );
    }
    Ok(shape.groups)
}

#[test]
fn the_measured_refusals_are_the_slot_lane_of_eight_groups() -> Result<(), DeviceError> {
    // M4's logged refusals (9,304,453,120 and 9,918,331,996 bytes), plus what the lanes gained
    // since: the packed-record scratch (GS-W2) and the unfused attention's one-head scratch
    // (GS-W6, 13.5 MB per encoder, counted on every card), in the decode and detection lanes;
    // and the one-pass alignment's buffers (plan W1, `cuda::pass`: a pass cache of 448 rows per
    // decoder layer, its capture and row state; the lane-wide `tprob` gone), 89.2 MB for
    // large-v3's 6 alignment heads and 106.7 MB for large-v2's 23. Less the decode capture's
    // unread rows: one capture row per group (8), not every lane row up to the last group's
    // first (7 x 5 + 1 = 36), so 28 rows of 448 positions x 1,504 pitch x 2 B per head fewer:
    // 377,323,520 B at large-v3's 10 heads (9,420,723,640 before), 867,844,096 B at large-v2's
    // 23 (10,052,121,108 before).
    assert_eq!(resident(&large_v3(), 8, ALIGNATT)?, 9_043_400_120);
    assert_eq!(resident(&large_v2(), 8, ALIGNATT)?, 9_184_277_012);
    Ok(())
}

#[test]
fn the_large_models_are_loaded_with_fewer_groups_on_a_12_gb_card() -> Result<(), DeviceError> {
    assert_eq!(fitted_groups(&large_v3(), ROOM_3080TI, ALIGNATT)?, 4);
    assert_eq!(fitted_groups(&large_v2(), ROOM_3080TI, ALIGNATT)?, 4);
    assert_eq!(fitted_groups(&large_v1(), ROOM_3080TI, ALIGNATT)?, 4);
    Ok(())
}

#[test]
fn medium_and_turbo_keep_the_slot_lane_where_it_fits() -> Result<(), DeviceError> {
    assert_eq!(fitted_groups(&medium(), ROOM_3080TI, ALIGNATT)?, 8);
    assert_eq!(fitted_groups(&turbo(), ROOM_3080TI, ALIGNATT)?, 8);
    Ok(())
}

#[test]
fn a_lane_of_one_group_is_the_least_and_less_room_refuses() -> Result<(), DeviceError> {
    let one = resident(&large_v3(), 1, ALIGNATT)?;
    assert_eq!(fitted_groups(&large_v3(), one, ALIGNATT)?, 1);
    assert!(fit(&large_v3(), one - 1, ALIGNATT)?.is_none());
    Ok(())
}

/// The capture rows of a lane of eight groups of five, FP16: 8 rows (one per group, its first
/// row's decode) of 448 positions, `heads` heads and 1,504 pitch; a lane without them allocates
/// no capture buffer.
fn capture_rows_bytes(heads: usize) -> u64 {
    (8 * 448 * heads * 1504 * 2) as u64
}

#[test]
fn a_lane_without_alignatt_leases_less_by_exactly_its_capture_rows() -> Result<(), DeviceError> {
    for model in [large_v3(), large_v2(), large_v1(), medium(), turbo()] {
        assert_eq!(
            resident(&model, 8, ALIGNATT)? - resident(&model, 8, BATCH_ONLY)?,
            capture_rows_bytes(model.1),
        );
    }
    Ok(())
}

#[test]
fn the_fit_table_on_a_12_gb_card_without_alignatt() -> Result<(), DeviceError> {
    assert_eq!(fitted_groups(&large_v3(), ROOM_3080TI, BATCH_ONLY)?, 4);
    assert_eq!(fitted_groups(&large_v2(), ROOM_3080TI, BATCH_ONLY)?, 4);
    assert_eq!(fitted_groups(&large_v1(), ROOM_3080TI, BATCH_ONLY)?, 4);
    assert_eq!(fitted_groups(&medium(), ROOM_3080TI, BATCH_ONLY)?, 8);
    assert_eq!(fitted_groups(&turbo(), ROOM_3080TI, BATCH_ONLY)?, 8);
    Ok(())
}
