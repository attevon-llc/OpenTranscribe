//! The Whisper encoder on the device, and the cross K/V packing that ends it.
//!
//! One pass over `B` windows, in the order of the host reference
//! ([`crate::reference::model::HostModel::encode`]), with the kernels' FP16 rounding points:
//! `wenc_im2col1`, conv1, GELU, `wenc_im2col2`, conv2, GELU, `wenc_add_pos`; per layer
//! the fused QKV, `wattn_enc_flash_f16` (on the sm_75 tier, which lacks it, the unfused
//! attention of [`super::unfused`]), the output projection, `wenc_add_layernorm` into the MLP
//! norm, fc1, GELU, fc2, and `wenc_add_layernorm` into the next layer's norm (the last one is the
//! encoder's final norm). Each decoder layer's fused cross K/V product of the output is then
//! packed into the windows' slots by `wenc_xkv_pack`. On an INT8 export the layer products (QKV,
//! output, fc1, fc2) are W8A8 (`DeviceModel::linear_w8a8` of the `int8` feature);
//! the convolutions and the cross K/V stay FP16.
//!
//! The scratch is four buffers reused across the pass (mimizuku `model.rs:545-625` keeps the same
//! few): `wide` holds im2col operands, the QKV and the MLP's hidden layer, `mid` conv1's output,
//! the attention output and each cross K/V product, `x` the residual stream and `dx` the branch.
//! The pass runs eagerly; its launches are long, so a graph would save little (a turbo window
//! takes about 70 ms), and layer segments are a later step.

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};
use cudakit::{PtxTier, element_count};

use super::DeviceError;
use super::gemm::Layer;
use super::input::DeviceInput;
use super::model::{DeviceModel, norm};
use super::rows::Site;
use super::staging::{Staging, Way};
use super::unfused::{Planner, UnfusedAttention};
use crate::input::{InputRun, PcmWindow, WindowSource, runs};
use crate::kernels::WhisperRuntime;
use crate::kernels::attn::EncoderAttention;
use crate::kernels::enc::{Im2col, Positions, XkvPack};
use crate::layout::{self, part};
use crate::manifest::Dims;
use crate::observe::{Direction, Memory, TransferKind};
use crate::reference::attn::EncAttention;
use crate::xkv::XkvLayout;

/// Warps per block of the fused attention (mimizuku's 4: 46,080 bytes of shared memory).
const ATTN_WARPS: usize = 4;

/// Windows an INT8 product of the encoder takes at once: a batch runs in chunks of whole
/// windows, so the INT32 sums need a quarter of a gigabyte less than a whole batch of eight
/// (fc1: 8 · 1,500 · 5,120 · 4 bytes). Rows are independent in a W8A8 product, so the chunks
/// change no bit of the output.
#[cfg(any(test, feature = "int8"))]
pub(crate) const INT8_CHUNK_WINDOWS: usize = 4;

/// Element counts `[q, sx, acc]` of the INT8 scratch of an encoder of `batch` windows: the INT8
/// activations of the widest input, a scale per row, the INT32 sums of the widest output, for
/// [`INT8_CHUNK_WINDOWS`] windows at most.
///
/// It is not in the lane's footprint (`cuda::footprint`), which counts the weights as FP16: an
/// INT8 export's weights are smaller than that by more than the scratch of two encoders (the
/// decode and the detection lane), which `the_int8_scratch_fits_inside_what_int8_weights_save`
/// keeps true.
///
/// # Errors
///
/// cudakit's `DimensionOverflow` when a size overflows.
#[cfg(any(test, feature = "int8"))]
pub(crate) fn int8_scratch_lens(dims: &Dims, batch: usize) -> Result<[usize; 3], cudakit::Error> {
    let rows = batch.clamp(1, INT8_CHUNK_WINDOWS) * dims.max_source_positions;
    let (d, ffn) = (dims.d_model, dims.encoder_ffn_dim);
    Ok([
        element_count("encoder int8 activations", &[rows, d.max(ffn)])?,
        rows,
        element_count("encoder int8 sums", &[rows, (3 * d).max(ffn)])?,
    ])
}

