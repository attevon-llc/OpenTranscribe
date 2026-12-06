//! `nembed_ln`'s reference against `BertEmbeddings`-style PyTorch sums and `F.layer_norm`.

use ot_nn::reference::embed::{EmbedInputs, EmbedShape, embed_ln};
use ot_nn::reference::scale;
use ot_whisper::parity::Scale;

use crate::check_f16;
use crate::fixtures::{case, f32s, has, i32s, int, lens};

fn check(name: &str) {
    let params = case(name);
    let (batch, seq, d) = (
        int(&params, "batch"),
        int(&params, "seq"),
        int(&params, "d"),
    );
    let lens = lens(&params);
    let tensor = |t: &str| format!("{name}.{t}");
    let (ids, word, w, b) = (
        i32s(&tensor("ids")),
        f32s(&tensor("word")),
        f32s(&tensor("w")),
        f32s(&tensor("b")),
    );
    let pos = has(&tensor("pos")).then(|| f32s(&tensor("pos")));
    let types = has(&tensor("types")).then(|| f32s(&tensor("types")));
    let type_ids = has(&tensor("type_ids")).then(|| i32s(&tensor("type_ids")));
    let shape = EmbedShape {
        batch,
        seq,
        d,
        pos_offset: params["pos_offset"]
            .as_i64()
            .map_or(0, |v| i32::try_from(v).unwrap()),
        pad_position: params["pad_position"]
            .as_i64()
            .map(|v| i32::try_from(v).unwrap()),
        eps: params["eps"].as_f64().unwrap() as f32,
        mask_padded: params["mask_padded"].as_bool().unwrap(),
    };
    let inputs = EmbedInputs {
        ids: &ids,
        lens: &lens,
        type_ids: type_ids.as_deref(),
        word: &word,
        pos: pos.as_deref(),
        types: types.as_deref(),
        w: &w,
        b: &b,
    };
    let element_scale = scale::embed_ln(&inputs, shape);
    check_f16(
        "nembed_ln",
        name,
        &embed_ln(&inputs, shape),
        &f32s(&tensor("out")),
        Scale::PerElement(&element_scale),
    );
}

#[test]
fn bert_embeddings_match_pytorch() {
    check("embed_bert");
}

#[test]
fn xlm_roberta_positions_match_pytorch() {
    check("embed_roberta");
}

#[test]
fn deberta_v2_masked_embeddings_match_pytorch() {
    check("embed_deberta");
}
