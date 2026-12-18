//! `POST /v1/audio/transcriptions`: OpenAI's "Create transcription" over the engine's job
//! service, so the backend's `openai_compatible` provider (and any OpenAI client) can point at
//! the engine.
//!
//! - The multipart `file` field is streamed to a file in `openai.upload_dir` as it arrives, in
//!   chunks, and refused with 413 once it passes `openai.max_upload_bytes`; it is never held in
//!   memory. The file is created `0600` and removed when the request ends, however it ends.
//! - The recording is then submitted as a job with `source.scratch_path` through the registry
//!   `Jobs.Submit` uses: the same admission, class queues, deadline and pipeline. A client that
//!   goes away cancels its job.
//! - Fields: `model` (a model this engine serves, or `whisper-1` for its default), `language`,
//!   `prompt` (Whisper's initial prompt), `response_format` (`json`, `text`, `srt`,
//!   `verbose_json`, `vtt`, `diarized_json`), `timestamp_granularities[]` (`word`, `segment`),
//!   `temperature` (accepted, not used: the engine decodes with its own fallback schedule),
//!   `diarize` (an extension: speakers on `verbose_json` segments), `stream` (`false` only).
//!   Any other field is a 400, as on every engine route.
//! - Errors are OpenAI's error object; a full queue is 429 with `Retry-After`.
//!
//! Docs: <https://platform.openai.com/docs/api-reference/audio/createTranscription>,
//! <https://docs.rs/axum/0.8.9/axum/extract/struct.Multipart.html>,
//! <https://docs.rs/axum/0.8.9/axum/extract/struct.DefaultBodyLimit.html>.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use axum::Router;
use axum::extract::multipart::{Field, MultipartError};
use axum::extract::{DefaultBodyLimit, Multipart, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::response::{IntoResponse, Json, Response};
use axum::routing::post;
use ot_engine_core::registry::{JobEvent, Terminal};
use ot_engine_core::{Class, EngineError, JobId};
use ot_engine_proto::v1 as pb;
use tokio::io::AsyncWriteExt;

use super::errors::Failure;
use super::formats::{self, Format};
use crate::grpc::convert::job_spec;
use crate::http::class_of;
use crate::state::{Jobs, Shared};

/// The alias OpenAI clients send by default; it names the engine's default Whisper model.
pub(crate) const DEFAULT_ALIAS: &str = "whisper-1";
/// Longest text field, bytes.
const MAX_FIELD_BYTES: usize = 64 * 1024;
/// Most fields in one request.
const MAX_FIELDS: usize = 32;
/// Room for the form's other fields and boundaries above the file cap.
const FORM_SLACK: u64 = 1024 * 1024;

/// The facade's configuration and the state it submits through.
pub(crate) struct Facade {
    /// The engine's shared state (the job registry).
    pub shared: Arc<Shared>,
    /// `openai.upload_dir`.
    pub upload_dir: PathBuf,
    /// `openai.max_upload_bytes`.
    pub max_upload_bytes: u64,
    /// The speech recognition models this engine serves; the first is the default.
    pub models: Vec<String>,
}

impl std::fmt::Debug for Facade {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Facade")
            .field("upload_dir", &self.upload_dir)
            .field("max_upload_bytes", &self.max_upload_bytes)
            .field("models", &self.models)
            .finish_non_exhaustive()
    }
}

impl Facade {
    /// Whether the route is mounted: the engine serves a recogniser and runs jobs.
    #[must_use]
    pub(crate) fn serves(&self) -> bool {
        !self.models.is_empty() && self.shared.jobs.is_some()
    }

    /// Creates `openai.upload_dir` when the route is mounted.
    ///
    /// # Errors
    ///
    /// The directory cannot be created.
    pub(crate) async fn prepare(&self) -> Result<(), crate::routes::RouteError> {
        if !self.serves() {
            return Ok(());
        }
        tokio::fs::create_dir_all(&self.upload_dir)
            .await
            .map_err(|e| {
                format!(
                    "cannot create openai.upload_dir {}: {e}",
                    self.upload_dir.display()
                )
                .into()
            })
    }
}

