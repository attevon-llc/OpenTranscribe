//! Choosing the weight precision of an installed `<model>-native` Whisper set from the admin
//! surface (`AdminService.SetModelPrecision`).
//!
//! The choice runs as a job of the installer, so it shares the one-at-a-time rule with installs
//! and removals and reports its progress the same way: INT8 first writes the INT8 export beside
//! the FP16 one when it is not on disk (`EXPORTING`, the step `models export-whisper --dtype i8`
//! runs), then the choice is recorded ([`crate::models::precision`]) and the model is reloaded at
//! it. Reloading uses the [`super::Activate`] hooks: an on-demand model is withdrawn (the registry
//! unloads it when idle and refuses while it has work) and started again, reading the record. The
//! Whisper slot's model is started with the engine, so its choice applies from the next start; so
//! does an on-demand model that had work. [`Installer::precision_pending`] says which.

use std::sync::Arc;
use std::sync::atomic::Ordering;

use ot_engine_config::NativeWeights;
use tokio::task::JoinHandle;

use super::{Installer, JobView, NATIVE_SUFFIX, Phase, Refused, lock};
use crate::models::precision::{Lane, Precision, StartedAt};
use crate::models::provision::State;
use crate::models::{ModelsError, precision};

impl Installer {
    /// The installer that knows the Whisper slot's model (`native.model`, started with the engine
    /// at `native.weights`, the installer's `weights`) and the lane native Whisper runs on, which
    /// decides the precisions this engine serves.
    #[must_use]
    pub(crate) fn with_precision(mut self, slot_model: &str, lane: Lane) -> Self {
        self.slot_started = precision::chosen(&self.root, slot_model).unwrap_or(self.weights);
        self.slot_model = slot_model.to_owned();
        self.lane = lane;
        self
    }

    /// The installer that reports the storage the loaders actually started each model at
    /// (`served`), where it differs from the record (a fallback).
    #[must_use]
    pub(crate) fn with_served(mut self, served: StartedAt) -> Self {
        self.served = served;
        self
    }

    /// The precisions this engine can serve `set` at, the default first: none for a set that is
    /// not a native Whisper set, else the lane's (`Lane::precisions`).
    #[must_use]
    pub(crate) fn precisions(&self, set: &str) -> Vec<Precision> {
        if set.ends_with(NATIVE_SUFFIX) {
            self.lane.precisions()
        } else {
            Vec::new()
        }
    }

    /// The precision `set` is served at: on the CUDA lane the storage its loader started it at
    /// ([`StartedAt`]: after a fallback, not the recorded choice), else, for a model not started,
    /// the recorded choice or the default (the slot's model: `native.weights`; any other: FP16);
    /// FP32 on the CPU lane. `None` for a set that is not a native Whisper set.
    #[must_use]
    pub(crate) fn precision(&self, set: &str) -> Option<Precision> {
        let model = set.strip_suffix(NATIVE_SUFFIX)?;
        if self.lane == Lane::Cpu {
            return Some(Precision::Fp32);
        }
        let served = self.served.get(model);
        Some(Precision::of(
            served.unwrap_or_else(|| self.weights_of(model)),
        ))
    }

    /// The CUDA storage chosen for `model`, else its default.
    fn weights_of(&self, model: &str) -> NativeWeights {
        let default = if model == self.slot_model {
            self.weights
        } else {
            NativeWeights::F16
        };
        precision::chosen(&self.root, model).unwrap_or(default)
    }

    /// Whether the chosen precision of `set` is not the one the running engine serves: it waits
    /// for a restart or a reload, or its loader fell back to the default.
    #[must_use]
    pub(crate) fn precision_pending(&self, set: &str) -> bool {
        let Some(model) = set.strip_suffix(NATIVE_SUFFIX) else {
            return false;
        };
        if self.lane == Lane::Cpu {
            return false;
        }
        let chosen = self.weights_of(model);
        let served = self.served.get(model);
        if model == self.slot_model {
            return chosen != served.unwrap_or(self.slot_started);
        }
        lock(&self.pending).contains(model) || served.is_some_and(|w| w != chosen)
    }

