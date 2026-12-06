//! The `nconv` references against `F.unfold`, `F.conv1d`, `nn.GroupNorm` and the grouped
//! `F.conv1d` of wav2vec2's positional embedding.

use ot_nn::reference::conv::{
    ChannelNorm, Conv1d, GroupedConv, grouped, grouped_scale, groupnorm_time, im2col1d,
};
use ot_nn::reference::scale;
use ot_whisper::parity::{Scale, compare_f32};
use ot_whisper::reference::ops::linear;

use crate::check_f16;
use crate::fixtures::{case, f32s, int};

/// A PyTorch `[out, c_in, k]` convolution weight in the tap-major order of the im2col operand,
/// `[out, k · c_in]` (`ot_whisper::layout::conv_tap_major` is the same for `k = 3`).
fn tap_major(weight: &[f32], outputs: usize, inputs: usize, k: usize) -> Vec<f32> {
    let mut out = vec![0.0; weight.len()];
    for o in 0..outputs {
        for c in 0..inputs {
            for j in 0..k {
                out[(o * k + j) * inputs + c] = weight[(o * inputs + c) * k + j];
            }
        }
    }
    out
}

fn im2col(name: &str) {
    let params = case(name);
    let shape = Conv1d {
        batch: int(&params, "batch"),
        c_in: int(&params, "c_in"),
        frames_in: int(&params, "frames_in"),
        k: int(&params, "k"),
        stride: int(&params, "stride"),
        pad: int(&params, "pad"),
    };
    assert_eq!(
        shape.frames_out(),
        int(&params, "frames_out"),
        "nn.Conv1d's length"
    );
    let x = f32s(&format!("{name}.x"));
    let cols = im2col1d(&x, shape);
    // A copy of FP16 values: judged bit for bit in FP16 (class `exact`).
    check_f16(
        "nconv_im2col1d",
        name,
        &cols,
        &f32s(&format!("{name}.cols")),
        Scale::Plain,
    );
    // The operand times the tap-major weight is the convolution.
    let c_out = int(&params, "c_out");
    let weight = tap_major(&f32s(&format!("{name}.weight")), c_out, shape.c_in, shape.k);
    let conv = linear(&cols, shape.k * shape.c_in, &weight, None);
    let agreement = compare_f32(&conv, &f32s(&format!("{name}.conv"))).unwrap();
    assert!(agreement.rel_l2 < 1e-6, "{name} conv: {agreement:?}");
}

#[test]
fn im2col_of_wav2vec2_conv0_matches_unfold_and_conv1d() {
    im2col("im2col_conv0");
}

#[test]
fn padded_strided_im2col_matches_unfold_and_conv1d() {
    im2col("im2col_k3s2");
}

#[test]
fn channel_group_norm_matches_pytorch() {
    let params = case("groupnorm");
    let shape = ChannelNorm {
        batch: int(&params, "batch"),
        channels: int(&params, "channels"),
        frames: int(&params, "frames"),
        eps: params["eps"].as_f64().unwrap() as f32,
    };
    let (x, w, b) = (
        f32s("groupnorm.x"),
        f32s("groupnorm.w"),
        f32s("groupnorm.b"),
    );
    let element_scale = scale::groupnorm_time(&x, &w, &b, shape);
    check_f16(
        "nconv_groupnorm_time",
        "groupnorm",
        &groupnorm_time(&x, &w, &b, shape),
        &f32s("groupnorm.out"),
        Scale::PerElement(&element_scale),
    );
}

#[test]
fn grouped_positional_conv_matches_pytorch() {
    let params = case("grouped");
    let shape = GroupedConv {
        batch: int(&params, "batch"),
        channels: int(&params, "channels"),
        groups: int(&params, "groups"),
        frames_in: int(&params, "frames_in"),
        k: int(&params, "k"),
        pad: int(&params, "pad"),
    };
    assert_eq!(
        shape.frames_out(),
        int(&params, "frames_out"),
        "the dropped last frame"
    );
    let (x, w, b) = (f32s("grouped.x"), f32s("grouped.w"), f32s("grouped.b"));
    let element_scale = grouped_scale(&x, &w, &b, shape);
    check_f16(
        "nconv_grouped",
        "grouped",
        &grouped(&x, &w, &b, shape),
        &f32s("grouped.out"),
        Scale::PerElement(&element_scale),
    );
}