/// The INT8 scratch an encoder holds: `Some` on a model with INT8 weights.
#[cfg(feature = "int8")]
type Int8Buffers = Option<super::gemm::Int8Scratch>;
/// Without the `int8` feature an encoder holds none (an INT8 export does not load).
#[cfg(not(feature = "int8"))]
type Int8Buffers = ();

/// Element counts of the encoder scratch for `batch` windows: `[mel, wide, mid, x]` (`dx` is
/// the size of `x`).
///
/// # Errors
///
/// cudakit's `DimensionOverflow` when a size overflows.
pub(crate) fn scratch_lens(dims: &Dims, batch: usize) -> Result<[usize; 4], cudakit::Error> {
    let (d, frames, positions) = (dims.d_model, dims.input_frames(), dims.max_source_positions);
    let n_mels = dims.num_mel_bins;
    let ffn = dims.encoder_ffn_dim;
    let wide = [
        element_count("encoder im2col1", &[batch, frames, 3 * n_mels])?,
        element_count("encoder im2col2", &[batch, positions, 3 * d])?,
        element_count("encoder mlp", &[batch, positions, ffn])?,
    ];
    let mid = [
        element_count("encoder conv1", &[batch, frames, d])?,
        element_count("encoder cross kv", &[batch, positions, 2 * d])?,
    ];
    Ok([
        element_count("encoder mel", &[batch, n_mels, frames])?,
        wide.into_iter().max().unwrap_or(0),
        mid.into_iter().max().unwrap_or(0),
        element_count("encoder x", &[batch, positions, d])?,
    ])
}

/// The cross K/V slots of a lane (`xkv`), FP16 in [`XkvLayout`].
#[derive(Debug)]
pub struct CrossSlots {
    /// Their geometry.
    pub layout: XkvLayout,
    /// The slots.
    pub kv: CudaSlice<u16>,
}

impl CrossSlots {
    /// Zeroed slots of `layout`.
    ///
    /// # Errors
    ///
    /// The driver's error when the allocation fails.
    pub fn new(runtime: &WhisperRuntime, layout: XkvLayout) -> Result<Self, DeviceError> {
        let len = element_count("xkv slots", &[layout.slots, layout.slot_elements()])?;
        Ok(Self {
            layout,
            kv: runtime.stream().alloc_zeros(len)?,
        })
    }
}

/// The encoder attention a device runs.
#[derive(Debug)]
enum Attention {
    /// `wattn_enc_flash_f16`: sm_80 and newer.
    Fused(EncoderAttention),
    /// cuBLASLt products around a row softmax: the sm_75 tier.
    Unfused(UnfusedAttention),
}

impl Attention {
    /// The fused kernel where the runtime's tier has it, else the unfused route.
    fn load(model: &DeviceModel<'_>) -> Result<Self, DeviceError> {
        let runtime = model.runtime();
        if runtime.ptx_tier() >= PtxTier::Sm80 {
            Ok(Self::Fused(EncoderAttention::load(runtime, ATTN_WARPS)?))
        } else {
            let frames = model.dims().max_source_positions;
            Ok(Self::Unfused(UnfusedAttention::new(
                runtime.stream(),
                frames,
            )?))
        }
    }
}

/// The device encoder of one model for batches of up to `max_batch` windows.
#[derive(Debug)]
pub struct DeviceEncoder {
    attn: Attention,
    max_batch: usize,
    mel: CudaSlice<u16>,
    wide: CudaSlice<u16>,
    mid: CudaSlice<u16>,
    x: CudaSlice<u16>,
    dx: CudaSlice<u16>,
    slots: CudaSlice<i32>,
    front: Option<DeviceInput>,
    int8: Int8Buffers,
    /// Page-locked, write-combined: host features of a batch, FP16 bits.
    mel_up: Staging<u16>,
    /// Page-locked, write-combined: a batch's slot ids.
    slots_up: Staging<i32>,
}