/// The route; mounted only when the engine serves a recogniser.
pub(crate) fn router(facade: Facade) -> Router {
    if !facade.serves() {
        return Router::new();
    }
    let limit =
        usize::try_from(facade.max_upload_bytes.saturating_add(FORM_SLACK)).unwrap_or(usize::MAX);
    Router::new()
        .route("/v1/audio/transcriptions", post(transcriptions))
        .layer(DefaultBodyLimit::max(limit))
        .with_state(Arc::new(facade))
}

/// The form, once the file is on disk.
#[derive(Debug, Default)]
struct Form {
    upload: Option<Upload>,
    fields: BTreeMap<String, Vec<String>>,
}

/// The parsed request.
#[derive(Debug)]
struct Ask {
    model: String,
    language: String,
    prompt: String,
    format: Format,
    words: bool,
    diarize: bool,
}

/// A spooled upload, removed when dropped.
#[derive(Debug)]
struct Upload {
    path: PathBuf,
}

impl Drop for Upload {
    fn drop(&mut self) {
        let path = std::mem::take(&mut self.path);
        // Unlinking is file I/O: on the blocking pool, never on a runtime worker.
        if let Ok(rt) = tokio::runtime::Handle::try_current() {
            rt.spawn_blocking(move || {
                if let Err(e) = std::fs::remove_file(&path)
                    && e.kind() != std::io::ErrorKind::NotFound
                {
                    tracing::warn!(error = %e, "an upload was not removed");
                }
            });
        }
    }
}

/// Cancels the job when the request ends before its result (the client went away).
struct CancelOnDrop<'a> {
    jobs: &'a Jobs,
    id: JobId,
    armed: bool,
}

impl Drop for CancelOnDrop<'_> {
    fn drop(&mut self) {
        if self.armed {
            self.jobs.cancel(self.id);
        }
    }
}

fn multipart_failure(e: &MultipartError) -> Failure {
    let status = e.status();
    if status == StatusCode::PAYLOAD_TOO_LARGE {
        return Failure::too_large("the request is larger than openai.max_upload_bytes");
    }
    Failure::bad(format!(
        "the multipart body cannot be read: {}",
        e.body_text()
    ))
}

/// A file name for the upload: a fresh id, with the client's extension when it is short and
/// plain (the decoder probes the content; the extension only helps a human reading the spool).
fn spool_name(client_name: Option<&str>) -> String {
    let ext = client_name
        .and_then(|n| Path::new(n).extension())
        .and_then(|e| e.to_str())
        .filter(|e| e.len() <= 8 && e.chars().all(|c| c.is_ascii_alphanumeric()))
        .map(str::to_ascii_lowercase);
    let id = uuid::Uuid::new_v4();
    ext.map_or_else(|| format!("{id}.upload"), |e| format!("{id}.{e}"))
}

async fn spool(dir: &Path, mut field: Field<'_>, cap: u64) -> Result<Upload, Failure> {
    let upload = Upload {
        path: dir.join(spool_name(field.file_name())),
    };
    let mut options = tokio::fs::OpenOptions::new();
    options.write(true).create_new(true).mode(0o600);
    let mut file = options
        .open(&upload.path)
        .await
        .map_err(|e| Failure::internal(format!("the upload cannot be spooled: {e}")))?;
    let mut written: u64 = 0;
    while let Some(chunk) = field.chunk().await.map_err(|e| multipart_failure(&e))? {
        written = written.saturating_add(u64::try_from(chunk.len()).unwrap_or(u64::MAX));
        if written > cap {
            return Err(Failure::too_large(format!(
                "the file is larger than openai.max_upload_bytes ({cap} bytes)"
            )));
        }
        file.write_all(&chunk)
            .await
            .map_err(|e| Failure::internal(format!("the upload cannot be spooled: {e}")))?;
    }
    file.flush()
        .await
        .map_err(|e| Failure::internal(format!("the upload cannot be spooled: {e}")))?;
    if written == 0 {
        return Err(Failure::bad("the file is empty"));
    }
    Ok(upload)
}

