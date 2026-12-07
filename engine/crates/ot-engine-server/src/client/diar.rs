//! `ot-engine client capacity|diarize|embed`: measurement and smoke commands that run inside the engine's container and
//! call its own gRPC port with the internal secret (wave-1 plan §7.10, rows E2, E3, E4).
//!
//! ```text
//! ot-engine client capacity
//! ot-engine client diarize /scratch/opentranscribe/a.wav [--repeat 3] [--class bulk] [--out r.json]
//! ot-engine client embed --windows windows.json --out vectors.json [--audio /scratch/a.wav]
//! ```
//!
//! Each prints one JSON document on stdout. `--grpc` and `--secret-file` default to the
//! container's own values (`127.0.0.1:8711`, `/run/secrets/ot_engine_internal_secret`).
//! `--windows` is a JSON list of `[start_s, end_s]` pairs, or of objects with `start_s`,
//! `end_s`, and optionally `id` and `path`; windows of one path go in one request.

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use clap::Args;
use ot_engine_proto::v1 as pb;
use prost::Message;
use serde_json::{Value, json};
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;

/// Longest a measurement call may take (the 4.7 h file diarizes in about three minutes).
const CALL_TIMEOUT: Duration = Duration::from_secs(6 * 3600);

/// Arguments every client command takes.
#[derive(Debug, Args)]
pub(crate) struct Connection {
    /// The engine's gRPC address.
    #[arg(long, default_value = "127.0.0.1:8711")]
    grpc: String,
    /// The file holding the internal secret.
    #[arg(long, default_value = "/run/secrets/ot_engine_internal_secret")]
    secret_file: std::path::PathBuf,
}

/// Arguments of `client diarize`.
#[derive(Debug, Args)]
pub(crate) struct DiarizeArgs {
    #[command(flatten)]
    conn: Connection,
    /// A path under the engine's scratch root.
    path: String,
    /// How many times to run it (the first run is warm-up if more than one).
    #[arg(long, default_value_t = 1)]
    repeat: u32,
    /// `interactive`, `bulk` or `backfill`.
    #[arg(long, default_value = "bulk")]
    class: String,
    /// Write the diarize records of the last run here.
    #[arg(long)]
    out: Option<std::path::PathBuf>,
}

/// Arguments of `client embed`.
#[derive(Debug, Args)]
pub(crate) struct EmbedArgs {
    #[command(flatten)]
    conn: Connection,
    /// The windows (see the module docs).
    #[arg(long)]
    windows: std::path::PathBuf,
    /// The recording for windows that name no path.
    #[arg(long)]
    audio: Option<String>,
    /// Write `{id: [256 floats]}` here.
    #[arg(long)]
    out: Option<std::path::PathBuf>,
}

type Authed = InterceptedService<Channel, Bearer>;

#[derive(Clone)]
struct Bearer(tonic::metadata::MetadataValue<tonic::metadata::Ascii>);

impl tonic::service::Interceptor for Bearer {
    fn call(&mut self, mut req: tonic::Request<()>) -> Result<tonic::Request<()>, tonic::Status> {
        req.metadata_mut().insert("authorization", self.0.clone());
        Ok(req)
    }
}

async fn connect(c: &Connection) -> Result<Authed, String> {
    let secret = tokio::fs::read_to_string(&c.secret_file)
        .await
        .map_err(|e| format!("cannot read {}: {e}", c.secret_file.display()))?;
    let value = format!("Bearer {}", secret.trim())
        .parse()
        .map_err(|_| "the secret is not valid in a header".to_owned())?;
    let channel = Channel::from_shared(format!("http://{}", c.grpc))
        .map_err(|e| format!("bad --grpc: {e}"))?
        .connect_timeout(Duration::from_secs(5))
        .timeout(CALL_TIMEOUT)
        .connect()
        .await
        .map_err(|e| format!("cannot connect to {}: {e}", c.grpc))?;
    Ok(InterceptedService::new(channel, Bearer(value)))
}

fn priority(class: &str) -> Result<pb::Priority, String> {
    match class {
        "interactive" => Ok(pb::Priority::Interactive),
        "bulk" => Ok(pb::Priority::Bulk),
        "backfill" => Ok(pb::Priority::Backfill),
        other => Err(format!(
            "--class must be interactive, bulk or backfill, not {other}"
        )),
    }
}

