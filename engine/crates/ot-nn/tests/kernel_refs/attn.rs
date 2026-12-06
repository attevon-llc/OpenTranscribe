//! `nattn_flash_lens_*`'s reference against `F.scaled_dot_product_attention` with a key mask.

use ot_nn::reference::attn::{LenAttention, masked};
use ot_whisper::parity::Scale;

use crate::check_f16;
use crate::fixtures::{case, f32s, int, lens};

fn check(name: &str, kernel: &str) {
    let params = case(name);
    let head_dim = int(&params, "head_dim");
    let shape = LenAttention {
        batch: int(&params, "batch"),
        seq: int(&params, "seq"),
        d: int(&params, "d"),
        head_dim,
        scale: LenAttention::default_scale(head_dim),
    };
    let got = masked(&f32s(&format!("{name}.qkv")), &lens(&params), shape);
    check_f16(
        kernel,
        name,
        &got,
        &f32s(&format!("{name}.out")),
        Scale::Plain,
    );
}

#[test]
fn width_64_matches_sdpa_with_a_key_mask() {
    check("attn_h64", "nattn_flash_lens_h64");
}

#[test]
fn width_32_matches_sdpa_with_a_key_mask() {
    check("attn_h32", "nattn_flash_lens_h32");
}
