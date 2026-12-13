//! The model's linear layers as cuBLASLt products (WN plan F7, cudakit guide section 5).
//!
//! The [`DeviceModel`]'s plans ([`super::invariant::InvariantPlans`]) hold a plan per distinct
//! shape, built on first use with the one algorithm of the product at its site, whatever its
//! row count. The lane runs every shape eagerly before it captures, so no plan is tuned inside a
//! capture.
//!
//! **Bias.** A layer's bias is cuBLASLt's `CUBLASLT_EPILOGUE_BIAS` (GPU speed plan W3) where that
//! gives the bits of the fill kernel and β = 1 accumulate it replaced, and that form otherwise
//! (Numerics). Docs, cuBLAS 13.x, <https://docs.nvidia.com/cuda/cublas/>:
//! `cublasLtEpilogue_t` ("Bias vector length must match matrix D rows, and it must be packed
//! ... added before applying the final postprocessing"), `CUBLASLT_MATMUL_DESC_BIAS_DATA_TYPE`
//! (unset, the bias has the type of D; cudakit sets it to D's type, FP16 here, which the
//! `cublasLtMatmul()` table lists for FP32 compute with FP16 A, B and C) and the
//! `cublasLtMatmul()` note "for best performance when using the bias vector, specify zero beta
//! and set pointer mode to `CUBLASLT_POINTER_MODE_HOST`", which is what [`Scale::OVERWRITE`] is.
//!
//! **Numerics.** The old form wrote the FP16 bias into `y` and accumulated onto it (`addmm`):
//! `round16(1.0 * acc + 1.0 * c)` in FP32. The epilogue is meant to compute
//! `round16(1.0 * acc + bias)` from the same FP16 bias value, but cuBLASLt does not promise the
//! same order or precision of the add, and one of turbo's products measurably differs under the
//! same algorithm. [`super::invariant::ProductKey`] carries the epilogue, a product's pinned
//! algorithm carries over from its entry without one, and on top of that each biased key's
//! form is measured on the device the first time it is met ([`super::bias_form`]): a key whose
//! epilogue is not bit for bit the fill form keeps the fill form. The device test is
//! `bias_epilogue_matches_fill_and_accumulate` in `tests/bias_epilogue/`, run by
//! `tests/batch_invariance_gpu.rs`.

use cudakit::cudarc::driver::{CudaView, CudaViewMut};
use cudakit::{Epilogue, Matmul, Operands, Output, Scale};

use super::DeviceError;
use super::bias_form::{BiasForm, ProbeProducts, probe, probe_rows};
use super::invariant::{ProductKey, lock};
use super::model::DeviceModel;
use super::rows::Site;

/// The FP16 product of a linear layer over `rows` rows: FP16 operands and output, with the bias
/// in the epilogue when the layer has one.
#[must_use]
pub fn f16_product(rows: usize, outputs: usize, inputs: usize, bias: bool) -> Matmul {
    let spec = Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(Output::F16);
    if bias {
        spec.with_epilogue(Epilogue::Bias)
    } else {
        spec
    }
}

/// `epilogue` with the bias added to it: the epilogue of an FP16 linear layer that has a bias
/// and, for the encoders' ReLU layers, the activation after it. `None` for an epilogue the
/// engine has no bias form for.
#[must_use]
pub fn with_bias(epilogue: Epilogue) -> Option<Epilogue> {
    match epilogue {
        Epilogue::None | Epilogue::Bias => Some(Epilogue::Bias),
        Epilogue::Relu | Epilogue::ReluBias => Some(Epilogue::ReluBias),
        Epilogue::Gelu | Epilogue::GeluBias => Some(Epilogue::GeluBias),
        _ => None,
    }
}

/// `epilogue` without its bias, the epilogue a product had when its bias was written into `y`
/// beforehand; `None` when `epilogue` adds no bias.
#[must_use]
pub fn without_bias(epilogue: Epilogue) -> Option<Epilogue> {
    match epilogue {
        Epilogue::Bias => Some(Epilogue::None),
        Epilogue::ReluBias => Some(Epilogue::Relu),
        Epilogue::GeluBias => Some(Epilogue::Gelu),
        _ => None,
    }
}

