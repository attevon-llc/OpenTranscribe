//! The v0.7.0 sidecar-compatible routes against the examples of the v0.7.0 sidecar's `docs/API.md`.

use std::sync::Arc;

use base64::Engine as _;
use ot_engine_diar::fake::FakeScript;
use serde_json::{Value, json};

use crate::common::http_get;
use crate::harness::{CountingGender, Options, post, start};

fn floats(n: usize) -> String {
    let bytes: Vec<u8> = (0..n)
        .flat_map(|i| ((i % 7) as f32 * 0.01).to_le_bytes())
        .collect();
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn diarize_returns_the_documented_shape() {
    let e = start(Options::default()).await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/10s.wav","file_id":"job","gender":true}"#,
        true,
        &[("x-request-id", &"r".repeat(100))],
    )
    .await;
    assert_eq!(r.status, 200, "{}", r.body);
    let j = r.json();
    assert_eq!(j["segments"].as_array().expect("segments").len(), 2);
    assert_eq!(j["exclusive_segments"][0]["speaker"], "SPEAKER_00");
    assert_eq!(j["num_speakers"], 2);
    assert!(j["rttm"].as_str().expect("rttm").starts_with("SPEAKER"));
    let rows = j["centroids"].as_array().expect("centroids");
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0].as_array().expect("row").len(), 256);
    assert!(
        j["stage_timings"]["seconds"]["diarization"]
            .as_f64()
            .is_some(),
        "{j}"
    );
    assert!(
        j.get("speaker_gender").is_none(),
        "no gender model, no genders"
    );
    assert_eq!(r.header("x-diar-device"), Some("cpu"));
    assert_eq!(
        r.header("x-request-id"),
        Some("r".repeat(64).as_str()),
        "capped at 64 characters"
    );
    let fresh = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(
        fresh.header("x-request-id").map(str::len),
        Some(36),
        "a UUID when none is sent"
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn diarize_returns_speaker_gender_in_the_sidecars_shape_when_asked_and_loaded() {
    let model = Arc::new(CountingGender::default());
    let e = start(Options {
        gender: Some(model.clone()),
        ..Options::default()
    })
    .await;
    let asked = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/10s.wav","gender":true}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(asked.status, 200, "{}", asked.body);
    let g = &asked.json()["speaker_gender"];
    for speaker in ["SPEAKER_00", "SPEAKER_01"] {
        assert_eq!(g[speaker]["label"], "male", "{g}");
        assert_eq!(g[speaker]["windows"], 1);
        assert!((g[speaker]["confidence"].as_f64().expect("confidence") - 0.7).abs() < 1e-6);
    }
    assert_eq!(model.calls(), 2);

    let not_asked = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/10s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert!(not_asked.json().get("speaker_gender").is_none());
    assert_eq!(model.calls(), 2, "gender not asked, the model did not run");
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn health_and_capacity_report_the_gender_model_only_when_it_is_loaded() {
    let e = start(Options {
        gender: Some(Arc::new(CountingGender::default())),
        ..Options::default()
    })
    .await;
    let (_, body) = http_get(e.http, "/healthz", None).await;
    let j: Value = serde_json::from_str(&body).expect("json");
    assert_eq!(j["models_gender"], true);
    let features = j["features"].as_array().expect("features");
    assert!(features.contains(&json!("jobs.gender")) && features.contains(&json!("embed.gender")));
    let loaded = j["loaded_models"].as_array().expect("loaded_models");
    assert!(
        loaded.contains(&json!("gender")) && loaded.contains(&json!("speakrs-community1")),
        "{loaded:?}"
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_speaker_without_a_centroid_gets_a_row_of_zeros() {
    let script = FakeScript {
        speakers: 3,
        omit_centroids: vec![1],
        ..FakeScript::default()
    };
    let e = start(Options {
        script,
        ..Options::default()
    })
    .await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/9s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(r.status, 200, "{}", r.body);
    let rows = r.json()["centroids"].clone();
    let rows = rows.as_array().expect("rows").clone();
    assert_eq!(rows.len(), 3);
    let norm = |row: &Value| -> f64 {
        row.as_array()
            .expect("row")
            .iter()
            .map(|x| x.as_f64().expect("f").powi(2))
            .sum()
    };
    assert!(norm(&rows[0]) > 0.5 && norm(&rows[2]) > 0.5);
    assert!(
        norm(&rows[1]) == 0.0,
        "the hole is a zero row, not a shifted one"
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn path_aliases_work_and_unknown_fields_are_refused() {
    let e = start(Options::default()).await;
    for key in ["wav_path", "media_path", "audio_path"] {
        let body = json!({ key: "/audio/5s.wav" }).to_string();
        assert_eq!(
            post(e.http, "/diarize", &body, true, &[]).await.status,
            200,
            "{key}"
        );
    }
    let both = r#"{"wav_path":"/audio/5s.wav","media_path":"/audio/5s.wav"}"#;
    assert_eq!(post(e.http, "/diarize", both, true, &[]).await.status, 400);
    let unknown = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav","speeds":3}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(unknown.status, 400);
    assert_eq!(unknown.json()["error_class"], "invalid_input");
    assert!(
        unknown.header("x-request-id").is_some(),
        "errors carry a request id too"
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn device_is_the_served_one_or_a_400_that_names_it() {
    let e = start(Options::default()).await;
    let ok = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav","device":"cpu"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(ok.status, 200);
    let null = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav","device":null}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(null.status, 200);
    let bad = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav","device":"cuda"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(bad.status, 400);
    assert_eq!(bad.json()["error_class"], "bad_device");
    assert!(
        bad.json()["error"].as_str().expect("msg").contains("cpu"),
        "{}",
        bad.body
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_undecodable_file_is_a_400_and_a_missing_ingest_is_not_a_retry() {
    let e = start(Options::default()).await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/bad"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(r.status, 400, "{}", r.body);
    e.stop().await;
    let e = start(Options {
        ingest: false,
        ..Options::default()
    })
    .await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(r.status, 501, "{}", r.body);
    assert!(r.header("retry-after").is_none());
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn admission_refuses_with_429_and_retry_after() {
    let e = start(Options {
        // /diarize is charged unknown_duration_s (3600) until the decoder reports the duration;
        // a request is admitted over budget only when nothing else is in flight.
        script: FakeScript {
            infer_delay: std::time::Duration::from_millis(600),
            ..FakeScript::default()
        },
        settings: |s| s.admission.max_audio_seconds_in_flight = 3000.0,
        ..Options::default()
    })
    .await;
    let http = e.http;
    let first = tokio::spawn(async move {
        post(
            http,
            "/diarize",
            r#"{"wav_path":"/audio/5s.wav"}"#,
            true,
            &[],
        )
        .await
    });
    tokio::time::sleep(std::time::Duration::from_millis(150)).await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(r.status, 429, "{}", r.body);
    assert!(r.header("retry-after").is_some());
    assert_eq!(r.json()["error_class"], "admission");
    assert_eq!(first.await.expect("first").status, 200);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn priority_header_picks_the_class() {
    let e = start(Options::default()).await;
    for p in ["bulk", "backfill", "interactive"] {
        let r = post(
            e.http,
            "/diarize",
            r#"{"wav_path":"/audio/5s.wav"}"#,
            true,
            &[("x-ot-priority", p)],
        )
        .await;
        assert_eq!(r.status, 200, "{p}");
    }
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/5s.wav"}"#,
        true,
        &[("x-ot-priority", "urgent")],
    )
    .await;
    assert_eq!(r.status, 400);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn embed_window_takes_samples_or_a_span() {
    let e = start(Options::default()).await;
    let body = json!({"samples_b64": floats(160_000)}).to_string();
    let r = post(e.http, "/embed_window", &body, true, &[]).await;
    assert_eq!(r.status, 200, "{}", r.body);
    assert_eq!(
        r.json()["embedding"].as_array().expect("embedding").len(),
        256
    );
    assert_eq!(r.header("x-diar-device"), Some("cpu"));
    // A clip shorter than the window is fitted, not refused.
    let short = json!({"samples_b64": floats(12_345)}).to_string();
    assert_eq!(
        post(e.http, "/embed_window", &short, true, &[])
            .await
            .status,
        200
    );
    let span = r#"{"wav_path":"/audio/20s.wav","start_s":2.0,"end_s":6.5}"#;
    assert_eq!(
        post(e.http, "/embed_window", span, true, &[]).await.status,
        200
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn embed_window_refuses_what_it_cannot_serve() {
    let e = start(Options::default()).await;
    let p = |body: String| {
        let http = e.http;
        async move { post(http, "/embed_window", &body, true, &[]).await }
    };
    let too_long = json!({"samples_b64": floats(30 * 16_000 + 1)}).to_string();
    assert_eq!(p(too_long).await.status, 400);
    let both = json!({"samples_b64": floats(100), "wav_path": "/audio/5s.wav"}).to_string();
    assert_eq!(p(both).await.status, 400);
    assert_eq!(p("{}".into()).await.status, 400);
    assert_eq!(
        p(r#"{"wav_path":"/audio/5s.wav"}"#.into()).await.status,
        400,
        "needs start_s and end_s"
    );
    assert_eq!(p(r#"{"samples_b64":"!!!"}"#.into()).await.status, 400);
    let outside = p(r#"{"wav_path":"/audio/5s.wav","start_s":60.0,"end_s":61.0}"#.into()).await;
    assert_eq!(outside.status, 400);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn health_carries_the_fields_the_client_reads_and_readyz_is_ready() {
    let e = start(Options::default()).await;
    let (status, body) = http_get(e.http, "/healthz", None).await;
    assert_eq!(status, 200);
    let j: Value = serde_json::from_str(&body).expect("json");
    assert_eq!(j["devices"], json!(["cpu"]));
    assert_eq!(j["supported_devices"], json!(["cpu"]));
    assert_eq!(j["default_device"], "cpu");
    assert_eq!(j["models_verified"], true);
    assert_eq!(j["models_state"], "verified");
    assert_eq!(j["models_gender"], false);
    let features = j["features"].as_array().expect("features");
    assert!(
        !features.contains(&json!("jobs.gender")) && !features.contains(&json!("embed.gender")),
        "no model, no gender features"
    );
    assert!(
        !j["loaded_models"]
            .as_array()
            .expect("loaded_models")
            .contains(&json!("gender"))
    );
    assert_eq!(j["engine"], "ot-engine");
    assert!(j["crates"]["speakrs"].is_string() && j["contract_version"].is_string());
    assert!(
        j["features"]
            .as_array()
            .expect("features")
            .contains(&json!("jobs.diarize"))
    );
    assert_eq!(http_get(e.http, "/readyz", None).await.0, 200);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn call_without_the_secret_is_refused_and_accepted_with_it() {
    let e = start(Options::default()).await;
    let body = r#"{"wav_path":"/audio/5s.wav"}"#;
    assert_eq!(post(e.http, "/diarize", body, false, &[]).await.status, 401);
    assert_eq!(
        post(e.http, "/embed_window", "{}", false, &[]).await.status,
        401
    );
    assert_eq!(post(e.http, "/diarize", body, true, &[]).await.status, 200);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_long_diarization_is_not_cut_by_the_server_timeout() {
    // The server's own routes time out at 30 s; a registered route is bounded by its job's
    // deadline instead. A file of 3 hours of silence is charged and decoded in milliseconds by
    // the fakes, so this checks only that the route is not under the 30 s layer.
    let e = start(Options {
        script: FakeScript {
            infer_delay: std::time::Duration::from_millis(50),
            ..FakeScript::default()
        },
        settings: |s| s.admission.max_audio_seconds_in_flight = 100_000.0,
        ..Options::default()
    })
    .await;
    let r = post(
        e.http,
        "/diarize",
        r#"{"wav_path":"/audio/600s.wav"}"#,
        true,
        &[],
    )
    .await;
    assert_eq!(r.status, 200, "{}", r.body);
    e.stop().await;
}
