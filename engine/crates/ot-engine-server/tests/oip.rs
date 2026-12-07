//! KServe's Open Inference Protocol v2 on the engine, REST and gRPC, as the specification shapes
//! it (`required_api.md`): health, server and model metadata, model ready, inference, and the
//! error forms. The models are the `Text` service's embedders, on fake backends; no GPU.

#![expect(
    clippy::unwrap_used,
    reason = "tests; a failed unwrap is a failed test"
)]

mod common;

use std::sync::Arc;

use common::{Bearer, Engine, SECRET, http_get, http_send, settings, start_registering};
use ot_engine_config::TextRole;
use ot_engine_proto::inference as pb;
use ot_engine_text::fake::{FakeEmbedder, Gate};
use ot_engine_text::{Backends, Embedder};
use serde_json::{Value, json};
use tonic::Code;
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;

type Client = pb::grpc_inference_service_client::GrpcInferenceServiceClient<
    InterceptedService<Channel, Bearer>,
>;

const AUTH: (&str, &str) = ("authorization", "Bearer test-secret-value-0123456789");
const JSON: (&str, &str) = ("content-type", "application/json");

async fn engine_with(embedders: Vec<Arc<dyn Embedder>>, queue_size: u32) -> Engine {
    let mut s = settings();
    s.config.text.roles = vec![TextRole::Embed];
    s.config.text.queue_size = queue_size;
    s.config.text.workers = 1;
    let backends = Backends {
        embedders,
        ..Backends::default()
    };
    start_registering(s, move |ctx, c| {
        ot_engine_server::text::install(ctx, c, backends)
    })
    .await
}

async fn engine() -> Engine {
    engine_with(
        vec![
            Arc::new(FakeEmbedder::new("plain")),
            Arc::new(FakeEmbedder::new("org/embed")),
        ],
        16,
    )
    .await
}

async fn client(e: &Engine) -> Client {
    pb::grpc_inference_service_client::GrpcInferenceServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    )
}

async fn post_json(e: &Engine, path: &str, body: &Value) -> (u16, Option<String>, Value) {
    let (status, headers, bytes) = http_send(
        e.http,
        "POST",
        path,
        body.to_string().into_bytes(),
        &[AUTH, JSON],
    )
    .await;
    let retry = headers
        .get("retry-after")
        .map(|v| v.to_str().unwrap().to_owned());
    (status, retry, serde_json::from_slice(&bytes).unwrap())
}

fn texts(items: &[&str]) -> Value {
    json!({
        "id": "42",
        "inputs": [{"name": "text", "shape": [items.len()], "datatype": "BYTES", "data": items}],
    })
}

#[tokio::test]
async fn health_and_server_metadata_are_open_and_follow_readiness() {
    let e = engine().await;
    let (code, body) = http_get(e.http, "/v2", None).await;
    assert_eq!(code, 200);
    let meta: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(meta["name"], "ot-engine");
    assert_eq!(meta["version"], env!("CARGO_PKG_VERSION"));
    assert_eq!(meta["extensions"], json!([]));
    assert_eq!(
        http_get(e.http, "/v2/health/live", None).await,
        (200, String::new())
    );
    assert_eq!(
        http_get(e.http, "/v2/health/ready", None).await,
        (200, String::new())
    );
    e.readiness.start_draining();
    assert_eq!(
        http_get(e.http, "/v2/health/ready", None).await,
        (400, String::new()),
        "false is a 4xx with an empty body"
    );
    assert_eq!(http_get(e.http, "/v2/health/live", None).await.0, 200);
}