/// One layer's `(weight, bias)` of encoder layer `layer`.
fn enc_layer<'m>(
    model: &'m DeviceModel<'_>,
    layer: usize,
    name: &str,
) -> Result<(CudaView<'m, u16>, CudaView<'m, u16>), DeviceError> {
    let w = model.weights();
    Ok((
        w.enc(layer, &format!("{name}.w"))?,
        w.enc(layer, &format!("{name}.b"))?,
    ))
}

/// A [`Layer`] with a bias.
fn biased<'a>(pair: &'a (CudaView<'a, u16>, CudaView<'a, u16>)) -> Layer<'a> {
    Layer {
        w: &pair.0,
        b: Some(&pair.1),
    }
}

/// Encoder layer `layer`'s product `name` (`qkv`, `out`, `fc1`, `fc2`) of `x` into `y` over
/// `rows` rows: W8A8 in chunks of whole windows when the model stores the weight as INT8, the
/// FP16 product otherwise.
#[cfg_attr(
    not(feature = "int8"),
    expect(
        unused_variables,
        reason = "the INT8 scratch and window length are read only by the int8 feature's path"
    )
)]
fn product(
    model: &DeviceModel<'_>,
    int8: &mut Int8Buffers,
    (rows, positions): (usize, usize),
    (layer, name): (usize, &str),
    (x, y): (&CudaView<'_, u16>, &mut CudaViewMut<'_, u16>),
) -> Result<(), DeviceError> {
    #[cfg(feature = "int8")]
    if let Some(w) = model
        .weights()
        .int8(&layout::enc(layer, &format!("{name}.w")))
    {
        let scratch = int8
            .as_mut()
            .ok_or_else(|| DeviceError::Shape("an INT8 weight without INT8 scratch".into()))?;
        let b = model.weights().enc(layer, &format!("{name}.b"))?;
        let (inputs, outputs) = (x.len() / rows.max(1), y.len() / rows.max(1));
        let chunk = (scratch.rows() / positions).max(1) * positions;
        let (q, sw) = (w.q.as_view(), w.scale.as_view());
        let int8_layer = super::gemm::Int8Layer {
            w: &q,
            sw: &sw,
            b: &b,
        };
        let mut start = 0;
        while start < rows {
            let n = chunk.min(rows - start);
            let xs = x.slice(start * inputs..(start + n) * inputs);
            let mut ys = y.slice_mut(start * outputs..(start + n) * outputs);
            model.linear_w8a8((Site::Encoder, n), (&xs, &mut ys), int8_layer, scratch)?;
            start += n;
        }
        return Ok(());
    }
    let pair = enc_layer(model, layer, name)?;
    model.linear((Site::Encoder, rows), x, biased(&pair), y)
}

impl DeviceEncoder {
    /// Loads the attention kernel and allocates the scratch of `max_batch` windows of `model`.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not built for this device or an allocation fails.
    pub fn new(model: &DeviceModel<'_>, max_batch: usize) -> Result<Self, DeviceError> {
        let runtime = model.runtime();
        let stream = runtime.stream();
        let max_batch = max_batch.max(1);
        let [mel, wide, mid, x] = scratch_lens(&model.dims(), max_batch)?;
        #[cfg(feature = "int8")]
        let int8 = if model.weights().has_int8() {
            let dims = model.dims();
            let [q, rows, acc] = int8_scratch_lens(&dims, max_batch)?;
            Some(super::gemm::Int8Scratch::new(
                stream,
                rows,
                q / rows,
                acc / rows,
            )?)
        } else {
            None
        };
        #[cfg(not(feature = "int8"))]
        let int8 = ();
        Ok(Self {
            attn: Attention::load(model)?,
            max_batch,
            mel: stream.alloc_zeros(mel)?,
            wide: stream.alloc_zeros(wide)?,
            mid: stream.alloc_zeros(mid)?,
            x: stream.alloc_zeros(x)?,
            dx: stream.alloc_zeros(x)?,
            slots: stream.alloc_zeros(max_batch)?,
            front: None,
            int8,
            mel_up: Staging::new(stream, mel, Way::Upload)?,
            slots_up: Staging::new(stream, max_batch, Way::Upload)?,
        })
    }