async fn read_form(f: &Facade, mut multipart: Multipart) -> Result<Form, Failure> {
    let mut form = Form::default();
    let mut count = 0;
    while let Some(field) = multipart
        .next_field()
        .await
        .map_err(|e| multipart_failure(&e))?
    {
        count += 1;
        if count > MAX_FIELDS {
            return Err(Failure::bad(format!("more than {MAX_FIELDS} form fields")));
        }
        let name = field.name().unwrap_or_default().to_owned();
        if name == "file" {
            if form.upload.is_some() {
                return Err(Failure::param("file", "send one file"));
            }
            form.upload = Some(spool(&f.upload_dir, field, f.max_upload_bytes).await?);
            continue;
        }
        let bytes = field.bytes().await.map_err(|e| multipart_failure(&e))?;
        if bytes.len() > MAX_FIELD_BYTES {
            return Err(Failure::param(&name, "the field is too long"));
        }
        let text = String::from_utf8(bytes.to_vec())
            .map_err(|_| Failure::param(&name, "the field is not UTF-8"))?;
        form.fields.entry(name).or_default().push(text);
    }
    Ok(form)
}

fn one<'a>(
    fields: &'a BTreeMap<String, Vec<String>>,
    name: &str,
) -> Result<Option<&'a str>, Failure> {
    match fields.get(name).map(Vec::as_slice) {
        None | Some([]) => Ok(None),
        Some([v]) => Ok(Some(v.as_str())),
        Some(_) => Err(Failure::param(name, "is given more than once")),
    }
}

fn flag(fields: &BTreeMap<String, Vec<String>>, name: &str) -> Result<bool, Failure> {
    match one(fields, name)? {
        None | Some("false") => Ok(false),
        Some("true") => Ok(true),
        Some(other) => Err(Failure::param(
            name,
            &format!("must be true or false, not {other:?}"),
        )),
    }
}

const KNOWN: [&str; 8] = [
    "model",
    "language",
    "prompt",
    "response_format",
    "temperature",
    "timestamp_granularities[]",
    "diarize",
    "stream",
];

fn ask(f: &Facade, fields: &BTreeMap<String, Vec<String>>) -> Result<Ask, Failure> {
    if let Some(unknown) = fields.keys().find(|k| !KNOWN.contains(&k.as_str())) {
        return Err(Failure::param(unknown, "is not a field this server reads"));
    }
    let requested = one(fields, "model")?.ok_or_else(|| Failure::param("model", "is required"))?;
    let model = if requested == DEFAULT_ALIAS {
        f.models.first().cloned().unwrap_or_default()
    } else if f.models.iter().any(|m| m == requested) {
        requested.to_owned()
    } else {
        return Err(Failure::model_not_found(requested, &f.models));
    };
    f.shared
        .catalog
        .check(pb::CatalogProfile::Unspecified, &model)
        .map_err(|e| Failure::model_not_offered(&e))?;
    let format = match one(fields, "response_format")? {
        None => Format::Json,
        Some(v) => Format::parse(v).ok_or_else(|| {
            Failure::param(
                "response_format",
                &format!("{v:?} is not one of json, text, srt, verbose_json, vtt, diarized_json"),
            )
        })?,
    };
    let mut words = false;
    for g in fields
        .get("timestamp_granularities[]")
        .into_iter()
        .flatten()
    {
        match g.as_str() {
            "word" => words = true,
            "segment" => {}
            other => {
                return Err(Failure::param(
                    "timestamp_granularities[]",
                    &format!("{other:?} is not word or segment"),
                ));
            }
        }
    }
    if let Some(t) = one(fields, "temperature")?
        && !t.parse::<f64>().is_ok_and(|t| (0.0..=1.0).contains(&t))
    {
        return Err(Failure::param(
            "temperature",
            "must be a number from 0 to 1",
        ));
    }
    if flag(fields, "stream")? {
        return Err(Failure::param(
            "stream",
            "streaming is not served; send false",
        ));
    }
    let diarize = flag(fields, "diarize")? || format == Format::DiarizedJson;
    Ok(Ask {
        model,
        language: one(fields, "language")?.unwrap_or_default().to_owned(),
        prompt: one(fields, "prompt")?.unwrap_or_default().to_owned(),
        format,
        words,
        diarize,
    })
}