pub(super) async fn capacity(c: &Connection) -> Result<Value, String> {
    let mut admin = pb::admin_service_client::AdminServiceClient::new(connect(c).await?);
    let r = admin
        .capacity(pb::CapacityRequest {})
        .await
        .map_err(|e| e.to_string())?
        .into_inner();
    Ok(json!({
        "contract_version": r.contract_version.map(|v| format!("{}.{}", v.major, v.minor)),
        "features": r.features,
        "engine_id": r.engine_id,
        "engine_version": r.engine_version,
        "config_sha256": r.config_sha256,
        "free_audio_seconds": r.free_audio_seconds,
        "queue_depth": r.queue_depth,
        "loaded_models": r.loaded_models,
    }))
}

/// The terminal result of a Submit stream, with chunked results put back together.
async fn terminal(
    mut stream: tonic::Streaming<pb::SubmitResponse>,
) -> Result<pb::JobResult, String> {
    let mut chunks: Vec<u8> = Vec::new();
    while let Some(ev) = stream.message().await.map_err(|e| e.to_string())? {
        match ev.event.and_then(|event| event.kind) {
            Some(pb::job_event::Kind::Result(r)) => return Ok(*r),
            Some(pb::job_event::Kind::ResultChunk(c)) => {
                chunks.extend_from_slice(&c.data);
                if c.last {
                    return pb::JobResult::decode(chunks.as_slice()).map_err(|e| e.to_string());
                }
            }
            Some(pb::job_event::Kind::Error(e)) => {
                return Err(format!("the job failed: {e:?}"));
            }
            Some(pb::job_event::Kind::Cancelled(_)) => return Err("the job was cancelled".into()),
            _ => {}
        }
    }
    Err("the stream ended without a result".into())
}

fn diarize_request(path: &str, class: pb::Priority) -> pb::SubmitRequest {
    pb::SubmitRequest {
        job_id: uuid::Uuid::new_v4().to_string(),
        file_ref: uuid::Uuid::nil().to_string(),
        source: Some(pb::Source {
            location: Some(pb::source::Location::ScratchPath(path.to_owned())),
        }),
        priority: class.into(),
        asr: Some(pb::AsrOptions {
            family: pb::AsrFamily::External.into(),
            ..pb::AsrOptions::default()
        }),
        diarization: Some(pb::DiarizationOptions {
            enabled: true,
            return_centroids: true,
            detect_overlap: true,
            ..pb::DiarizationOptions::default()
        }),
        required_features: vec!["jobs.diarize".into()],
        ..pb::SubmitRequest::default()
    }
}

pub(super) async fn diarize(a: &DiarizeArgs) -> Result<Value, String> {
    let class = priority(&a.class)?;
    let mut client = pb::jobs_service_client::JobsServiceClient::new(connect(&a.conn).await?);
    let mut runs = Vec::new();
    let mut last = None;
    for _ in 0..a.repeat.max(1) {
        let started = Instant::now();
        let stream = client
            .submit(diarize_request(&a.path, class))
            .await
            .map_err(|e| e.to_string())?
            .into_inner();
        let result = terminal(stream).await?;
        let wall = started.elapsed().as_secs_f64();
        let seconds: BTreeMap<_, _> = result
            .stage_timings
            .as_ref()
            .map(|t| t.seconds.clone().into_iter().collect())
            .unwrap_or_default();
        runs.push(json!({
            "wall_s": wall,
            "audio_duration_s": result.audio_duration_s,
            "rtf": if wall > 0.0 { result.audio_duration_s / wall } else { 0.0 },
            "records": result.diarize_records.len(),
            "speakers": result.centroids.len(),
            "stage_seconds": seconds,
            "upstream_h2d_bytes": result.stage_timings.as_ref()
                .and_then(|t| t.transfer.as_ref()).map(|t| t.upstream_h2d_bytes),
        }));
        last = Some(result);
    }
    if let (Some(path), Some(result)) = (&a.out, &last) {
        let records: Vec<Value> = result
            .diarize_records
            .iter()
            .map(|r| json!({"start": r.start_s, "end": r.end_s, "speaker": r.speaker}))
            .collect();
        std::fs::write(
            path,
            serde_json::to_vec_pretty(&records).map_err(|e| e.to_string())?,
        )
        .map_err(|e| format!("cannot write {}: {e}", path.display()))?;
    }
    Ok(json!({"path": a.path, "runs": runs}))
}

/// One window of the `--windows` file.
struct Window {
    id: String,
    path: String,
    start_s: f64,
    end_s: f64,
}