    /// Adds the device front end, so windows of device PCM can be encoded.
    ///
    /// # Errors
    ///
    /// As [`DeviceInput::new`].
    pub fn with_device_input(&mut self, model: &DeviceModel<'_>) -> Result<(), DeviceError> {
        self.front = Some(DeviceInput::new(model, self.max_batch)?);
        Ok(())
    }

    /// Windows one pass takes at most.
    #[must_use]
    pub(crate) fn max_batch(&self) -> usize {
        self.max_batch
    }

    /// Encodes `inputs` and packs window `i`'s cross K/V into slot `slots[i]` of `xkv`. Host
    /// features (`[n_mels][frames]` FP32, mel-major) are converted and uploaded; device PCM goes
    /// through the device front end ([`Self::with_device_input`]), and no feature crosses
    /// PCIe.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for more windows than the scratch holds, features of the wrong
    /// size, a slot outside `xkv`, or device PCM without a front end; cudakit's error when a
    /// launch fails.
    pub fn encode(
        &mut self,
        model: &DeviceModel<'_>,
        inputs: &[&WindowSource],
        slots: &[usize],
        xkv: &mut CrossSlots,
    ) -> Result<(), DeviceError> {
        let dims = model.dims();
        let batch = inputs.len();
        if batch == 0 {
            return Ok(());
        }
        let per_window = dims.num_mel_bins * dims.input_frames();
        if batch > self.max_batch
            || slots.len() != batch
            || slots.iter().any(|s| *s >= xkv.layout.slots)
        {
            return Err(DeviceError::Shape(format!(
                "{batch} windows into slots {slots:?} of {} (at most {} windows)",
                xkv.layout.slots, self.max_batch
            )));
        }
        let stream = model.runtime().stream();
        // Every window of host features is written into the staging first, at its place in the
        // batch, so the uploads of several host runs wait on one earlier copy at most.
        let staged = self.mel_up.write()?;
        for (i, input) in inputs.iter().enumerate() {
            let WindowSource::Features(f) = input else {
                continue;
            };
            if f.len() != per_window {
                return Err(DeviceError::Shape(format!(
                    "{} features for a window of {per_window}",
                    f.len()
                )));
            }
            let at = &mut staged[i * per_window..(i + 1) * per_window];
            for (o, v) in at.iter_mut().zip(f.iter()) {
                *o = half::f16::from_f32(*v).to_bits();
            }
        }
        for run in runs(inputs) {
            match run {
                InputRun::Host(r) => {
                    let span = r.start * per_window..r.end * per_window;
                    let bytes = (span.len() * 2) as u64;
                    self.mel_up
                        .upload(stream, span.start, &mut self.mel.slice_mut(span))?;
                    model.observer().transfer(
                        Direction::H2d,
                        TransferKind::Features,
                        bytes,
                        Memory::Pinned,
                    );
                }
                InputRun::Device(r) => {
                    let front = self.front.as_mut().ok_or_else(|| {
                        DeviceError::Shape(
                            "device PCM for a lane without a device front end".into(),
                        )
                    })?;
                    let windows: Vec<&PcmWindow> = inputs[r.clone()]
                        .iter()
                        .filter_map(|i| match i {
                            WindowSource::Pcm(w) => Some(w),
                            WindowSource::Features(_) => None,
                        })
                        .collect();
                    let mut out = self.mel.slice_mut(r.start * per_window..r.end * per_window);
                    front.features(model, &windows, &mut out)?;
                }
            }
        }
        let ids = self.slots_up.write()?;
        for (o, s) in ids.iter_mut().zip(slots) {
            *o = i32::try_from(*s).unwrap_or(-1);
        }
        self.slots_up
            .upload(stream, 0, &mut self.slots.slice_mut(..batch))?;
        model.observer().transfer(
            Direction::H2d,
            TransferKind::Control,
            (batch * 4) as u64,
            Memory::Pinned,
        );
        self.stem(model, batch)?;
        for layer in 0..dims.encoder_layers {
            self.block(model, batch, layer)?;
        }
        self.pack(model, batch, xkv)
    }