/// One linear layer: FP16 weight `[outputs][inputs]` and an optional FP16 bias `[outputs]`.
#[derive(Debug, Clone, Copy)]
pub struct Layer<'a> {
    /// The weight, `b` of the product (`Matmul::linear`).
    pub w: &'a CudaView<'a, u16>,
    /// The bias.
    pub b: Option<&'a CudaView<'a, u16>>,
}

impl DeviceModel<'_> {
    /// Plans built so far.
    #[must_use]
    pub fn plans(&self) -> usize {
        self.plans.len()
    }

    /// `y = round(x · wᵀ + b)` over `rows` rows at `site` (`(site, rows)`): `x` `[rows][inputs]`, `y`
    /// `[rows][outputs]`, FP16.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when a buffer is not the product's size; cudakit's error when the
    /// plan or a launch fails.
    pub fn linear(
        &self,
        (site, rows): (Site, usize),
        x: &CudaView<'_, u16>,
        layer: Layer<'_>,
        y: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), DeviceError> {
        let gpu = self.runtime.gpu();
        let (outputs, inputs) = shape(rows, x.len(), layer.w.len(), y.len())?;
        let bare = f16_product(rows, outputs, inputs, false);
        let Some(bias) = layer.b else {
            let plan = self.plans.plan(gpu, site, bare)?;
            gpu.matmul(&plan, Scale::OVERWRITE, x, layer.w, y)?;
            return Ok(());
        };
        let biased = f16_product(rows, outputs, inputs, true);
        match self.bias_form_met(site, biased, layer.w)? {
            BiasForm::Epilogue => {
                let plan = self.plans.plan(gpu, site, biased)?;
                gpu.matmul_bias(&plan, Scale::OVERWRITE, x, layer.w, bias, y)?;
            }
            BiasForm::Fill => {
                let plan = self.plans.plan(gpu, site, bare)?;
                self.glue.fill_bias(gpu.stream(), y, bias, outputs)?;
                gpu.matmul(&plan, Scale::ACCUMULATE, x, layer.w, y)?;
            }
        }
        Ok(())
    }

    /// The form of the biased product `outputs x inputs` at `site`, once a [`Self::linear`] has
    /// met it; `None` before.
    #[must_use]
    pub fn bias_form(&self, site: Site, outputs: usize, inputs: usize) -> Option<BiasForm> {
        let key = ProductKey::of(site, &f16_product(1, outputs, inputs, true));
        lock(&self.bias_forms).get(&key).copied()
    }

    /// The form of `biased` at `site`, probed on its first meeting over weight `w`.
    fn bias_form_met(
        &self,
        site: Site,
        biased: Matmul,
        w: &CudaView<'_, u16>,
    ) -> Result<BiasForm, DeviceError> {
        let key = ProductKey::of(site, &biased);
        if let Some(form) = lock(&self.bias_forms).get(&key) {
            return Ok(*form);
        }
        let gpu = self.runtime.gpu();
        let rows = probe_rows(self.plans.rows(), site).unwrap_or(biased.m);
        let mut at = biased;
        at.m = rows;
        let bare_at = at.with_epilogue(Epilogue::None);
        let (epilogue, bare) = (
            self.plans.plan(gpu, site, at)?,
            self.plans.plan(gpu, site, bare_at)?,
        );
        let form = probe(
            gpu,
            &self.glue,
            ProbeProducts {
                epilogue: &epilogue,
                bare: &bare,
                w,
                rows,
                outputs: biased.n,
                inputs: biased.k,
            },
        )?;
        lock(&self.bias_forms).insert(key, form);
        Ok(form)
    }

    /// `y = x · wᵀ` with FP32 output and no rounding: the decoder's logits, which the search
    /// rounds to its arithmetic's type (`wsearch_rules`).
    ///
    /// # Errors
    ///
    /// As [`Self::linear`].
    pub fn linear_f32(
        &self,
        rows: usize,
        x: &CudaView<'_, u16>,
        w: &CudaView<'_, u16>,
        y: &mut CudaViewMut<'_, f32>,
    ) -> Result<(), DeviceError> {
        let gpu = self.runtime.gpu();
        let (outputs, inputs) = shape(rows, x.len(), w.len(), y.len())?;
        let spec = Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(Output::F32);
        let plan = self.plans.plan(gpu, Site::Logits, spec)?;
        gpu.matmul(&plan, Scale::OVERWRITE, x, w, y)?;
        Ok(())
    }
}

