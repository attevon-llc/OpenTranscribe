//! Helpers the tests of several engine crates would otherwise each copy. A leaf crate used only
//! as a `[dev-dependencies]` entry; it names no product crate, so it adds no cycle.

#![expect(
    clippy::expect_used,
    reason = "test helpers: a malformed input must fail the test that called them"
)]

pub mod checkpoint;
pub mod manifest;
pub mod parity;
pub mod shared_gpu_leg;
pub mod shared_punkt;
pub mod shared_wav;
pub mod ws;

pub use parity::parity_root;
