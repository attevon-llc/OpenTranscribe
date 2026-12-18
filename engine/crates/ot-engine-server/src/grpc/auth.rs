//! The gRPC side of the internal secret: a tonic interceptor (tonic's documented
//! `InterceptorLayer`), applied to every service of the server, health included.

use tonic::service::Interceptor;
use tonic::{Request, Status};

use crate::secret::{AUTHORIZATION, Secret};

/// Refuses a call whose `authorization` metadata is not `Bearer <secret>`.
#[derive(Debug, Clone)]
pub(crate) struct RequireSecret {
    secret: Secret,
}

impl RequireSecret {
    /// An interceptor for `secret`.
    #[must_use]
    pub(crate) const fn new(secret: Secret) -> Self {
        Self { secret }
    }
}

impl Interceptor for RequireSecret {
    fn call(&mut self, request: Request<()>) -> Result<Request<()>, Status> {
        let header = request
            .metadata()
            .get(AUTHORIZATION)
            .map(tonic::metadata::MetadataValue::as_bytes);
        if self.secret.accepts(header) {
            Ok(request)
        } else {
            // The presented value is never logged, right or wrong.
            tracing::warn!(
                present = header.is_some(),
                "refused a gRPC call without the internal secret"
            );
            Err(Status::unauthenticated("missing or wrong internal secret"))
        }
    }
}
