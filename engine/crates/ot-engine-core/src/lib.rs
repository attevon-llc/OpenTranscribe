//! Jobs, admission, class queue, stage DAG, cancellation, metrics, transfer meter and
//! readiness; no GPU, tonic or axum types (the layering test in `ot-engine-server` checks).
//!
//! Wave-1 plan §2.3 (the types other lanes code against) and §5 (behaviour). The server crate
//! wires these to gRPC and HTTP; model crates implement [`stage::Stage`] and build
//! [`dag::Pipeline`]s from them.

#![forbid(unsafe_code)]

pub mod admission;
pub mod class;
pub mod dag;
pub mod error;
pub mod gpu_guard;
pub mod job;
pub mod live_metrics;
mod metric_labels;
pub mod metrics;
pub mod queue;
pub mod readiness;
pub mod registry;
pub mod stage;
pub mod transfer;

pub use admission::{Admission, AdmissionLimits, Permit, PermitHold, RejectReason, Rejection};
pub use class::{AudioSeconds, Class, FairnessKey};
pub use error::{EngineError, StageError, UserMessage};
pub use job::{JobCtx, JobId, JobMeter, JobSpec, Progress, ProgressTx};
pub use queue::{ClassQueue, QueueConfig, QueueFull, Queued};
pub use readiness::{FaultLatch, Readiness, ReadyState};
pub use stage::{Stage, StageName};
