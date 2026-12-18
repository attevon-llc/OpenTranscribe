//! Kernel-leg cases of the reused Whisper areas, loaded through [`NnRuntime`]:
//! the launchers are `ot-whisper`'s, unchanged, at the parameters the encoders use, judged with
//! `ot-whisper`'s own tolerances.

use half::f16;
use ot_whisper::kernels::attn::EncoderAttention;
use ot_whisper::kernels::enc::{EncoderGlue, Norm};
use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile, compare_f16};
use ot_whisper::reference::attn::{EncAttention, plain};
use ot_whisper::reference::enc::round_f16;
use ot_whisper::reference::ops::layer_norm_eps;
use ot_whisper::reference::scale::layernorm_eps;

use crate::kernels::NnRuntime;

/// BERT's `layer_norm_eps`.
const BERT_EPS: f32 = 1e-12;

/// `wenc_layernorm` at BERT's epsilon and width (`[96, 768]`, rows around 0 and around 3), and
/// `wattn_enc_flash_f16` at wav2vec2-base's width over one 20 s clip's 999 frames, both loaded
/// through the `nn` runtime.
///
/// # Errors
///
/// A device error, including an sm_75 device, where `wattn` does not load.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let mut rows = Vec::new();
    let glue = EncoderGlue::load(runtime)?;
    let d = 768;
    let (w, b) = (fp16_values(d, 41, 0.3, 1.0), fp16_values(d, 42, 0.2, 0.0));
    let (w_dev, b_dev) = (upload(stream, &w)?, upload(stream, &b)?);
    let (w_view, b_view) = (w_dev.as_view(), b_dev.as_view());
    let norm = Norm {
        w: &w_view,
        b: &b_view,
        eps: BERT_EPS,
    };
    for (seed, offset) in [(43, 0.0), (44, 3.0)] {
        let x = fp16_values(96 * d, seed, 2.0, offset);
        let x_dev = upload(stream, &x)?;
        let mut out = stream.alloc_zeros::<u16>(x.len())?;
        glue.layernorm(stream, &x_dev.as_view(), norm, &mut out.as_view_mut())?;
        let want: Vec<f32> = layer_norm_eps(&x, d, &w, &b, f64::from(BERT_EPS))
            .into_iter()
            .map(round_f16)
            .collect();
        let scale = layernorm_eps(&x, d, &w, &b, f64::from(BERT_EPS));
        let got: Vec<f16> = stream
            .clone_dtoh(&out)?
            .into_iter()
            .map(f16::from_bits)
            .collect();
        let want: Vec<f16> = want.into_iter().map(f16::from_f32).collect();
        rows.push(judge(
            "wenc_layernorm",
            format!("nn runtime, [96, 768], eps 1e-12, offset {offset}"),
            compare_f16(&got, &want, Scale::PerElement(&scale))?,
            tolerances,
        )?);
    }
    let shape = EncAttention {
        batch: 1,
        frames: 999,
        d,
    };
    let attention = EncoderAttention::load(runtime, 4)?;
    let qkv = fp16_values(shape.frames * 3 * d, 45, 3.0, 0.0);
    let qkv_dev = upload(stream, &qkv)?;
    let mut out = stream.alloc_zeros::<u16>(shape.frames * d)?;
    attention.launch(stream, &qkv_dev.as_view(), &mut out.as_view_mut(), shape)?;
    rows.push(judge_f16(
        "wattn_enc_flash_f16",
        "nn runtime, wav2vec2-base [999, 768], 4 warps".to_owned(),
        (&stream.clone_dtoh(&out)?, &plain(&qkv, shape)),
        Scale::Plain,
        tolerances,
    )?);
    Ok(rows)
}