#[tokio::test]
async fn model_metadata_describes_the_tensors_and_names_may_hold_slashes() {
    let e = engine().await;
    let auth = Some(AUTH.1);
    let (code, body) = http_get(e.http, "/v2/models/plain", auth).await;
    assert_eq!(code, 200, "{body}");
    assert_eq!(
        serde_json::from_str::<Value>(&body).unwrap(),
        json!({
            "name": "plain",
            "versions": ["rev-plain"],
            "platform": "ot-engine_native",
            "inputs": [{"name": "text", "datatype": "BYTES", "shape": [-1]}],
            "outputs": [{"name": "embedding", "datatype": "FP32", "shape": [-1, 4]}],
        })
    );
    for path in ["/v2/models/org/embed", "/v2/models/org%2Fembed"] {
        let (code, body) = http_get(e.http, path, auth).await;
        assert_eq!(code, 200, "{path}: {body}");
        assert_eq!(
            serde_json::from_str::<Value>(&body).unwrap()["name"],
            "org/embed"
        );
    }
    assert_eq!(
        http_get(e.http, "/v2/models/plain/versions/rev-plain/ready", auth)
            .await
            .0,
        200
    );
    let (code, body) = http_get(e.http, "/v2/models/plain/versions/nope", auth).await;
    assert_eq!(code, 404);
    assert!(serde_json::from_str::<Value>(&body).unwrap()["error"].is_string());
    let (code, _) = http_get(e.http, "/v2/models/plain", None).await;
    assert_eq!(code, 401, "model endpoints take the internal secret");
}

#[tokio::test]
async fn rest_inference_returns_the_response_object() {
    let e = engine().await;
    let (code, _, reply) = post_json(
        &e,
        "/v2/models/plain/versions/rev-plain/infer",
        &texts(&["hello world", "héllo"]),
    )
    .await;
    assert_eq!(code, 200, "{reply}");
    assert_eq!(
        reply,
        json!({
            "model_name": "plain",
            "model_version": "rev-plain",
            "id": "42",
            "outputs": [{
                "name": "embedding",
                "datatype": "FP32",
                "shape": [2, 4],
                "data": [11.0, 11.0, 0.0, 1.0, 5.0, 4.0, 1.0, 1.0],
            }],
        })
    );
}

