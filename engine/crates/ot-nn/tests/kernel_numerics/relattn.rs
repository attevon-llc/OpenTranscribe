//! The relative-position entries' arithmetic against their references, and the planted defects
//! of lane RF-K1's brief: MPNet's bucket sign flipped (keys after the query read the buckets of
//! keys before it).

use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::relbias::{self, BUCKETS};
use ot_whisper::parity::Scale;

use crate::attn::tiled;
use crate::{compare_halves, fails_by_margin, passes, values};

#[test]
fn mpnet_bias_passes_and_a_flipped_bucket_sign_fails() {
    let kernel = "nattn_flash_relbias_h64";
    let shape = LenAttention {
        batch: 2,
        seq: 150,
        d: 128,
        head_dim: 64,
        scale: LenAttention::default_scale(64),
    };
    let qkv = values(shape.batch * shape.seq * 3 * shape.d, 11, 3.0, 0.0);
    let table = values(2 * BUCKETS, 12, 2.0, 0.0);
    let lens = [150, 97];
    let want = relbias::attention(&qkv, &lens, &table, shape);
    let bias = |flip: bool| {
        let table = &table;
        move |head: usize, query: usize, key: usize| {
            let bucket = if flip {
                relbias::bucket(key, query)
            } else {
                relbias::bucket(query, key)
            };
            table[head * BUCKETS + bucket]
        }
    };
    passes(
        kernel,
        &compare_halves(&tiled(&qkv, &lens, shape, bias(false)), &want, Scale::Plain),
    );
    fails_by_margin(
        kernel,
        &compare_halves(&tiled(&qkv, &lens, shape, bias(true)), &want, Scale::Plain),
        "bucket sign flipped",
    );
}