fn parse_windows(text: &str, default_path: Option<&str>) -> Result<Vec<Window>, String> {
    let list: Vec<Value> = serde_json::from_str(text).map_err(|e| format!("--windows: {e}"))?;
    list.iter()
        .enumerate()
        .map(|(i, v)| {
            let num = |x: &Value| {
                x.as_f64()
                    .ok_or_else(|| format!("window {i}: not a number"))
            };
            let (start, end, id, path) = match v {
                Value::Array(p) if p.len() == 2 => (num(&p[0])?, num(&p[1])?, None, None),
                Value::Object(o) => (
                    num(o.get("start_s").unwrap_or(&Value::Null))?,
                    num(o.get("end_s").unwrap_or(&Value::Null))?,
                    o.get("id").and_then(Value::as_str).map(str::to_owned),
                    o.get("path").and_then(Value::as_str).map(str::to_owned),
                ),
                _ => {
                    return Err(format!(
                        "window {i}: expected [start_s, end_s] or an object"
                    ));
                }
            };
            Ok(Window {
                id: id.unwrap_or_else(|| format!("w{i}")),
                path: path
                    .or_else(|| default_path.map(str::to_owned))
                    .ok_or_else(|| format!("window {i} has no path and no --audio was given"))?,
                start_s: start,
                end_s: end,
            })
        })
        .collect()
}

pub(super) async fn embed(a: &EmbedArgs) -> Result<Value, String> {
    let text = tokio::fs::read_to_string(&a.windows)
        .await
        .map_err(|e| format!("cannot read {}: {e}", a.windows.display()))?;
    let windows = parse_windows(&text, a.audio.as_deref())?;
    let mut by_path: BTreeMap<&str, Vec<&Window>> = BTreeMap::new();
    for w in &windows {
        by_path.entry(w.path.as_str()).or_default().push(w);
    }
    let mut client = pb::embed_service_client::EmbedServiceClient::new(connect(&a.conn).await?);
    let mut vectors: BTreeMap<String, Vec<f32>> = BTreeMap::new();
    let started = Instant::now();
    for (path, group) in by_path {
        let request = pb::EmbedRequest {
            input: Some(pb::embed_request::Input::Source(pb::Source {
                location: Some(pb::source::Location::ScratchPath(path.to_owned())),
            })),
            items: group
                .iter()
                .map(|w| pb::EmbedItem {
                    item_id: w.id.clone(),
                    windows: vec![pb::TimeSpan {
                        start_s: w.start_s,
                        end_s: w.end_s,
                    }],
                })
                .collect(),
            priority: pb::Priority::Bulk.into(),
            required_features: vec!["embed.windows".into()],
            ..pb::EmbedRequest::default()
        };
        let reply = client
            .embed(request)
            .await
            .map_err(|e| e.to_string())?
            .into_inner();
        for v in reply.vectors {
            vectors.insert(v.item_id, v.vector);
        }
    }
    let wall = started.elapsed().as_secs_f64();
    if let Some(path) = &a.out {
        std::fs::write(
            path,
            serde_json::to_vec(&vectors).map_err(|e| e.to_string())?,
        )
        .map_err(|e| format!("cannot write {}: {e}", path.display()))?;
    }
    let skipped = vectors.values().filter(|v| v.is_empty()).count();
    Ok(json!({
        "windows": windows.len(),
        "skipped": skipped,
        "wall_s": wall,
        "vectors_per_s": if wall > 0.0 { vectors.len() as f64 / wall } else { 0.0 },
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_parse_as_pairs_or_objects() {
        let w = parse_windows(
            r#"[[1.0, 2.5], {"id": "x", "path": "/a.wav", "start_s": 3, "end_s": 4}]"#,
            Some("/default.wav"),
        )
        .unwrap_or_default();
        assert_eq!(w.len(), 2);
        assert_eq!(
            (w[0].id.as_str(), w[0].path.as_str()),
            ("w0", "/default.wav")
        );
        assert_eq!((w[1].id.as_str(), w[1].path.as_str()), ("x", "/a.wav"));
        assert!((w[1].end_s - 4.0).abs() < 1e-9);
    }

    #[test]
    fn a_window_without_a_path_needs_audio() {
        assert!(parse_windows("[[0, 1]]", None).is_err());
        assert!(parse_windows(r#"[{"start_s": 0}]"#, Some("/a")).is_err());
        assert!(parse_windows("[[0, 1, 2]]", Some("/a")).is_err());
    }
}
