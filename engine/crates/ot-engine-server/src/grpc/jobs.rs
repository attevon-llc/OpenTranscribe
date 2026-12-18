//! The `JobsService`: Submit (stream, idempotent on `job_id`), Cancel, Get (stream), Forget, Holdings.

use std::collections::{HashSet, VecDeque};
use std::pin::Pin;
use std::sync::Arc;

use futures_util::Stream;
use ot_engine_core::registry::{JobEvent, Subscription};
use ot_engine_core::{EngineError, JobId, UserMessage};
use ot_engine_proto::v1 as pb;
use tonic::{Code, Request, Response, Status};

use super::convert::{job_spec, uuid_field, wire_events};
use super::status::{status_with_reason, to_status};
use crate::state::{Jobs, Shared};
use crate::trace_context;

/// The stream `JobsService.Submit` answers with.
pub(crate) type SubmitEvents =
    Pin<Box<dyn Stream<Item = Result<pb::SubmitResponse, Status>> + Send>>;
/// The stream `JobsService.Get` answers with.
pub(crate) type GetEvents = Pin<Box<dyn Stream<Item = Result<pb::GetResponse, Status>> + Send>>;

/// Most files one `Holdings` call may ask about.
pub(crate) const MAX_HOLDINGS_REFS: usize = 1000;

/// The `JobsService`.
#[derive(Debug, Clone)]
pub(crate) struct JobsService {
    shared: Arc<Shared>,
}

impl JobsService {
    /// The service over the shared state.
    #[must_use]
    pub(crate) const fn new(shared: Arc<Shared>) -> Self {
        Self { shared }
    }

    fn status(&self, e: &EngineError) -> Status {
        to_status(e, &self.shared.readiness.state())
    }

    fn jobs(&self) -> Result<&Jobs, Status> {
        self.shared.jobs.as_ref().ok_or_else(|| {
            status_with_reason(
                Code::FailedPrecondition,
                "no job pipeline is registered in this engine",
                pb::ErrorReason::Unspecified,
                None,
            )
        })
    }

    fn job_id(&self, value: &str) -> Result<JobId, Status> {
        uuid_field("job_id", value)
            .map(JobId)
            .map_err(|e| self.status(&e))
    }
}

/// Streams a subscription as wire events. Dropping the stream (the client went away) drops the
/// subscription only; the job keeps running and a later Submit reattaches.
fn event_stream(sub: Subscription<pb::JobResult>, shared: Arc<Shared>) -> SubmitEvents {
    Box::pin(futures_util::stream::unfold(
        (sub, VecDeque::new(), shared),
        |(mut sub, mut pending, shared)| async move {
            loop {
                if let Some(e) = pending.pop_front() {
                    let e = pb::SubmitResponse { event: Some(e) };
                    return Some((Ok(e), (sub, pending, shared)));
                }
                let ev = sub.next().await?;
                pending.extend(wire_events(
                    &ev,
                    shared.result_chunk_bytes,
                    &shared.readiness.state(),
                ));
            }
        },
    ))
}

#[tonic::async_trait]
impl pb::jobs_service_server::JobsService for JobsService {
    type SubmitStream = SubmitEvents;
    type GetStream = GetEvents;

    async fn submit(
        &self,
        request: Request<pb::SubmitRequest>,
    ) -> Result<Response<SubmitEvents>, Status> {
        let metadata = request.metadata().clone();
        let req = request.into_inner();
        self.shared.features.require(&req.required_features)?;
        let model = req.asr.as_ref().map_or("", |a| a.model.as_str());
        self.shared
            .catalog
            .check(req.catalog_profile(), model)
            .map_err(|e| e.status())?;
        let spec = job_spec(&req).map_err(|e| self.status(&e))?;
        let jobs = self.jobs()?;
        // The job's span (a child of the caller's trace when the request carries one) is the
        // current span while the registry admits the job, so every stage run joins it.
        let span = trace_context::job_span(&metadata, spec.id, spec.class);
        let _entered = span.enter();
        tracing::info!(job_id = %spec.id, file_ref = %spec.file_ref, class = %spec.class, "submit");
        let sub = jobs.submit(spec, req).map_err(|e| self.status(&e))?;
        Ok(Response::new(event_stream(sub, Arc::clone(&self.shared))))
    }

    async fn cancel(
        &self,
        request: Request<pb::CancelRequest>,
    ) -> Result<Response<pb::CancelResponse>, Status> {
        let id = self.job_id(&request.get_ref().job_id)?;
        let found = self.shared.jobs.as_ref().is_some_and(|j| j.cancel(id));
        tracing::info!(job_id = %id, found, "cancel");
        Ok(Response::new(pb::CancelResponse { found }))
    }

    async fn get(&self, request: Request<pb::GetRequest>) -> Result<Response<GetEvents>, Status> {
        let id = self.job_id(&request.get_ref().job_id)?;
        let event: JobEvent<pb::JobResult> = self
            .jobs()?
            .peek(id)
            .ok_or_else(|| Status::not_found(format!("job {id} is not known to this engine")))?;
        let events = wire_events(
            &event,
            self.shared.result_chunk_bytes,
            &self.shared.readiness.state(),
        );
        Ok(Response::new(Box::pin(futures_util::stream::iter(
            events
                .into_iter()
                .map(|event| Ok(pb::GetResponse { event: Some(event) })),
        ))))
    }

    async fn forget(
        &self,
        request: Request<pb::ForgetRequest>,
    ) -> Result<Response<pb::ForgetResponse>, Status> {
        let file_ref =
            uuid_field("file_ref", &request.get_ref().file_ref).map_err(|e| self.status(&e))?;
        let report = self
            .shared
            .jobs
            .as_ref()
            .map(|j| j.forget(file_ref))
            .unwrap_or_default();
        tracing::info!(%file_ref, results = report.results_dropped, files = report.files_removed, "forget");
        Ok(Response::new(pb::ForgetResponse {
            results_dropped: report.results_dropped,
            journal_entries_dropped: 0,
            spool_files_removed: report.files_removed,
        }))
    }

    async fn holdings(
        &self,
        request: Request<pb::HoldingsRequest>,
    ) -> Result<Response<pb::HoldingsResponse>, Status> {
        let refs = &request.get_ref().file_refs;
        if refs.len() > MAX_HOLDINGS_REFS {
            return Err(
                self.status(&EngineError::InvalidArgument(UserMessage(format!(
                    "at most {MAX_HOLDINGS_REFS} file_refs per call"
                )))),
            );
        }
        let file_refs = refs
            .iter()
            .map(|r| uuid_field("file_refs", r))
            .collect::<Result<HashSet<_>, _>>()
            .map_err(|e| self.status(&e))?;
        let report = self
            .shared
            .jobs
            .as_ref()
            .map(|j| j.holdings(&file_refs))
            .unwrap_or_default();
        Ok(Response::new(pb::HoldingsResponse {
            results_held: report.results_held,
            spool_files_held: report.files_held,
            jobs_running: report.jobs_running,
        }))
    }
}
