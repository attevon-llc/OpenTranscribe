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
