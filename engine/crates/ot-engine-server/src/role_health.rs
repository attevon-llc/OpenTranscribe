//! Per-role health: whether each configured role can serve right now, and why not.
//!
//! The engine is one process serving several roles (`text.embed`, `jobs.asr`, ...). One of them
//! failing must not take the others down, so the engine stays ready, and this module says which
//! role is degraded and why, in three places:
//!
//! - `/healthz` JSON, field `roles`: `{"<role>": {"state", "reason", "retryable", "models"}}`;
//! - `/readyz`: still 200 while the engine serves, its body naming every role that is not
//!   ready, and `/readyz?verbose` one `[+]<role> ok` / `[-]<role> <state>: <reason>` line per
//!   role (the convention of the Kubernetes API server's health endpoints,
//!   <https://kubernetes.io/docs/reference/using-api/health-checks/>);
//! - `ot_engine_role_state{role,state}`, a state set set at every scrape.
//!
//! A role is `unavailable` when it is configured and no model of it is served (a set that is not
//! provisioned), `degraded` when it serves but one of its models' last load did not succeed (or
//! one of its configured sets is missing), `ready` otherwise. A load failure is cleared by the
//! next load of that model that succeeds, so a role that recovers reads `ready` again without a
//! restart. `retryable` is true when every reason is one that asking again later may cure
//! (device memory), false when the deployment has to change (a missing file).

use std::fmt::Write as _;

use ot_engine_core::metrics::{EngineMetrics, RoleLabel, RoleStateLabel, RoleStateLabels};
use ot_engine_gpu::{ModelId, ModelRegistry, ModelState};
use serde_json::{Map, Value, json};

/// What a role is made of, as the registrations found it.
#[derive(Debug, Clone, Default)]
struct RoleEntry {
    /// The registry models that serve it.
    models: Vec<ModelId>,
    /// Why a configured part of it is not served.
    missing: Vec<String>,
}

/// The configured roles and their models, filled by the registrations.
#[derive(Debug, Clone, Default)]
pub struct RoleSet {
    roles: Vec<(RoleLabel, RoleEntry)>,
}

impl RoleSet {
    fn entry(&mut self, role: RoleLabel) -> &mut RoleEntry {
        let at = match self.roles.iter().position(|(r, _)| *r == role) {
            Some(at) => at,
            None => {
                self.roles.push((role, RoleEntry::default()));
                self.roles.len() - 1
            }
        };
        &mut self.roles[at].1
    }

    /// `role` is served, by the registry model `model` among others.
    pub(crate) fn served_by(&mut self, role: RoleLabel, model: &str) {
        let id = ModelId::new(model);
        let entry = self.entry(role);
        if !entry.models.contains(&id) {
            entry.models.push(id);
        }
    }

    /// `role` is served without a registry model (a host splitter, a CPU pipeline).
    pub(crate) fn served(&mut self, role: RoleLabel) {
        self.entry(role);
    }

    /// A configured part of `role` is not served, for `reason`.
    pub(crate) fn missing(&mut self, role: RoleLabel, reason: impl Into<String>) {
        self.entry(role).missing.push(reason.into());
    }
}

/// One role's state.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct RoleReport {
    /// The role.
    pub role: RoleLabel,
    /// Ready, degraded or unavailable.
    pub state: RoleStateLabel,
    /// Why it is not ready.
    pub reason: Option<String>,
    /// Whether asking again later may succeed without a change to the deployment.
    pub retryable: bool,
    /// The registry models that serve it.
    pub models: Vec<String>,
}

/// The roles of a serving engine and the registry their models load through.
#[derive(Debug, Clone, Default)]
pub struct RoleHealth {
    set: RoleSet,
    registry: Option<ModelRegistry>,
}

impl RoleHealth {
    /// The health of `set`, reading model failures from `registry` (the card's, when there is
    /// one).
    #[must_use]
    pub(crate) fn new(set: RoleSet, registry: Option<ModelRegistry>) -> Self {
        Self { set, registry }
    }

