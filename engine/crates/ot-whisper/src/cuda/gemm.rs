//! The model's linear layers as cuBLASLt products (WN plan F7, cudakit guide section 5).
//!
//! The [`DeviceModel`]'s plans ([`super::invariant::InvariantPlans`]) hold a plan per distinct
//! shape, built on first use with the one algorithm of the product at its site, whatever its
//! row count. The lane runs every shape eagerly before it captures, so no plan is tuned inside a
//! capture.
//!
//! **Bias (plan section 5.6).** `wenc_fill_bias` writes the bias into the output and the product
//! accumulates onto it with β = 1, as PyTorch's `addmm`: the FP32 accumulator gets the FP16 bias
//! and is rounded once (mimizuku `model.rs:545-625`). cuBLASLt's bias epilogue adds the same FP16
//! bias to the same accumulator, so the two agree mathematically; until a kernel leg has shown
//! them bit-equal on the device, the `addmm` form the host reference mirrors is the one used.

use cudakit::cudarc::driver::{CudaView, CudaViewMut};
use cudakit::{Matmul, Operands, Output, Scale};

use super::DeviceError;
use super::model::DeviceModel;
use super::rows::Site;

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
        let spec = Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(Output::F16);
        let plan = self.plans.plan(gpu, site, spec)?;
        match layer.b {
            Some(bias) => {
                self.glue.fill_bias(gpu.stream(), y, bias, outputs)?;
                gpu.matmul(&plan, Scale::ACCUMULATE, x, layer.w, y)?;
            }
            None => gpu.matmul(&plan, Scale::OVERWRITE, x, layer.w, y)?,
        }
        Ok(())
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
    use super::shape;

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
