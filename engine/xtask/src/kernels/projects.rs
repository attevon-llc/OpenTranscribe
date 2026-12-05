//! The kernel projects of the engine: one `cudakit_build::Project` each, plus what the gate
//! needs to know about the host crate that embeds its artifacts.
//!
//! Every pin is written out in full rather than taken from `Pins::CURRENT`, as cudakit's guide
//! asks: a cudakit-build release that moves its defaults must never make committed artifacts
//! stale. The pins move only together with a rebuild in the builder image, whose build
//! arguments (engine/docker/Dockerfile.kernel-builder) carry the same values.

use cudakit_build::{Area, CubinArch, Pins, Project, Tier, TierCrate};

/// One kernel project: the cudakit-build declaration and its host side.
#[derive(Debug, Clone, Copy)]
pub struct KernelProject {
    /// The toolchain declaration; `build.host_kernels` is the generated embed module.
    pub build: Project,
    /// The workspace package whose `<feature_prefix>-<tier>` features embed the artifacts.
    pub host_crate: &'static str,
    /// The host features' common prefix: `kernels` for `kernels`, `kernels-sm75`, ...
    pub feature_prefix: &'static str,
    /// Where an image picks its features: a Dockerfile, its `ARG`, and the package it builds.
    pub image_features: Option<ImageFeatures>,
}

/// A Dockerfile `ARG` whose default lists the features an image is built with.
#[derive(Debug, Clone, Copy)]
pub struct ImageFeatures {
    /// The Dockerfile, relative to the root.
    pub dockerfile: &'static str,
    /// The `ARG` name, such as `ENGINE_FEATURES`.
    pub arg: &'static str,
    /// The package the image builds with those features.
    pub package: &'static str,
}

/// The toolchain pins: cuda-oxide `918bbde` and the nightly it pins, PTX ISA 9.0 (the newest
/// a CUDA 13.0 / R580 driver JITs), and the CUDA 13.0.88 ptxas. They equal speakrs' and
/// scriptrs' pins, so one builder image serves every project.
pub const PINS: Pins = Pins {
    cuda_oxide_rev: "918bbde123671153b29a89542f1781f1c7494c14",
    cuda_oxide_nightly: "nightly-2026-08-28",
    max_ptx_isa: (9, 0),
    ptxas: "Cuda compilation tools, release 13.0, V13.0.88",
};

/// Exact capabilities with ready SASS: Turing through consumer Blackwell, sm_86 (the
/// RTX 3080 Ti this project tunes on) included. Strictly ascending, as cudakit-build requires.
pub const CUBIN_ARCHES: &[CubinArch] = &[
    CubinArch(75),
    CubinArch(80),
    CubinArch(86),
    CubinArch(89),
    CubinArch(90),
    CubinArch(120),
];

/// The engine's own kernels: `ot-engine-kernels`, tier crates `ot-ptx-sm75|sm80|sm120`,
/// embedded by `ot-engine-gpu`. L2-M's `dsp` area joins this project; the Whisper kernels are
/// their own project (WN-11).
pub const ENGINE: KernelProject = KernelProject {
    build: Project {
        name: "ot-engine",
        command: "cargo xtask kernels",
        kernel_crate: "kernels/ot-engine-kernels",
        kernel_package: "ot-engine-kernels",
        manifest_dir: "kernels/manifests/ot-engine",
        host_kernels: "crates/ot-engine-gpu/src/embedded.rs",
        host_feature: "kernels-{tier}",
        targets: &[Tier::Sm75, Tier::Sm80, Tier::Sm120],
        tier_crate: TierCrate {
            path: "crates/ot-ptx-{tier}",
            description:
                "Prebuilt {tier} tier CUDA kernels (PTX and cubins) of the OpenTranscribe engine

ot-engine-gpu embeds these files through its `kernels-*` features. Licence: Apache-2.0,
like engine/kernels/",
            example_area: "topk",
        },
        areas: &[Area::new("topk", &[Tier::Sm75])],
        pins: PINS,
        cubin_arches: CUBIN_ARCHES,
    },
    host_crate: "ot-engine-gpu",
    feature_prefix: "kernels",
    image_features: Some(ImageFeatures {
        dockerfile: "docker/Dockerfile",
        arg: "ENGINE_FEATURES",
        package: "ot-engine-server",
    }),
};

/// Every kernel project, in the order `check` reports them.
pub const PROJECTS: &[KernelProject] = &[ENGINE];

/// The project called `name`.
pub fn find(name: &str) -> Option<&'static KernelProject> {
    PROJECTS.iter().find(|project| project.build.name == name)
}