fn job_request(ask: &Ask, path: &Path, class: Class) -> pb::SubmitRequest {
    let priority = match class {
        Class::Bulk => pb::Priority::Bulk,
        Class::Backfill => pb::Priority::Backfill,
        _ => pb::Priority::Interactive,
    };
    let mut required = vec!["jobs.asr".to_owned()];
    if ask.diarize {
        required.push("jobs.diarize".to_owned());
    }
    pb::SubmitRequest {
        job_id: uuid::Uuid::new_v4().to_string(),
        file_ref: uuid::Uuid::new_v4().to_string(),
        source: Some(pb::Source {
            location: Some(pb::source::Location::ScratchPath(
                path.display().to_string(),
            )),
        }),
        asr: Some(pb::AsrOptions {
            family: pb::AsrFamily::Auto.into(),
            model: ask.model.clone(),
            on_unsupported: pb::OnUnsupported::Fail.into(),
            language: ask.language.clone(),
            task: pb::AsrTask::Transcribe.into(),
            vad: Some(pb::Vad {
                enabled: true,
                ..Default::default()
            }),
            initial_prompt: ask.prompt.clone(),
            word_timestamps: true,
            ..Default::default()
        }),
        diarization: Some(pb::DiarizationOptions {
            enabled: ask.diarize,
            ..Default::default()
        }),
        priority: priority.into(),
        required_features: required,
        ..Default::default()
    }
}

async fn run(f: &Facade, headers: &HeaderMap, multipart: Multipart) -> Result<Response, Failure> {
    let class = class_of(headers).map_err(Failure::bad)?;
    let form = read_form(f, multipart).await?;
    let ask = ask(f, &form.fields)?;
    let upload = form
        .upload
        .ok_or_else(|| Failure::param("file", "is required"))?;
    let jobs = f
        .shared
        .jobs
        .as_ref()
        .ok_or_else(|| Failure::from(EngineError::Unavailable("no job pipeline".into())))?;
    f.shared
        .features
        .require(&job_request(&ask, &upload.path, class).required_features)
        .map_err(|s| Failure::bad(s.message().to_owned()))?;
    let req = job_request(&ask, &upload.path, class);
    let spec = job_spec(&req)?;
    let mut sub = jobs.submit(spec.clone(), req)?;
    let mut guard = CancelOnDrop {
        jobs,
        id: spec.id,
        armed: true,
    };
    let result = loop {
        match sub.next().await {
            Some(JobEvent::Terminal(Terminal::Result(r))) => break r,
            Some(JobEvent::Terminal(Terminal::Error(e))) => return Err(e.into()),
            Some(JobEvent::Terminal(Terminal::Cancelled)) | None => {
                return Err(EngineError::Cancelled.into());
            }
            Some(_) => {}
        }
    };
    guard.armed = false;
    drop(upload);
    let segs = formats::segments(&result, ask.diarize);
    let body = match ask.format {
        Format::Json => {
            Json(serde_json::json!({"text": formats::full_text(&segs)})).into_response()
        }
        Format::VerboseJson => {
            Json(formats::verbose_json(&result, &segs, ask.words)).into_response()
        }
        Format::DiarizedJson => Json(formats::diarized_json(&result, &segs)).into_response(),
        Format::Text => text(ask.format, formats::full_text(&segs)),
        Format::Srt => text(ask.format, formats::srt(&segs)),
        Format::Vtt => text(ask.format, formats::vtt(&segs)),
    };
    Ok(body)
}

fn text(format: Format, body: String) -> Response {
    ([(header::CONTENT_TYPE, format.content_type())], body).into_response()
}

async fn transcriptions(
    State(f): State<Arc<Facade>>,
    headers: HeaderMap,
    multipart: Multipart,
) -> Response {
    match run(&f, &headers, multipart).await {
        Ok(r) => r,
        Err(e) => e.into_response(),
    }
}