/// One INT8 linear layer: INT8 weight `[outputs][inputs]`, its FP32 scale per output and the
/// FP16 bias.
#[cfg(feature = "int8")]
#[derive(Debug, Clone, Copy)]
pub struct Int8Layer<'a> {
    /// The weight, `b` of the product.
    pub w: &'a CudaView<'a, i8>,
    /// `[outputs]`.
    pub sw: &'a CudaView<'a, f32>,
    /// `[outputs]` FP16.
    pub b: &'a CudaView<'a, u16>,
}

/// The device buffers of a W8A8 product: the quantized activations, their scales and the INT32
/// sums, for up to `rows` rows of the widest product.
#[cfg(feature = "int8")]
#[derive(Debug)]
pub struct Int8Scratch {
    q: cudakit::cudarc::driver::CudaSlice<i8>,
    sx: cudakit::cudarc::driver::CudaSlice<f32>,
    acc: cudakit::cudarc::driver::CudaSlice<i32>,
}

#[cfg(feature = "int8")]
impl Int8Scratch {
    /// Buffers for products of up to `rows` rows, `inputs` and `outputs` wide at most.
    ///
    /// # Errors
    ///
    /// The driver's error when an allocation fails; cudakit's `DimensionOverflow`.
    pub fn new(
        stream: &std::sync::Arc<cudakit::cudarc::driver::CudaStream>,
        rows: usize,
        inputs: usize,
        outputs: usize,
    ) -> Result<Self, DeviceError> {
        Ok(Self {
            q: stream.alloc_zeros(cudakit::element_count("int8 activations", &[rows, inputs])?)?,
            sx: stream.alloc_zeros(rows.max(1))?,
            acc: stream.alloc_zeros(cudakit::element_count("int8 sums", &[rows, outputs])?)?,
        })
    }

    /// Rows one call takes at most.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.sx.len()
    }
}

#[cfg(feature = "int8")]
impl DeviceModel<'_> {
    /// `y = round(dequant(quant(x) · wᵀ) + b)` over `rows` rows, `(x, y)` (W8A8, quantization plan
    /// section 5.2): each row of `x` quantized to INT8 with its own scale (`wenc_q8_rows`), the
    /// INT8 × INT8 → INT32 product through the key's one plan, and `wenc_q8_dequant` back to
    /// FP16 with the bias. Integer sums are exact and the passes work per row and per element,
    /// so row `r` of `y` does not depend on the other rows (OD-1).
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when a buffer is not the product's size, `rows` exceeds the
    /// scratch, or the model has no INT8 weights; cudakit's error when a plan or launch fails.
    pub fn linear_w8a8(
        &self,
        (site, rows): (Site, usize),
        (x, y): (&CudaView<'_, u16>, &mut CudaViewMut<'_, u16>),
        layer: Int8Layer<'_>,
        scratch: &mut Int8Scratch,
    ) -> Result<(), DeviceError> {
        let gpu = self.runtime.gpu();
        let q8 = self
            .q8
            .as_ref()
            .ok_or_else(|| DeviceError::Shape("an INT8 product on an FP16 model".into()))?;
        let (outputs, inputs) = shape(rows, x.len(), layer.w.len(), y.len())?;
        if rows > scratch.rows()
            || rows * inputs > scratch.q.len()
            || rows * outputs > scratch.acc.len()
        {
            return Err(DeviceError::Shape(format!(
                "an INT8 product of {rows} x {inputs} -> {outputs} is larger than its scratch"
            )));
        }
        let stream = gpu.stream();
        let mut q = scratch.q.slice_mut(..rows * inputs);
        let mut sx = scratch.sx.slice_mut(..rows);
        q8.quantize_rows(stream, x, &mut q, &mut sx)?;
        let spec = Matmul::linear(rows, outputs, inputs, Operands::I8).with_output(Output::I32);
        let plan = self.plans.plan(gpu, site, spec)?;
        let mut acc = scratch.acc.slice_mut(..rows * outputs);
        gpu.matmul(&plan, Scale::OVERWRITE, &q.as_view(), layer.w, &mut acc)?;
        let out = crate::kernels::q8::Dequant {
            sx: &sx.as_view(),
            sw: layer.sw,
            b: layer.b,
        };
        q8.dequantize(stream, &acc.as_view(), out, y)?;
        Ok(())
    }
}

