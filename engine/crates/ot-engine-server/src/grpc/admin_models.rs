//! `AdminService.ListModelSets`, `InstallModelSet`, `CancelModelInstall`, `UninstallModelSet` and
//! `SetModelPrecision`: the model sets an administrator installs, removes and chooses the weight
//! precision of from the API, over
//! [`crate::models::install::Installer`].
//!
//! The catalog floor applies here as it does to a job: under `hosted` a set whose model the
//! catalog does not offer is listed as not offered and refused (`MODEL_NOT_OFFERED`), the same
//! [`crate::catalog::CatalogPolicy`] a job naming the model meets.

use std::sync::Arc;

use ot_engine_proto::v1 as pb;
use tonic::{Code, Status};

use super::status::status_with_reason;
use crate::models::acceptance;
use crate::models::install::{Failure, Installer, JobView, Kept, Phase, Refused};
use crate::models::precision::Precision;
use crate::models::provision::State;
use crate::state::Shared;

/// The model a set holds, by the name a job and `loaded_models` use: a `<model>-native` set holds
/// the checkpoint of `<model>`; any other set is named after its model.
#[must_use]
pub(crate) fn model_of(set: &str) -> &str {
    set.strip_suffix("-native").unwrap_or(set)
}

fn installer(shared: &Shared) -> Result<&Arc<Installer>, Status> {
    shared.installer.as_ref().ok_or_else(|| {
        Status::failed_precondition("this engine installs no model sets (no models root)")
    })
}

const fn phase(p: Phase) -> pb::ModelInstallPhase {
    match p {
        Phase::Pulling => pb::ModelInstallPhase::Pulling,
        Phase::Converting => pb::ModelInstallPhase::Converting,
        Phase::Exporting => pb::ModelInstallPhase::Exporting,
        Phase::Verifying => pb::ModelInstallPhase::Verifying,
        Phase::Installed => pb::ModelInstallPhase::Installed,
        Phase::Failed => pb::ModelInstallPhase::Failed,
        Phase::Cancelled => pb::ModelInstallPhase::Cancelled,
    }
}

const fn failure(f: Failure) -> pb::ModelInstallFailure {
    match f {
        Failure::Download => pb::ModelInstallFailure::Download,
        Failure::Mismatch => pb::ModelInstallFailure::Mismatch,
        Failure::Licence => pb::ModelInstallFailure::Licence,
        Failure::DiskFull => pb::ModelInstallFailure::DiskFull,
        Failure::NotWritable => pb::ModelInstallFailure::NotWritable,
        Failure::Convert => pb::ModelInstallFailure::Convert,
        Failure::Other => pb::ModelInstallFailure::Other,
    }
}

/// The wire form of a job.
#[must_use]
pub(crate) fn job(view: &JobView) -> pb::ModelInstallJob {
    let (kind, message) = view.failure.as_ref().map_or(
        (pb::ModelInstallFailure::Unspecified, String::new()),
        |(k, m)| (failure(*k), m.clone()),
    );
    pb::ModelInstallJob {
        phase: phase(view.phase).into(),
        bytes_done: view.bytes_done,
        bytes_total: view.bytes_total,
        failure: kind.into(),
        message,
        step_done: view.step_done,
        step_total: view.step_total,
    }
}

const fn precision(p: Precision) -> pb::ModelPrecision {
    match p {
        Precision::Fp32 => pb::ModelPrecision::Fp32,
        Precision::Fp16 => pb::ModelPrecision::Fp16,
        Precision::Int8 => pb::ModelPrecision::Int8,
    }
}

const fn state(s: State) -> pb::ModelSetState {
    match s {
        State::Verified => pb::ModelSetState::Installed,
        State::Unverified => pb::ModelSetState::NotInstalled,
        State::Stale => pb::ModelSetState::Stale,
        State::Failed => pb::ModelSetState::Failed,
    }
}

/// Every set of the manifest with this engine's hold of it. Reads the marker and the licence log
/// per set, so it runs on the blocking pool.
///
/// # Errors
///
/// `FAILED_PRECONDITION` when the engine has no installer.
pub(crate) async fn list(shared: &Arc<Shared>) -> Result<pb::ListModelSetsResponse, Status> {
    installer(shared)?;
    let s = Arc::clone(shared);
    tokio::task::spawn_blocking(move || list_now(&s))
        .await
        .map_err(|e| Status::internal(format!("listing the model sets: {e}")))?
}

fn list_now(shared: &Shared) -> Result<pb::ListModelSetsResponse, Status> {
    let inst = installer(shared)?;
    let loaded = shared.loaded_models();
    let sets = inst
        .manifest()
        .sets
        .iter()
        .map(|(name, set)| {
            let status = inst.state(name);
            let model = model_of(name);
            pb::ModelSetStatus {
                name: name.clone(),
                optional: set.optional || set.acceptance.is_some(),
                licence_required: set.acceptance.is_some(),
                licence_accepted: acceptance::is_accepted(inst.root(), name, set),
                offered: shared.catalog.offers(model),
                bytes_total: set.files.iter().map(|f| f.size).sum(),
                state: state(status.state).into(),
                reason: status.reason,
                job: inst.job(name).as_ref().map(job),
                served: loaded.iter().any(|m| m == model),
                precisions: inst
                    .precisions(name)
                    .into_iter()
                    .map(|w| precision(w).into())
                    .collect(),
                precision: inst
                    .precision(name)
                    .map_or(pb::ModelPrecision::Unspecified, precision)
                    .into(),
                precision_pending: inst.precision_pending(name),
            }
        })
        .collect();
    Ok(pb::ListModelSetsResponse { sets })
}

