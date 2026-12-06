//! The `npool` references against sentence-transformers' mean pooling, `torch.tanh` and
//! `F.normalize`.

use ot_nn::reference::pool::{cls_tanh, l2norm, mean};
use ot_whisper::parity::Scale;

use crate::fixtures::{case, f32s, int, lens};
use crate::{check_f16, check_f32};

#[test]
fn masked_mean_matches_sentence_transformers() {
    let params = case("pool_mean");
    let got = mean(
        &f32s("pool_mean.x"),
        &lens(&params),
        int(&params, "seq"),
        int(&params, "d"),
    );
    check_f32("npool_mean", "pool_mean", &got, &f32s("pool_mean.out"));
}

#[test]
fn pooler_tanh_matches_pytorch() {
    let got = cls_tanh(&f32s("tanh.x"));
    check_f16(
        "npool_cls_tanh",
        "tanh",
        &got,
        &f32s("tanh.out"),
        Scale::Plain,
    );
}

#[test]
fn l2_normalisation_matches_f_normalize_including_a_zero_row() {
    let params = case("l2norm");
    let got = l2norm(&f32s("l2norm.x"), int(&params, "d"));
    check_f32("npool_l2norm", "l2norm", &got, &f32s("l2norm.out"));
}