/// `(outputs, inputs)` of a product over `rows` rows from its buffer lengths: `x`
/// `[rows][inputs]`, `w` `[outputs][inputs]`, `y` `[rows][outputs]`.
///
/// # Errors
///
/// [`DeviceError::Shape`] when the lengths do not make that product.
pub fn shape(rows: usize, x: usize, w: usize, y: usize) -> Result<(usize, usize), DeviceError> {
    if rows == 0 || !x.is_multiple_of(rows) || !y.is_multiple_of(rows) {
        return Err(DeviceError::Shape(format!(
            "{rows} rows do not divide x of {x} and y of {y} values"
        )));
    }
    let (inputs, outputs) = (x / rows, y / rows);
    if inputs == 0 || outputs == 0 || outputs * inputs != w {
        return Err(DeviceError::Shape(format!(
            "a weight of {w} values is not {outputs} x {inputs}"
        )));
    }
    Ok((outputs, inputs))
}

#[cfg(test)]
mod tests {
    use cudakit::{Epilogue, Operands, Output};

    use super::{f16_product, shape, with_bias, without_bias};

    #[test]
    fn a_layers_bias_is_the_epilogue_of_its_product() {
        let with = f16_product(3, 3840, 1280, true);
        let without = f16_product(3, 3840, 1280, false);
        assert_eq!(with.epilogue, Epilogue::Bias);
        assert_eq!(without.epilogue, Epilogue::None);
        assert_eq!((with.m, with.n, with.k), (3, 3840, 1280));
        assert_eq!((with.operands, with.output), (Operands::F16, Output::F16));
        assert_eq!(with.with_epilogue(Epilogue::None), without);
    }

    #[test]
    fn a_bias_joins_the_activation_it_precedes() {
        assert_eq!(with_bias(Epilogue::None), Some(Epilogue::Bias));
        assert_eq!(with_bias(Epilogue::Bias), Some(Epilogue::Bias));
        assert_eq!(with_bias(Epilogue::Relu), Some(Epilogue::ReluBias));
        assert_eq!(with_bias(Epilogue::ReluBias), Some(Epilogue::ReluBias));
        assert_eq!(with_bias(Epilogue::Gelu), Some(Epilogue::GeluBias));
    }

    #[test]
    fn dropping_the_bias_inverts_adding_it() {
        for e in [Epilogue::None, Epilogue::Relu, Epilogue::Gelu] {
            assert_eq!(with_bias(e).and_then(without_bias), Some(e));
        }
        assert_eq!(without_bias(Epilogue::Relu), None);
        assert_eq!(without_bias(Epilogue::None), None);
    }

    #[test]
    fn a_products_shape_follows_from_its_buffers() {
        // 3 rows of 1280 into 3840 outputs (a fused QKV of three decode rows).
        assert_eq!(
            shape(3, 3 * 1280, 3840 * 1280, 3 * 3840).ok(),
            Some((3840, 1280))
        );
        assert!(shape(3, 3 * 1280, 3840 * 1279, 3 * 3840).is_err());
        assert!(shape(0, 4, 4, 4).is_err());
        assert!(shape(2, 5, 4, 4).is_err());
    }
}
