//! The `nhead` references against `torch.sigmoid` and `torch.softmax`.

use ot_nn::reference::head::{sigmoid, softmax};

use crate::check_f32;
use crate::fixtures::{case, f32s, int};

#[test]
fn sigmoid_matches_pytorch() {
    check_f32(
        "nhead_sigmoid",
        "sigmoid",
        &sigmoid(&f32s("sigmoid.x")),
        &f32s("sigmoid.out"),
    );
}

#[test]
fn softmax_matches_pytorch_at_two_and_fifty_logits() {
    for name in ["softmax_2", "softmax_50"] {
        let n = int(&case(name), "n");
        let got = softmax(&f32s(&format!("{name}.x")), n);
        check_f32("nhead_softmax", name, &got, &f32s(&format!("{name}.out")));
    }
}
