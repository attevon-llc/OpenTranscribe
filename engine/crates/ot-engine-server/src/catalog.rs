//! The catalog profile in force: which models a job may name.
//!
//! The Python catalog (`backend/app/core/local_asr_catalog.py`, `offered_models`) offers every
//! model under `self_hosted` and only commercially usable ones with word times under `hosted`.
//! The API enforces that before it dispatches; this is the same rule on the engine, so a client
//! that skips the API (the OpenAI-compatible facade, a stale request) is held to it as well. The
//! descriptors it reads are the ones the Python catalog generates, so the two never keep separate
//! lists.

use ot_engine_asr::{DescriptorError, Descriptors};
use ot_engine_config::CatalogProfile;
use ot_engine_proto::v1 as pb;
use tonic::{Code, Status};

use crate::grpc::status::status_with_reason;

/// A model the profile in force does not offer.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error(
    "model {model:?} is not offered under the hosted catalog profile: its licence does not allow commercial use"
)]
pub(crate) struct NotOffered {
    /// The model as the client named it.
    pub model: String,
}

impl NotOffered {
    /// `FAILED_PRECONDITION` with reason `MODEL_NOT_OFFERED`.
    #[must_use]
    pub(crate) fn status(&self) -> Status {
        status_with_reason(
            Code::FailedPrecondition,
            &self.to_string(),
            pb::ErrorReason::ModelNotOffered,
            None,
        )
    }
}

/// The engine's catalog floor over the model descriptors compiled into the binary.
#[derive(Debug, Clone)]
pub struct CatalogPolicy {
    floor: CatalogProfile,
    descriptors: Descriptors,
}

impl CatalogPolicy {
    /// The policy of `[catalog] profile = floor`.
    ///
    /// # Errors
    ///
    /// [`DescriptorError`] when the embedded descriptors do not parse (a test keeps them valid).
    pub(crate) fn new(floor: CatalogProfile) -> Result<Self, DescriptorError> {
        Ok(Self {
            floor,
            descriptors: Descriptors::embedded()?,
        })
    }

    /// Whether the floor alone offers `model`: what a listing may advertise.
    #[must_use]
    pub(crate) fn offers(&self, model: &str) -> bool {
        self.check(pb::CatalogProfile::Unspecified, model).is_ok()
    }

    /// Whether `model` may run for a job that asks for `job`. The floor and the job's own
    /// profile combine to the stricter one. An empty name is the family's default, which the
    /// engine's own configuration chose; a name no descriptor knows is left to the recogniser,
    /// which refuses what it does not serve.
    ///
    /// # Errors
    ///
    /// [`NotOffered`] when `hosted` is in force and the model's licence is not commercial.
    pub(crate) fn check(&self, job: pb::CatalogProfile, model: &str) -> Result<(), NotOffered> {
        let hosted = self.floor == CatalogProfile::Hosted || job == pb::CatalogProfile::Hosted;
        if !hosted || model.is_empty() {
            return Ok(());
        }
        let known = self
            .descriptors
            .by_engine_id(model)
            .or_else(|_| self.descriptors.by_catalog_id(model));
        match known {
            Ok(d) if !d.offered_when_hosted() => Err(NotOffered {
                model: model.to_owned(),
            }),
            _ => Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RESTRICTED: &str = "whisper-crisperwhisper";

    fn policy(floor: CatalogProfile) -> CatalogPolicy {
        CatalogPolicy::new(floor).unwrap()
    }

    #[test]
    fn a_self_hosted_engine_offers_everything() {
        let p = policy(CatalogProfile::SelfHosted);
        assert!(p.check(pb::CatalogProfile::Unspecified, RESTRICTED).is_ok());
        assert!(p.check(pb::CatalogProfile::SelfHosted, RESTRICTED).is_ok());
    }

    #[test]
    fn hosted_refuses_what_the_descriptor_says_is_not_commercial() {
        let hosted = policy(CatalogProfile::Hosted);
        let refused = hosted
            .check(pb::CatalogProfile::Unspecified, RESTRICTED)
            .unwrap_err();
        assert_eq!(refused.model, RESTRICTED);
        let by_job = policy(CatalogProfile::SelfHosted);
        assert!(
            by_job
                .check(pb::CatalogProfile::Hosted, RESTRICTED)
                .is_err()
        );
        assert!(
            by_job
                .check(
                    pb::CatalogProfile::Hosted,
                    "nyrahealth/faster_CrisperWhisper"
                )
                .is_err(),
            "the catalog id names the same model"
        );
    }

    #[test]
    fn a_job_never_loosens_the_floor() {
        let hosted = policy(CatalogProfile::Hosted);
        assert!(
            hosted
                .check(pb::CatalogProfile::SelfHosted, RESTRICTED)
                .is_err()
        );
    }

    #[test]
    fn hosted_offers_commercial_models_and_leaves_unknown_names_to_the_recogniser() {
        let hosted = policy(CatalogProfile::Hosted);
        for ok in [
            "whisper-large-v3-turbo",
            "parakeet-tdt-0_6b-v3",
            "",
            "no-such-model",
        ] {
            assert!(hosted.check(pb::CatalogProfile::Hosted, ok).is_ok(), "{ok}");
        }
    }

    #[test]
    fn the_refusal_carries_the_reason_a_client_keys_on() {
        let status = NotOffered { model: "m".into() }.status();
        assert_eq!(status.code(), Code::FailedPrecondition);
        assert_eq!(
            tonic_types::StatusExt::get_details_error_info(&status)
                .unwrap()
                .reason,
            "ERROR_REASON_MODEL_NOT_OFFERED"
        );
    }
}
