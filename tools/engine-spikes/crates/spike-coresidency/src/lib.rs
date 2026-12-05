//! Co-residency spike (S5): what happens when speakrs, scriptrs and CTranslate2 share one
//! process and one card. The pure parts (the `/proc/self/maps` reader, the contention
//! arithmetic, the source-reading findings) build and test anywhere; the engine drivers need a
//! CUDA feature and run on the GPU host only.

pub mod contention;
pub mod findings;
pub mod maps;

#[cfg(feature = "gpu")]
pub mod engines;
#[cfg(feature = "gpu")]
pub mod mixed;
#[cfg(feature = "gpu")]
pub mod probe;