#[tokio::test]
async fn rest_errors_are_the_error_object() {
    let e = engine().await;
    let cases = [
        ("/v2/models/missing/infer", texts(&["a"]), 404),
        (
            "/v2/models/plain/infer",
            json!({"inputs": [{"name": "text", "shape": [1], "datatype": "FP32", "data": [1.0]}]}),
            400,
        ),
        (
            "/v2/models/plain/infer",
            json!({"inputs": [{"name": "text", "shape": [2], "datatype": "BYTES", "data": ["a"]}]}),
            400,
        ),
        (
            "/v2/models/plain/infer",
            json!({"inputs": [], "extra": 1}),
            400,
        ),
        (
            "/v2/models/plain/infer",
            json!({"inputs": [{"name": "text", "shape": [1], "datatype": "BYTES", "data": ["a"]}],
                   "outputs": [{"name": "logits"}]}),
            400,
        ),
    ];
    for (path, body, want) in cases {
        let (code, _, reply) = post_json(&e, path, &body).await;
        assert_eq!(code, want, "{body}: {reply}");
        assert!(reply["error"].is_string(), "{reply}");
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn a_full_queue_is_429_with_retry_after() {
    let gate = Gate::closed();
    let e = engine_with(
        vec![Arc::new(FakeEmbedder::gated("plain", Arc::clone(&gate)))],
        1,
    )
    .await;
    let http = e.http;
    let call = || {
        tokio::spawn(async move {
            http_send(
                http,
                "POST",
                "/v2/models/plain/infer",
                texts(&["a"]).to_string().into_bytes(),
                &[AUTH, JSON],
            )
            .await
        })
    };
    let running = call();
    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    let queued = call();
    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    let (code, retry, reply) = post_json(&e, "/v2/models/plain/infer", &texts(&["a"])).await;
    gate.open();
    assert_eq!(code, 429, "{reply}");
    assert!(retry.unwrap().parse::<u64>().unwrap() >= 1);
    assert!(reply["error"].is_string());
    assert_eq!(running.await.unwrap().0, 200);
    assert_eq!(queued.await.unwrap().0, 200);
}

#[tokio::test]
async fn grpc_health_and_metadata() {
    let e = engine().await;
    let mut c = client(&e).await;
    assert!(
        c.server_live(pb::ServerLiveRequest {})
            .await
            .unwrap()
            .into_inner()
            .live
    );
    assert!(
        c.server_ready(pb::ServerReadyRequest {})
            .await
            .unwrap()
            .into_inner()
            .ready
    );
    let meta = c
        .server_metadata(pb::ServerMetadataRequest {})
        .await
        .unwrap()
        .into_inner();
    assert_eq!(
        (meta.name.as_str(), meta.version.as_str()),
        ("ot-engine", env!("CARGO_PKG_VERSION"))
    );
    let model = c
        .model_metadata(pb::ModelMetadataRequest {
            name: "org/embed".into(),
            version: String::new(),
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(model.versions, vec!["rev-org/embed"]);
    assert_eq!(model.outputs[0].shape, vec![-1, 4]);
    let ready = c
        .model_ready(pb::ModelReadyRequest {
            name: "plain".into(),
            version: "rev-plain".into(),
        })
        .await
        .unwrap()
        .into_inner();
    assert!(ready.ready);
    let missing = c
        .model_ready(pb::ModelReadyRequest {
            name: "missing".into(),
            version: String::new(),
        })
        .await
        .unwrap_err();
    assert_eq!(missing.code(), Code::NotFound);
}

fn infer_request(raw: bool) -> pb::ModelInferRequest {
    let items: [&[u8]; 2] = [b"hello world", "héllo".as_bytes()];
    let mut input = pb::model_infer_request::InferInputTensor {
        name: "text".into(),
        datatype: "BYTES".into(),
        shape: vec![2],
        ..Default::default()
    };
    let mut raw_input_contents = Vec::new();
    if raw {
        let mut buffer = Vec::new();
        for item in items {
            buffer.extend_from_slice(&u32::try_from(item.len()).unwrap().to_le_bytes());
            buffer.extend_from_slice(item);
        }
        raw_input_contents.push(buffer);
    } else {
        input.contents = Some(pb::InferTensorContents {
            bytes_contents: items.iter().map(|i| i.to_vec()).collect(),
            ..Default::default()
        });
    }
    pb::ModelInferRequest {
        model_name: "plain".into(),
        id: "7".into(),
        inputs: vec![input],
        raw_input_contents,
        ..Default::default()
    }
}

#[tokio::test]
async fn grpc_inference_reads_typed_and_raw_contents() {
    let e = engine().await;
    let mut c = client(&e).await;
    for raw in [false, true] {
        let reply = c
            .model_infer(infer_request(raw))
            .await
            .unwrap()
            .into_inner();
        assert_eq!(
            (
                reply.model_name.as_str(),
                reply.model_version.as_str(),
                reply.id.as_str()
            ),
            ("plain", "rev-plain", "7")
        );
        let out = &reply.outputs[0];
        assert_eq!(
            (out.name.as_str(), out.datatype.as_str()),
            ("embedding", "FP32")
        );
        assert_eq!(out.shape, vec![2, 4]);
        assert_eq!(
            out.contents.as_ref().unwrap().fp32_contents,
            vec![11.0, 11.0, 0.0, 1.0, 5.0, 4.0, 1.0, 1.0]
        );
    }
    let mut wrong = infer_request(false);
    wrong.model_name = "missing".into();
    assert_eq!(
        c.model_infer(wrong).await.unwrap_err().code(),
        Code::NotFound
    );
    let mut bad = infer_request(false);
    bad.inputs[0].shape = vec![3];
    assert_eq!(
        c.model_infer(bad).await.unwrap_err().code(),
        Code::InvalidArgument
    );
}

#[tokio::test]
async fn grpc_takes_the_internal_secret() {
    let e = engine().await;
    let mut open =
        pb::grpc_inference_service_client::GrpcInferenceServiceClient::new(e.channel().await);
    let err = open
        .server_live(pb::ServerLiveRequest {})
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::Unauthenticated);
}
