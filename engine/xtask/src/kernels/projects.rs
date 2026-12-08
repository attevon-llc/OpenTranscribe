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
pub(crate) struct KernelProject {
    /// The toolchain declaration; `build.host_kernels` is the generated embed module.
    pub build: Project,
    /// The workspace package whose `<feature_prefix>-<tier>` features embed the artifacts.
    pub host_crate: &'static str,
    /// The host features' common prefix: `kernels` for `kernels`, `kernels-sm75`, ...
    pub feature_prefix: &'static str,
    /// Where an image picks its features: a Dockerfile, its `ARG`, and the package it builds.
    pub image_features: Option<ImageFeatures>,
    /// The `(package, feature)` pairs whose code launches this project's kernels on a card: a
    /// CUDA image that builds one of them must embed the project's kernels
    /// ([`CUDA_IMAGES`]), or the model faults at load with "PTX tier ... is not compiled in".
    pub launched_by: &'static [(&'static str, &'static str)],
}

/// The feature lists the CUDA images build `ot-engine-server` with (engine/docker/Dockerfile's
/// `ENGINE_FEATURES`: `cuda-rtx30` by default, one per card family in
/// scripts/lib/component-platforms.sh, `cuda` for the portable flavour). Each is checked
/// on its own against every project's `launched_by`.
pub(crate) const CUDA_IMAGES: &[(&str, &str)] = &[
    ("ot-engine-server", "cuda-rtx20"),
    ("ot-engine-server", "cuda-rtx30"),
    ("ot-engine-server", "cuda-rtx40"),
    ("ot-engine-server", "cuda-sm90"),
    ("ot-engine-server", "cuda-rtx50"),
    ("ot-engine-server", "cuda"),
];