    /// Starts serving the installed set `set` at `wanted`, as a background job.
    ///
    /// # Errors
    ///
    /// [`Refused`]: an unknown set, a set not installed, a precision this engine or set does not
    /// serve (or a lane with nothing to choose), or another install or removal running.
    pub(crate) fn start_precision(
        self: &Arc<Self>,
        set: &str,
        wanted: Precision,
    ) -> Result<(JobView, JoinHandle<()>), Refused> {
        self.manifest
            .set(set)
            .map_err(|_| Refused::UnknownSet(set.to_owned()))?;
        let offered = self.precisions(set);
        let weights = wanted
            .weights()
            .filter(|_| offered.len() > 1 && offered.contains(&wanted))
            .ok_or_else(|| {
                Refused::Unsupported(format!(
                    "model set `{set}` cannot be served at {wanted:?} by this engine (it serves \
                     {offered:?})"
                ))
            })?;
        if self.state(set).state != State::Verified {
            return Err(Refused::NotInstalled(set.to_owned()));
        }
        let job = self.begin(set, 0)?;
        // EXPORTING only while an INT8 export is written; any other change goes straight to
        // recording and reloading.
        let first = if weights == NativeWeights::I8 {
            Phase::Exporting
        } else {
            Phase::Verifying
        };
        job.set(first, None);
        let view = job.view();
        let this = Arc::clone(self);
        let name = set.to_owned();
        let handle = tokio::spawn(async move {
            let outcome = this.precision_steps(&name, &job, weights).await;
            Self::finish(&name, &job, outcome);
        });
        Ok((view, handle))
    }

    async fn precision_steps(
        self: &Arc<Self>,
        name: &str,
        job: &Arc<super::Job>,
        weights: NativeWeights,
    ) -> Result<(), ModelsError> {
        if weights == NativeWeights::I8 {
            self.step(job, Phase::Exporting, name, export_int8).await?;
        }
        if job.cancel.load(Ordering::Relaxed) {
            return Err(ModelsError::Cancelled);
        }
        job.set(Phase::Verifying, None);
        let (this, set) = (Arc::clone(self), name.to_owned());
        tokio::task::spawn_blocking(move || this.apply(&set, weights))
            .await
            .map_err(|e| ModelsError::io("a precision change", std::io::Error::other(e)))?
    }

    /// Records `weights` for the model of `set` and reloads it at that precision where it can.
    fn apply(&self, set: &str, weights: NativeWeights) -> Result<(), ModelsError> {
        let model = set.strip_suffix(NATIVE_SUFFIX).unwrap_or(set).to_owned();
        precision::record(&self.root, &model, weights)?;
        let applied = self.reload(set, &model);
        let mut pending = lock(&self.pending);
        if applied {
            pending.remove(&model);
        } else {
            pending.insert(model);
        }
        Ok(())
    }

    /// Serves `model` at its recorded precision now, when a hook can: true when the running engine
    /// serves the recorded precision (or does not serve the model, so its next start reads the
    /// record), false when the change waits for the engine's next start.
    fn reload(&self, set: &str, model: &str) -> bool {
        if model == self.slot_model {
            return false;
        }
        let withdrawn = self
            .activators
            .iter()
            .find_map(|h| match h.deactivate(set) {
                Ok(None) => None,
                Ok(Some(id)) => Some(Ok(id)),
                Err(reason) => Some(Err(reason)),
            });
        match withdrawn {
            None => true,
            Some(Err(reason)) => {
                tracing::info!(%set, %reason, "a precision change applies from the next start");
                false
            }
            Some(Ok(id)) => {
                let served = self
                    .activators
                    .iter()
                    .find_map(|h| h.activate(set).ok().flatten());
                if served.is_none() {
                    tracing::warn!(%set, "a model reloaded at a new precision is served from the next start");
                    lock(&self.activated).remove(&id);
                    lock(&self.withdrawn).insert(id);
                }
                served.is_some()
            }
        }
    }
}