    /// Every configured role's state, in registration order.
    #[must_use]
    pub(crate) fn report(&self) -> Vec<RoleReport> {
        let health = self
            .registry
            .as_ref()
            .map(ModelRegistry::health)
            .unwrap_or_default();
        self.set
            .roles
            .iter()
            .map(|(role, entry)| {
                let failing: Vec<_> = entry
                    .models
                    .iter()
                    .filter_map(|id| {
                        let (_, h) = health.iter().find(|(m, _)| m == id)?;
                        let failure = h.failure.as_ref()?;
                        (h.state != ModelState::Ready).then_some((id, failure))
                    })
                    .collect();
                let mut reasons: Vec<String> = failing
                    .iter()
                    .map(|(id, f)| format!("{id}: {}: {}", f.reason, f.message))
                    .collect();
                reasons.extend(entry.missing.iter().cloned());
                let state = if entry.models.is_empty() && !entry.missing.is_empty() {
                    RoleStateLabel::Unavailable
                } else if reasons.is_empty() {
                    RoleStateLabel::Ready
                } else {
                    RoleStateLabel::Degraded
                };
                RoleReport {
                    role: *role,
                    state,
                    reason: (!reasons.is_empty()).then(|| reasons.join("; ")),
                    retryable: entry.missing.is_empty()
                        && failing.iter().all(|(_, f)| f.reason.retryable()),
                    models: entry.models.iter().map(|m| m.as_str().to_owned()).collect(),
                }
            })
            .collect()
    }

    /// `/healthz`'s `roles` object.
    #[must_use]
    pub(crate) fn json(reports: &[RoleReport]) -> Value {
        let roles: Map<String, Value> = reports
            .iter()
            .map(|r| {
                (
                    r.role.as_str().to_owned(),
                    json!({
                        "state": r.state.as_str(),
                        "reason": r.reason,
                        "retryable": r.retryable,
                        "models": r.models,
                    }),
                )
            })
            .collect();
        Value::Object(roles)
    }

    /// The roles that are not ready, for `/readyz`'s body; `None` when every role is.
    #[must_use]
    pub(crate) fn summary(reports: &[RoleReport]) -> Option<String> {
        let not_ready: Vec<String> = reports
            .iter()
            .filter(|r| r.state != RoleStateLabel::Ready)
            .map(|r| format!("{} {}", r.role.as_str(), r.state.as_str()))
            .collect();
        (!not_ready.is_empty()).then(|| not_ready.join(", "))
    }

    /// `/readyz?verbose`: one line per role.
    #[must_use]
    pub(crate) fn verbose(reports: &[RoleReport]) -> String {
        let mut out = String::new();
        for r in reports {
            let _ = match (&r.state, &r.reason) {
                (RoleStateLabel::Ready, _) | (_, None) => {
                    writeln!(out, "[+]{} ok", r.role.as_str())
                }
                (state, Some(reason)) => {
                    writeln!(out, "[-]{} {}: {reason}", r.role.as_str(), state.as_str())
                }
            };
        }
        out
    }