/// A Dockerfile `ARG` whose default lists the features an image is built with.
#[derive(Debug, Clone, Copy)]
pub(crate) struct ImageFeatures {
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
pub(crate) const PINS: Pins = Pins {
    cuda_oxide_rev: "918bbde123671153b29a89542f1781f1c7494c14",
    cuda_oxide_nightly: "nightly-2026-08-28",
    max_ptx_isa: (9, 0),
    ptxas: "Cuda compilation tools, release 13.0, V13.0.88",
};

/// Exact capabilities with ready SASS: Turing through consumer Blackwell, sm_86 (the
/// RTX 3080 Ti this project tunes on) included. Strictly ascending, as cudakit-build requires.
pub(crate) const CUBIN_ARCHES: &[CubinArch] = &[
    CubinArch(75),
    CubinArch(80),
    CubinArch(86),
    CubinArch(89),
    CubinArch(90),
    CubinArch(120),
];

/// The engine's own kernels: `ot-engine-kernels`, tier crates `ot-ptx-sm75|sm80|sm120`,
/// embedded by `ot-engine-gpu`. L2-M's `dsp` area joins this project; the Whisper kernels are
/// their own project, [`WHISPER`] (WN-11).
pub(crate) const ENGINE: KernelProject = KernelProject {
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
    // TopK runs only in `ot-engine client topk-bench`; no served model launches it.
    launched_by: &[],
};

/// The native Whisper kernels (WN-11, `docs/design/v080_opt_wn_native_whisper_plan.md`):
/// `ot-whisper-kernels`, tier crates `ot-whisper-ptx-sm75|sm80`, embedded by `ot-whisper`. Its
/// own project, so it is the hand-over unit for avencera (plan section 8) and its files stay
/// disjoint from the engine's kernels. Same pins and cubin architectures as [`ENGINE`]: one
/// builder image serves both.
///
/// Every area ships the sm75 baseline (cudakit-build requires it). `wattn` also ships sm80, the
/// tier its `mma.sync` and `cp.async` need; its sm75 variant only traps, and the host never
/// loads it (`ot_whisper::kernels::WhisperKernels::variants`).
pub(crate) const WHISPER: KernelProject = KernelProject {
    build: Project {
        name: "whisper",
        command: "cargo xtask kernels",
        kernel_crate: "kernels/ot-whisper-kernels",
        kernel_package: "ot-whisper-kernels",
        manifest_dir: "kernels/manifests/whisper",
        host_kernels: "crates/ot-whisper/src/kernels/embedded.rs",
        host_feature: "kernels-{tier}",
        targets: &[Tier::Sm75, Tier::Sm80],
        tier_crate: TierCrate {
            path: "crates/ot-whisper-ptx-{tier}",
            description: "Prebuilt {tier} tier CUDA kernels (PTX and cubins) of OpenTranscribe's native Whisper

ot-whisper embeds these files through its `kernels-*` features. Licence: Apache-2.0,
like engine/kernels/",
            example_area: "wenc",
        },
        areas: &[
            Area::new("wenc", &[Tier::Sm75]),
            Area::new("wgelu", &[Tier::Sm75]),
            Area::new("wattn", &[Tier::Sm75, Tier::Sm80]),
            Area::new("wdec", &[Tier::Sm75]),
            Area::new("wsearch", &[Tier::Sm75]),
            Area::new("walign", &[Tier::Sm75]),
            Area::new("wmel", &[Tier::Sm75]),
        ],
        pins: PINS,
        cubin_arches: CUBIN_ARCHES,
    },
    host_crate: "ot-whisper",
    feature_prefix: "kernels",
    image_features: Some(ImageFeatures {
        dockerfile: "docker/Dockerfile",
        arg: "ENGINE_FEATURES",
        package: "ot-engine-server",
    }),
    // The native Whisper backend (LN-D).
    launched_by: &[("ot-engine-asr", "native")],
};

/// The shared encoder kernels (`docs/design/v080_rust_full_pipeline_plan.md` section 3.2):
/// `ot-nn-kernels`, tier crates `ot-nn-ptx-sm75|sm80`, embedded by `ot-nn`. Only what no Whisper
/// area does is here; `ot-nn`'s area enum also loads the Whisper project's `wenc`, `wgelu` and
/// `wattn` from their built PTX (decision FD-1), so those kernels exist once. Same pins and cubin
/// architectures as [`ENGINE`] and [`WHISPER`].
///
/// Every area ships the sm75 baseline; `nattn` also ships sm80 for `mma.sync` and `cp.async`,
/// and its trapping sm75 variant is never loaded (`ot_nn::kernels::NnKernels::variants`), as
/// `wattn`'s.
pub(crate) const NN: KernelProject = KernelProject {
    build: Project {
        name: "nn",
        command: "cargo xtask kernels",
        kernel_crate: "kernels/ot-nn-kernels",
        kernel_package: "ot-nn-kernels",
        manifest_dir: "kernels/manifests/nn",
        host_kernels: "crates/ot-nn/src/kernels/embedded.rs",
        host_feature: "kernels-{tier}",
        targets: &[Tier::Sm75, Tier::Sm80],
        tier_crate: TierCrate {
            path: "crates/ot-nn-ptx-{tier}",
            description: "Prebuilt {tier} tier CUDA kernels (PTX and cubins) of OpenTranscribe's shared encoder runtime

ot-nn embeds these files through its `kernels-*` features. Licence: Apache-2.0,
like engine/kernels/",
            example_area: "nembed",
        },
        areas: &[
            Area::new("nembed", &[Tier::Sm75]),
            Area::new("nattn", &[Tier::Sm75, Tier::Sm80]),
            Area::new("nconv", &[Tier::Sm75]),
            Area::new("npool", &[Tier::Sm75]),
            Area::new("nhead", &[Tier::Sm75]),
            Area::new("nlstm", &[Tier::Sm75]),
            Area::new("nspan", &[Tier::Sm75]),
            Area::new("nf32", &[Tier::Sm75]),
        ],
        pins: PINS,
        cubin_arches: CUBIN_ARCHES,
    },
    host_crate: "ot-nn",
    feature_prefix: "kernels",
    image_features: Some(ImageFeatures {
        dockerfile: "docker/Dockerfile",
        arg: "ENGINE_FEATURES",
        package: "ot-engine-server",
    }),
    // The wav2vec2 gender classifier on `ot-encoder`.
    launched_by: &[("ot-engine-diar", "gender")],
};

/// Every kernel project, in the order `check` reports them.
pub(crate) const PROJECTS: &[KernelProject] = &[ENGINE, WHISPER, NN];

/// The project called `name`.
pub(crate) fn find(name: &str) -> Option<&'static KernelProject> {
    PROJECTS.iter().find(|project| project.build.name == name)
}