    /// The convolutions, GELUs and positions into `x`, then the first layer's norm into `dx`.
    fn stem(&mut self, model: &DeviceModel<'_>, batch: usize) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let (glue, gelu) = (model.glue(), model.gelu());
        let dims = model.dims();
        let (d, frames, positions) = (dims.d_model, dims.input_frames(), dims.max_source_positions);
        let n_mels = dims.num_mel_bins;
        let (rows1, rows) = (batch * frames, batch * positions);
        let mel = self.mel.slice(..batch * n_mels * frames);
        let mut col1 = self.wide.slice_mut(..rows1 * 3 * n_mels);
        let shape1 = Im2col {
            batch,
            channels: n_mels,
            frames,
        };
        glue.im2col1(stream, &mel, &mut col1, shape1)?;
        let mut h1 = self.mid.slice_mut(..rows1 * d);
        let conv1 = model.norm_tensors(layout::CONV1_W, layout::CONV1_B)?;
        model.linear(
            (Site::Encoder, rows1),
            &col1.as_view(),
            biased(&conv1),
            &mut h1,
        )?;
        gelu.launch(stream, &mut h1)?;
        let mut col2 = self.wide.slice_mut(..rows * 3 * d);
        let shape2 = Im2col {
            batch,
            channels: d,
            frames,
        };
        glue.im2col2(stream, &h1.as_view(), &mut col2, shape2)?;
        let mut x = self.x.slice_mut(..rows * d);
        let conv2 = model.norm_tensors(layout::CONV2_W, layout::CONV2_B)?;
        model.linear(
            (Site::Encoder, rows),
            &col2.as_view(),
            biased(&conv2),
            &mut x,
        )?;
        gelu.launch(stream, &mut x)?;
        let table = model.weights().get(layout::ENC_POS)?;
        let positions_table = Positions {
            table: &table,
            d,
            period: positions,
        };
        glue.add_pos(stream, &mut x, positions_table)?;
        let ln = enc_layer(model, 0, "attn_ln")?;
        let mut dx = self.dx.slice_mut(..rows * d);
        glue.layernorm(stream, &x.as_view(), norm(&ln), &mut dx)?;
        Ok(())
    }

    /// Encoder layer `layer`, with `dx` holding its attention norm on entry and the next norm on
    /// exit.
    fn block(
        &mut self,
        model: &DeviceModel<'_>,
        batch: usize,
        layer: usize,
    ) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let (glue, gelu) = (model.glue(), model.gelu());
        let dims = model.dims();
        let (d, positions) = (dims.d_model, dims.max_source_positions);
        let rows = batch * positions;
        let mut x = self.x.slice_mut(..rows * d);
        let mut dx = self.dx.slice_mut(..rows * d);

        let at = (rows, positions);
        let mut qkv = self.wide.slice_mut(..rows * 3 * d);
        product(
            model,
            &mut self.int8,
            at,
            (layer, "qkv"),
            (&dx.as_view(), &mut qkv),
        )?;
        let mut att = self.mid.slice_mut(..rows * d);
        let shape = EncAttention {
            batch,
            frames: positions,
            d,
        };
        match &mut self.attn {
            Attention::Fused(fused) => fused.launch(stream, &qkv.as_view(), &mut att, shape)?,
            Attention::Unfused(unfused) => {
                let plan = |spec| model.product_plan(Site::Attention, spec);
                let route = (model.runtime().gpu(), model.glue(), &plan as Planner<'_>);
                unfused.run(route, &qkv.as_view(), &mut att, shape)?;
            }
        }
        product(
            model,
            &mut self.int8,
            at,
            (layer, "out"),
            (&att.as_view(), &mut dx),
        )?;
        let ln = enc_layer(model, layer, "mlp_ln")?;
        glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;

        let mut hidden = self.wide.slice_mut(..rows * dims.encoder_ffn_dim);
        product(
            model,
            &mut self.int8,
            at,
            (layer, "fc1"),
            (&dx.as_view(), &mut hidden),
        )?;
        gelu.launch(stream, &mut hidden)?;
        product(
            model,
            &mut self.int8,
            at,
            (layer, "fc2"),
            (&hidden.as_view(), &mut dx),
        )?;
        let ln = if layer + 1 < dims.encoder_layers {
            enc_layer(model, layer + 1, "attn_ln")?
        } else {
            model.norm_tensors(layout::ENC_LN_W, layout::ENC_LN_B)?
        };
        glue.add_layernorm(stream, &mut x, &mut dx, norm(&ln))?;
        Ok(())
    }