/// Starts the install of `set`.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for an unknown set; `FAILED_PRECONDITION` with `MODEL_NOT_OFFERED`,
/// `LICENCE_NOT_ACCEPTED` or `INSTALL_IN_PROGRESS`, or without an installer.
pub(crate) fn install(shared: &Shared, set: &str) -> Result<pb::InstallModelSetResponse, Status> {
    let inst = installer(shared)?;
    if inst.manifest().set(set).is_ok() && !shared.catalog.offers(model_of(set)) {
        return Err(status_with_reason(
            Code::FailedPrecondition,
            &format!(
                "model set `{set}` is not offered under the hosted catalog profile: its licence \
                 does not allow commercial use"
            ),
            pb::ErrorReason::ModelNotOffered,
            None,
        ));
    }
    match inst.start(set) {
        Ok((view, _detached)) => Ok(pb::InstallModelSetResponse {
            job: Some(job(&view)),
        }),
        Err(e) => Err(refused(&e)),
    }
}

/// The status a refused job start answers with.
fn refused(e: &Refused) -> Status {
    let reason = match e {
        Refused::UnknownSet(_) => return Status::invalid_argument(e.to_string()),
        Refused::Licence(_) => pb::ErrorReason::LicenceNotAccepted,
        Refused::Busy(_) | Refused::Removing => pb::ErrorReason::InstallInProgress,
        Refused::NotInstalled(_) => pb::ErrorReason::ModelNotInstalled,
        Refused::Unsupported(_) => pb::ErrorReason::PrecisionUnsupported,
    };
    status_with_reason(Code::FailedPrecondition, &e.to_string(), reason, None)
}

/// Starts serving the installed set `set` at the precision `wanted`.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for an unknown set or an unspecified precision; `FAILED_PRECONDITION` with
/// `MODEL_NOT_OFFERED`, `MODEL_NOT_INSTALLED`, `PRECISION_UNSUPPORTED` or `INSTALL_IN_PROGRESS`,
/// or without an installer.
pub(crate) fn set_precision(
    shared: &Shared,
    set: &str,
    wanted: pb::ModelPrecision,
) -> Result<pb::SetModelPrecisionResponse, Status> {
    let inst = installer(shared)?;
    let wanted = match wanted {
        pb::ModelPrecision::Fp32 => Precision::Fp32,
        pb::ModelPrecision::Fp16 => Precision::Fp16,
        pb::ModelPrecision::Int8 => Precision::Int8,
        pb::ModelPrecision::Unspecified => {
            return Err(Status::invalid_argument("a precision must be named"));
        }
    };
    if inst.manifest().set(set).is_ok() && !shared.catalog.offers(model_of(set)) {
        return Err(status_with_reason(
            Code::FailedPrecondition,
            &format!("model set `{set}` is not offered under the hosted catalog profile"),
            pb::ErrorReason::ModelNotOffered,
            None,
        ));
    }
    inst.start_precision(set, wanted)
        .map(|(view, _detached)| pb::SetModelPrecisionResponse {
            job: Some(job(&view)),
        })
        .map_err(|e| refused(&e))
}

/// Stops the install of `set`.
///
/// # Errors
///
/// `FAILED_PRECONDITION` without an installer.
pub(crate) fn cancel(shared: &Shared, set: &str) -> Result<pb::CancelModelInstallResponse, Status> {
    Ok(pb::CancelModelInstallResponse {
        found: installer(shared)?.cancel(set),
    })
}

/// Removes the optional set `set`.
///
/// # Errors
///
/// `INVALID_ARGUMENT` for an unknown set; `FAILED_PRECONDITION` with `MODEL_REQUIRED`,
/// `MODEL_IN_USE`, `INSTALL_IN_PROGRESS` or `MODEL_STORE_NOT_WRITABLE` (the files cannot be
/// removed from this store; found before the model stops being served), or without an installer;
/// `INTERNAL` when a file could not be removed after all (the model is served again).
pub(crate) async fn uninstall(
    shared: &Shared,
    set: &str,
) -> Result<pb::UninstallModelSetResponse, Status> {
    let served = shared.loaded_models();
    let reason = |e: &Kept, reason| {
        status_with_reason(Code::FailedPrecondition, &e.to_string(), reason, None)
    };
    match installer(shared)?.uninstall(set, &served).await {
        Ok(removed) => Ok(pb::UninstallModelSetResponse { removed }),
        Err(e @ Kept::UnknownSet(_)) => Err(Status::invalid_argument(e.to_string())),
        Err(e @ Kept::Required(_)) => Err(reason(&e, pb::ErrorReason::ModelRequired)),
        Err(e @ Kept::InUse(_)) => Err(reason(&e, pb::ErrorReason::ModelInUse)),
        Err(e @ Kept::Busy(_)) => Err(reason(&e, pb::ErrorReason::InstallInProgress)),
        Err(e @ Kept::NotWritable { .. }) => {
            tracing::warn!(%set, error = %e, "a model set cannot be removed from this store");
            Err(reason(&e, pb::ErrorReason::ModelStoreNotWritable))
        }
        Err(e @ Kept::Io { .. }) => {
            tracing::warn!(%set, error = %e, "a model set could not be removed");
            Err(Status::internal(e.to_string()))
        }
    }
}