#[cfg(test)]
mod tests {
    use cudakit_build::Tier;

    use super::{ENGINE, NN, PROJECTS, WHISPER, find};

    #[test]
    fn projects_are_found_by_name_and_their_names_are_unique() {
        for project in PROJECTS {
            let found = find(project.build.name).map(|found| found.build.kernel_crate);
            assert_eq!(found, Some(project.build.kernel_crate));
        }
        assert!(
            find("whisper").is_some(),
            "the kernel leg builds `--project whisper`"
        );
    }

    #[test]
    fn the_whisper_project_shares_the_engine_toolchain() {
        // One builder image serves both projects, so their pins and cubin matrix are equal.
        let (whisper, engine) = (WHISPER.build.pins, ENGINE.build.pins);
        assert_eq!(whisper.cuda_oxide_rev, engine.cuda_oxide_rev);
        assert_eq!(whisper.cuda_oxide_nightly, engine.cuda_oxide_nightly);
        assert_eq!(whisper.max_ptx_isa, engine.max_ptx_isa);
        assert_eq!(whisper.ptxas, engine.ptxas);
        assert_eq!(WHISPER.build.cubin_arches, ENGINE.build.cubin_arches);
    }

    #[test]
    fn the_whisper_areas_ship_the_tiers_of_the_plan() {
        // WN plan section 2.4: every area is sm75 except the fused attention, which needs sm80.
        let tiers: Vec<(&str, &[Tier])> = WHISPER
            .build
            .areas
            .iter()
            .map(|area| (area.name(), area.tiers()))
            .collect();
        for (name, shipped) in &tiers {
            let expected: &[Tier] = if *name == "wattn" {
                &[Tier::Sm75, Tier::Sm80]
            } else {
                &[Tier::Sm75]
            };
            assert_eq!(*shipped, expected, "area {name}");
            assert!(
                name.starts_with('w'),
                "area {name} lacks the Whisper prefix"
            );
            for tier in *shipped {
                assert!(
                    WHISPER.build.targets.contains(tier),
                    "{name} ships {tier:?}"
                );
            }
        }
        let names: Vec<&str> = tiers.iter().map(|(name, _)| *name).collect();
        assert_eq!(
            names,
            [
                "wenc", "wgelu", "wattn", "wdec", "wsearch", "walign", "wmel"
            ]
        );
        assert!(names.contains(&WHISPER.build.tier_crate.example_area));
    }

    #[test]
    fn the_nn_project_shares_the_toolchain_and_ships_the_planned_tiers() {
        // One builder image serves every project, so the pins and cubin matrix are equal.
        let (nn, engine) = (NN.build.pins, ENGINE.build.pins);
        assert_eq!(nn.cuda_oxide_rev, engine.cuda_oxide_rev);
        assert_eq!(nn.cuda_oxide_nightly, engine.cuda_oxide_nightly);
        assert_eq!(nn.max_ptx_isa, engine.max_ptx_isa);
        assert_eq!(nn.ptxas, engine.ptxas);
        assert_eq!(NN.build.cubin_arches, ENGINE.build.cubin_arches);
        assert!(find("nn").is_some(), "the E-1 leg builds `--project nn`");
        // Plan section 3.2: every area is sm75 except the fused attention, which needs sm80.
        let mut names = Vec::new();
        for area in NN.build.areas {
            let expected: &[Tier] = if area.name() == "nattn" {
                &[Tier::Sm75, Tier::Sm80]
            } else {
                &[Tier::Sm75]
            };
            assert_eq!(area.tiers(), expected, "area {}", area.name());
            assert!(
                area.name().starts_with('n'),
                "area {} lacks the nn prefix",
                area.name()
            );
            names.push(area.name());
        }
        assert_eq!(
            names,
            [
                "nembed", "nattn", "nconv", "npool", "nhead", "nlstm", "nspan", "nf32"
            ]
        );
        assert!(names.contains(&NN.build.tier_crate.example_area));
        // No area name may collide with the Whisper areas `ot-nn` also loads.
        for whisper in WHISPER.build.areas {
            assert!(!names.contains(&whisper.name()), "{}", whisper.name());
        }
    }
}
