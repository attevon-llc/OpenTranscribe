//! thinc's layers as `NumpyOps` runs them, in `f32`.
//!
//! Each layer reproduces the arithmetic of its thinc forward pass operation by operation,
//! including the order of every floating-point sum, so the outputs match thinc's bit for bit
//! where the summation order is known and within rounding where it is BLIS's (see [`gemm`]).

pub mod gemm;
pub mod hashembed;
pub mod layernorm;
pub mod linear;
pub mod maxout;
pub mod window;