/// Writes the INT8 export of the set's model beside its FP16 one, unless it is already there.
#[cfg(feature = "whisper-cpu")]
fn export_int8(
    root: &std::path::Path,
    manifest: &crate::models::manifest::Manifest,
    set: &str,
    _: NativeWeights,
    progress: super::StepProgress<'_>,
) -> Result<(), ModelsError> {
    use ot_whisper::manifest::WeightDtype;

    use crate::models::export::{export_whisper, native_dir};
    let model = set.strip_suffix(NATIVE_SUFFIX).unwrap_or(set);
    let revision = &manifest.set(set)?.revision;
    if native_dir(root, model, revision, WeightDtype::I8)
        .join("manifest.json")
        .is_file()
    {
        return Ok(());
    }
    export_whisper(root, manifest, model, WeightDtype::I8, progress).map(|_| ())
}

#[cfg(not(feature = "whisper-cpu"))]
fn export_int8(
    _: &std::path::Path,
    _: &crate::models::manifest::Manifest,
    set: &str,
    _: NativeWeights,
    _: super::StepProgress<'_>,
) -> Result<(), ModelsError> {
    Err(ModelsError::Export(format!(
        "this build has no native Whisper exporter, so set `{set}` has no INT8 export"
    )))
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use ot_engine_config::NativeWeights;

    use super::super::{Installer, Refused};
    use crate::models::precision::{self, Lane, Precision, StartedAt};

    const TURBO: &str = "whisper-large-v3-turbo";
    const SMALL: &str = "whisper-small-native";

    fn installer(root: &std::path::Path, lane: Lane) -> Arc<Installer> {
        let inst = Installer::from_env(root.to_path_buf(), NativeWeights::F16)
            .map(|i| i.with_precision(TURBO, lane));
        Arc::new(inst.unwrap_or_else(|e| panic!("the embedded manifest: {e}")))
    }

    #[test]
    fn the_precisions_listed_are_the_lanes_and_only_for_a_native_whisper_set() {
        let root = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
        let cuda = installer(root.path(), Lane::Cuda { int8: true });
        assert_eq!(cuda.precisions(SMALL), [Precision::Fp16, Precision::Int8]);
        assert_eq!(
            cuda.precision(SMALL),
            Some(Precision::Fp16),
            "FP16 is the default"
        );
        assert!(cuda.precisions("parakeet-tdt-0_6b-v3").is_empty());
        assert_eq!(cuda.precision("parakeet-tdt-0_6b-v3"), None);
        let no_int8 = installer(root.path(), Lane::Cuda { int8: false });
        assert_eq!(no_int8.precisions(SMALL), [Precision::Fp16]);
        let cpu = installer(root.path(), Lane::Cpu);
        assert_eq!(cpu.precisions(SMALL), [Precision::Fp32]);
        assert_eq!(cpu.precision(SMALL), Some(Precision::Fp32));
    }

    #[test]
    fn a_precision_the_engine_cannot_serve_or_a_set_not_installed_is_refused() {
        let root = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
        let cuda = installer(root.path(), Lane::Cuda { int8: true });
        let refused = |inst: &Arc<Installer>, set: &str, p| inst.start_precision(set, p).err();
        assert!(matches!(
            refused(&cuda, "no-such-native", Precision::Int8),
            Some(Refused::UnknownSet(_))
        ));
        assert!(matches!(
            refused(&cuda, SMALL, Precision::Int8),
            Some(Refused::NotInstalled(_))
        ));
        assert!(matches!(
            refused(&cuda, SMALL, Precision::Fp32),
            Some(Refused::Unsupported(_))
        ));
        let no_int8 = installer(root.path(), Lane::Cuda { int8: false });
        assert!(matches!(
            refused(&no_int8, SMALL, Precision::Int8),
            Some(Refused::Unsupported(_))
        ));
        let cpu = installer(root.path(), Lane::Cpu);
        assert!(
            matches!(
                refused(&cpu, SMALL, Precision::Fp32),
                Some(Refused::Unsupported(_))
            ),
            "a lane with one precision has nothing to choose"
        );
        assert!(cuda.job(SMALL).is_none(), "a refusal starts no job");
    }

    /// A native set is installed once it is verified and exported, which only a build with the
    /// exporter (`whisper-cpu`) can tell.
    #[cfg(feature = "whisper-cpu")]
    #[tokio::test]
    async fn a_change_to_fp16_never_answers_exporting() {
        use ot_whisper::manifest::WeightDtype;

        use super::super::Phase;
        use crate::models::export::native_dir;
        use crate::models::manifest::Manifest;

        let root = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
        crate::models::provision::test_support::provisioned_for_test(root.path(), SMALL);
        let manifest = Manifest::embedded().unwrap_or_else(|e| panic!("{e}"));
        let revision = &manifest
            .set(SMALL)
            .unwrap_or_else(|e| panic!("{e}"))
            .revision;
        let fp16 = native_dir(root.path(), "whisper-small", revision, WeightDtype::F16);
        std::fs::create_dir_all(&fp16).unwrap_or_else(|e| panic!("{e}"));
        std::fs::write(fp16.join("manifest.json"), "{}").unwrap_or_else(|e| panic!("{e}"));
        let inst = installer(root.path(), Lane::Cuda { int8: true });
        let (view, handle) = inst
            .start_precision(SMALL, Precision::Fp16)
            .unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(view.phase, Phase::Verifying);
        handle.await.unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(inst.job(SMALL).map(|j| j.phase), Some(Phase::Installed));
    }

    #[test]
    fn a_precision_the_loader_fell_back_from_is_not_reported_as_served() {
        let root = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
        let turbo = format!("{TURBO}-native");
        precision::record(root.path(), TURBO, NativeWeights::I8).unwrap_or_else(|e| panic!("{e}"));
        let served = StartedAt::default();
        // No INT8 export on disk: the loader served the default.
        served.note(TURBO, NativeWeights::F16);
        let inst = Arc::new(
            Installer::from_env(root.path().to_path_buf(), NativeWeights::F16)
                .map(|i| {
                    i.with_precision(TURBO, Lane::Cuda { int8: true })
                        .with_served(served.clone())
                })
                .unwrap_or_else(|e| panic!("the embedded manifest: {e}")),
        );
        assert_eq!(inst.precision(&turbo), Some(Precision::Fp16));
        assert!(inst.precision_pending(&turbo), "INT8 is chosen, not served");
        // An on-demand model whose INT8 export went missing falls back the same way.
        precision::record(root.path(), "whisper-small", NativeWeights::I8)
            .unwrap_or_else(|e| panic!("{e}"));
        served.note("whisper-small", NativeWeights::F16);
        assert_eq!(inst.precision(SMALL), Some(Precision::Fp16));
        assert!(inst.precision_pending(SMALL));
        served.note("whisper-small", NativeWeights::I8);
        assert_eq!(inst.precision(SMALL), Some(Precision::Int8));
        assert!(!inst.precision_pending(SMALL));
    }

    #[test]
    fn the_slots_choice_is_pending_until_the_engine_starts_again() {
        let root = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
        let turbo = format!("{TURBO}-native");
        let inst = installer(root.path(), Lane::Cuda { int8: true });
        assert!(!inst.precision_pending(&turbo));
        precision::record(root.path(), TURBO, NativeWeights::I8).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(inst.precision(&turbo), Some(Precision::Int8));
        assert!(inst.precision_pending(&turbo), "the slot started at FP16");
        let restarted = installer(root.path(), Lane::Cuda { int8: true });
        assert!(
            !restarted.precision_pending(&turbo),
            "a new start reads the record"
        );
    }
}