    /// Each decoder layer's cross K/V of the encoder output (`dx`) into the windows' slots.
    fn pack(
        &mut self,
        model: &DeviceModel<'_>,
        batch: usize,
        xkv: &mut CrossSlots,
    ) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let dims = model.dims();
        let (d, positions) = (dims.d_model, dims.max_source_positions);
        let rows = batch * positions;
        let out = self.dx.slice(..rows * d);
        let slots = self.slots.slice(..batch);
        let layout = xkv.layout;
        let mut slots_kv = xkv.kv.as_view_mut();
        for layer in 0..dims.decoder_layers {
            let kv_w = (
                model.weights().dec(layer, part::XKV_W)?,
                model.weights().dec(layer, part::XKV_B)?,
            );
            let mut kv = self.mid.slice_mut(..rows * 2 * d);
            model.linear((Site::Encoder, rows), &out, biased(&kv_w), &mut kv)?;
            let pack = XkvPack {
                slots: &slots,
                layout,
                layer,
            };
            model
                .glue()
                .xkv_pack(stream, &kv.as_view(), &mut slots_kv, pack)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::{int8_scratch_lens, scratch_lens};
    use crate::layout;
    use crate::manifest::Dims;

    #[test]
    fn the_int8_scratch_fits_inside_what_int8_weights_save() {
        let turbo = turbo();
        let [q, sx, acc] = int8_scratch_lens(&turbo, 8).unwrap();
        // Four windows of fc2's input, scales, and fc1's INT32 sums.
        assert_eq!((q, sx, acc), (6000 * 5120, 6000, 6000 * 5120));
        let scratch = q + 4 * sx + 4 * acc;
        let int8_weights: usize = layout::tensor_shapes(&turbo)
            .into_iter()
            .filter(|(name, _)| layout::int8_products(&turbo).contains(name))
            .map(|(_, shape)| shape.iter().product::<usize>())
            .sum();
        // FP16 counts 2 bytes a weight, INT8 stores 1 plus a 4-byte scale per output row.
        let saved = int8_weights - 4 * 32 * (3 * 1280 + 1280 + 5120 + 1280);
        assert!(2 * scratch < saved, "{scratch} x 2 >= {saved}");
    }

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: 1280,
            encoder_layers: 32,
            decoder_layers: 4,
            encoder_attention_heads: 20,
            decoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_ffn_dim: 5120,
            vocab_size: 51866,
        }
    }

    #[test]
    fn the_turbo_scratch_of_eight_windows_is_about_a_quarter_gigabyte() {
        let turbo = turbo();
        let [mel, wide, mid, x] = scratch_lens(&turbo, 8).unwrap();
        assert_eq!(mel, 8 * 128 * 3000);
        // The MLP's hidden layer is the widest; conv1's output the largest of the middle ones.
        assert_eq!(wide, 8 * 1500 * 5120);
        assert_eq!(mid, 8 * 3000 * 1280);
        assert_eq!(x, 8 * 1500 * 1280);
        let bytes = 2 * (mel + wide + mid + 2 * x);
        assert!((240e6..260e6).contains(&(bytes as f64)), "{bytes}");
    }
}
