//! The `EmbedService.Cluster` call over gRPC: a client stream of ids and vectors in, labels out.

use futures_util::stream;
use ot_engine_proto::v1 as pb;
use tonic::Code;

use crate::common::{Bearer, SECRET};
use crate::harness::{DiarEngine, Options, start};

type Client = pb::embed_service_client::EmbedServiceClient<
    tonic::service::interceptor::InterceptedService<tonic::transport::Channel, Bearer>,
>;

const DIM: usize = 256;

async fn client(e: &DiarEngine) -> Client {
    pb::embed_service_client::EmbedServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    )
}

fn options(threshold: f64) -> pb::ClusterOptions {
    pb::ClusterOptions {
        dim: DIM as u32,
        min_raw_cosine: threshold,
        priority: pb::Priority::Bulk.into(),
        required_features: vec!["speakers.cluster".into()],
    }
}

/// One row: axis `axis` plus a tiny deterministic wobble on the next axis.
fn row(axis: usize, wobble: f32) -> Vec<f32> {
    let mut v = vec![0.0_f32; DIM];
    v[axis % DIM] = 1.0;
    v[(axis + 1) % DIM] = wobble;
    v
}

fn chunk(options: Option<pb::ClusterOptions>, rows: &[(Vec<u8>, Vec<f32>)]) -> pb::ClusterRequest {
    pb::ClusterRequest {
        options,
        ids: rows.iter().map(|(id, _)| id.clone()).collect(),
        vectors_f32le: rows
            .iter()
            .flat_map(|(_, v)| v.iter().flat_map(|x| x.to_le_bytes()))
            .collect(),
    }
}

async fn call(
    c: &mut Client,
    chunks: Vec<pb::ClusterRequest>,
) -> Result<pb::ClusterResponse, tonic::Status> {
    c.cluster(stream::iter(chunks))
        .await
        .map(|r| r.into_inner())
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn two_groups_sent_in_two_chunks_come_back_labelled_by_smallest_id() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let rows = [
        (b"d".to_vec(), row(1, 0.02)),
        (b"a".to_vec(), row(0, 0.01)),
        (b"c".to_vec(), row(1, 0.0)),
        (b"b".to_vec(), row(0, 0.03)),
        (b"e".to_vec(), row(2, 0.0)),
    ];
    let reply = call(
        &mut c,
        vec![
            chunk(Some(options(0.75)), &rows[..3]),
            chunk(None, &rows[3..]),
        ],
    )
    .await
    .expect("cluster");
    // Row order d a c b e; clusters by smallest id: {a, b} = 0, {c, d} = 1, {e} = 2.
    assert_eq!(reply.labels, [1, 0, 1, 0, 2]);
    let sizes: Vec<u32> = reply.clusters.iter().map(|g| g.size).collect();
    assert_eq!(sizes, [2, 2, 1]);
    assert!(reply.clusters[0].min_cosine > 0.99);
    assert_eq!(reply.clusters[2].min_cosine, 1.0);
    assert!(reply.invalid_rows.is_empty());
    let d = reply.diagnostics.expect("diagnostics");
    assert_eq!((d.vectors, d.components, d.backend.as_str()), (5, 3, "cpu"));
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn ten_thousand_vectors_in_bounded_chunks_round_trip() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let rows: Vec<(Vec<u8>, Vec<f32>)> = (0..10_000_usize)
        .map(|i| {
            (
                format!("{i:08}").into_bytes(),
                row(i % 100, (i / 100) as f32 * 1e-4),
            )
        })
        .collect();
    let chunks: Vec<pb::ClusterRequest> = rows
        .chunks(2_500)
        .enumerate()
        .map(|(n, part)| chunk((n == 0).then(|| options(0.75)), part))
        .collect();
    assert!(
        chunks
            .iter()
            .all(|m| prost::Message::encoded_len(m) < 4 * 1024 * 1024)
    );
    let reply = call(&mut c, chunks).await.expect("cluster");
    assert_eq!(reply.labels.len(), 10_000);
    assert!(
        reply
            .labels
            .iter()
            .enumerate()
            .all(|(i, &l)| l as usize == i % 100)
    );
    assert_eq!(reply.clusters.len(), 100);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn zero_and_non_finite_vectors_are_reported_not_refused() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let mut bad = row(0, 0.0);
    bad[5] = f32::NAN;
    let rows = [
        (b"a".to_vec(), row(0, 0.0)),
        (b"b".to_vec(), vec![0.0; DIM]),
        (b"c".to_vec(), bad),
    ];
    let reply = call(&mut c, vec![chunk(Some(options(0.75)), &rows)])
        .await
        .expect("cluster");
    assert_eq!(reply.labels, [0, 1, 2]);
    assert_eq!(reply.invalid_rows, [1, 2]);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn malformed_streams_are_refused_by_code() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let one = [(b"a".to_vec(), row(0, 0.0))];
    let with = |o: pb::ClusterOptions| vec![chunk(Some(o), &one)];

    let mut cases: Vec<(&str, Vec<pb::ClusterRequest>, Code)> = vec![
        ("empty stream", vec![], Code::InvalidArgument),
        ("no options", vec![chunk(None, &one)], Code::InvalidArgument),
        (
            "wrong dim",
            with(pb::ClusterOptions {
                dim: 128,
                ..options(0.75)
            }),
            Code::InvalidArgument,
        ),
        (
            "score, not cosine",
            with(options(1.5)),
            Code::InvalidArgument,
        ),
        (
            "no priority",
            with(pb::ClusterOptions {
                priority: 0,
                ..options(0.75)
            }),
            Code::InvalidArgument,
        ),
        (
            "unknown feature",
            with(pb::ClusterOptions {
                required_features: vec!["speakers.warp".into()],
                ..options(0.75)
            }),
            Code::FailedPrecondition,
        ),
    ];
    let mut short = chunk(Some(options(0.75)), &one);
    short.vectors_f32le.truncate(100);
    cases.push(("short vector bytes", vec![short], Code::InvalidArgument));
    let long_id = [(vec![7_u8; 17], row(0, 0.0))];
    cases.push((
        "17-byte id",
        vec![chunk(Some(options(0.75)), &long_id)],
        Code::InvalidArgument,
    ));
    let empty_id = [(Vec::new(), row(0, 0.0))];
    cases.push((
        "empty id",
        vec![chunk(Some(options(0.75)), &empty_id)],
        Code::InvalidArgument,
    ));
    let twice = [(b"a".to_vec(), row(0, 0.0)), (b"a".to_vec(), row(1, 0.0))];
    cases.push((
        "duplicate id",
        vec![chunk(Some(options(0.75)), &twice)],
        Code::InvalidArgument,
    ));

    for (name, chunks, code) in cases {
        let status = call(&mut c, chunks).await.expect_err(name);
        assert_eq!(status.code(), code, "{name}: {}", status.message());
    }
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn capacity_advertises_the_cluster_feature() {
    let e = start(Options::default()).await;
    let mut admin = pb::admin_service_client::AdminServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    let capacity = admin
        .capacity(pb::CapacityRequest {})
        .await
        .expect("capacity")
        .into_inner();
    assert!(capacity.features.contains(&"speakers.cluster".to_owned()));
    e.stop().await;
}
