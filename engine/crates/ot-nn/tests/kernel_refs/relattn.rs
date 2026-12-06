//! The relative-position attention references against `transformers` itself: each layer of a
//! tiny MPNet (`nattn_flash_relbias_h64`), and the bucket function against
//! `relative_position_bucket` for every distance in the dumped range.

use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::relbias;
use ot_whisper::parity::Scale;

use crate::check_f16;
use crate::fixtures::{case, f32s, i32s, int, lens};

/// `(first relative position, the bucket of each)` of a dumped bucket table.
fn buckets(name: &str) -> (i64, Vec<i32>) {
    let first = case(name)["first"].as_i64().unwrap();
    (first, i32s(&format!("{name}.bucket")))
}

#[test]
fn mpnet_buckets_match_relative_position_bucket() {
    let (first, torch) = buckets("mpnet_buckets");
    for (offset, want) in torch.iter().enumerate() {
        // `relative_position_bucket` takes `key - query`.
        let rel = first + offset as i64;
        let (query, key) = if rel >= 0 {
            (0, rel as usize)
        } else {
            ((-rel) as usize, 0)
        };
        assert_eq!(
            relbias::bucket(query, key),
            *want as usize,
            "key - query = {rel}"
        );
    }
}

#[test]
fn mpnet_layers_match_mpnet_self_attention() {
    for name in ["mpnet_l0", "mpnet_l1"] {
        let params = case(name);
        let head_dim = int(&params, "head_dim");
        let shape = LenAttention {
            batch: int(&params, "batch"),
            seq: int(&params, "seq"),
            d: int(&params, "d"),
            head_dim,
            scale: LenAttention::default_scale(head_dim),
        };
        let got = relbias::attention(
            &f32s(&format!("{name}.qkv")),
            &lens(&params),
            &f32s(&format!("{name}.table")),
            shape,
        );
        check_f16(
            "nattn_flash_relbias_h64",
            name,
            &got,
            &f32s(&format!("{name}.out")),
            Scale::Plain,
        );
    }
}