    /// Sets `ot_engine_role_state{role,state}` from `reports`.
    pub(crate) fn export(reports: &[RoleReport], metrics: &EngineMetrics) {
        for r in reports {
            for &state in RoleStateLabel::ALL {
                metrics
                    .role_state
                    .get_or_create(&RoleStateLabels {
                        role: r.role,
                        state,
                    })
                    .set(i64::from(state == r.state));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Duration;

    use ot_engine_core::metrics::RoleLabel;
    use ot_engine_gpu::fake::FakeProbe;
    use ot_engine_gpu::{
        EvictingGovernor, Lease, LoadError, LoadedModel, ModelLoader, ModelSpec, RegistrySettings,
        Residency, SystemClock, VramBudget,
    };

    use super::*;

    struct Model;
    impl LoadedModel for Model {
        fn as_any(&self) -> &dyn std::any::Any {
            self
        }
    }

    /// Runs out of device memory until `fits` is set.
    struct Loader {
        fits: Arc<AtomicBool>,
    }
    impl ModelLoader for Loader {
        fn weights_bytes(&self) -> u64 {
            1 << 20
        }
        fn workspace_bytes(&self, _class: u32) -> u64 {
            0
        }
        fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
            if self.fits.load(Ordering::SeqCst) {
                Ok(Arc::new(Model))
            } else {
                Err(LoadError::OutOfMemory)
            }
        }
        fn unload(&self, _model: Arc<dyn LoadedModel>) {}
    }

    fn registry(fits: &Arc<AtomicBool>) -> ModelRegistry {
        let budget = VramBudget {
            vram_budget_mb: 1_000,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gov = Arc::new(
            EvictingGovernor::new(budget, Arc::new(FakeProbe::new(1 << 40, 1 << 40))).unwrap(),
        );
        let settings = RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::ZERO,
            load_order: Vec::new(),
        };
        let reg = ModelRegistry::new(gov, Arc::new(SystemClock), settings);
        reg.register(ModelSpec {
            id: ModelId::new("embed-minilm-l6"),
            residency: Residency::Lazy,
            loader: Arc::new(Loader {
                fits: Arc::clone(fits),
            }),
        })
        .unwrap();
        reg
    }

    fn roles() -> RoleSet {
        let mut set = RoleSet::default();
        set.served_by(RoleLabel::TextEmbed, "embed-minilm-l6");
        set.served(RoleLabel::TextEmbed);
        set.served(RoleLabel::JobsDiarize);
        set.missing(
            RoleLabel::TextClassify,
            "toxicity-en: cannot load tokenizer.json",
        );
        set
    }

    /// The embedder could not load for hours while `/readyz` said plain "ready". Its
    /// role now reads degraded (retryable), the unprovisioned toxicity role unavailable (not
    /// retryable), and the embedder's role is ready again once a load succeeds.
    #[test]
    fn a_role_whose_model_cannot_load_is_degraded_until_it_loads() {
        let fits = Arc::new(AtomicBool::new(false));
        let reg = registry(&fits);
        let health = RoleHealth::new(roles(), Some(reg.clone()));
        let state = |h: &RoleHealth, role| {
            h.report()
                .into_iter()
                .find(|r| r.role == role)
                .map(|r| (r.state, r.retryable, r.reason))
                .unwrap()
        };
        assert_eq!(
            state(&health, RoleLabel::TextEmbed),
            (RoleStateLabel::Ready, true, None)
        );
        assert!(
            reg.acquire(&ModelId::new("embed-minilm-l6"), reg.now())
                .is_err()
        );
        let (embed, retryable, reason) = state(&health, RoleLabel::TextEmbed);
        assert_eq!((embed, retryable), (RoleStateLabel::Degraded, true));
        assert!(reason.unwrap().contains("embed-minilm-l6: out_of_memory"));
        let (classify, retryable, _) = state(&health, RoleLabel::TextClassify);
        assert_eq!((classify, retryable), (RoleStateLabel::Unavailable, false));
        assert_eq!(
            state(&health, RoleLabel::JobsDiarize).0,
            RoleStateLabel::Ready
        );

        let reports = health.report();
        let json = RoleHealth::json(&reports);
        assert_eq!(json["text.embed"]["state"], "degraded");
        assert_eq!(json["text.embed"]["models"][0], "embed-minilm-l6");
        assert_eq!(json["text.classify"]["state"], "unavailable");
        assert_eq!(
            RoleHealth::summary(&reports).as_deref(),
            Some("text.embed degraded, text.classify unavailable")
        );
        let verbose = RoleHealth::verbose(&reports);
        assert!(verbose.contains("[-]text.embed degraded: embed-minilm-l6: out_of_memory"));
        assert!(verbose.contains("[+]jobs.diarize ok"));

        let metrics = EngineMetrics::default();
        RoleHealth::export(&reports, &metrics);
        let text = metrics.render().unwrap();
        assert!(text.contains("ot_engine_role_state{role=\"text.embed\",state=\"degraded\"} 1"));
        assert!(text.contains("ot_engine_role_state{role=\"text.embed\",state=\"ready\"} 0"));

        fits.store(true, Ordering::SeqCst);
        reg.acquire(&ModelId::new("embed-minilm-l6"), reg.now())
            .map(drop)
            .unwrap();
        assert_eq!(
            state(&health, RoleLabel::TextEmbed),
            (RoleStateLabel::Ready, true, None)
        );
        assert_eq!(
            RoleHealth::summary(&health.report()).as_deref(),
            Some("text.classify unavailable")
        );
    }
}
