//! Validation: budget sums, ranges, and the pending report.

#![expect(
    clippy::unwrap_used,
    reason = "the temp-file helper; a failure there is a failed test"
)]

use std::io::Write;

use ot_engine_config::{
    CpuProfile, EngineRole, GpuFacts, LiveControl, LiveStreamingPrecision, LoadInputs, MapEnv,
    check_file, load,
};
use tempfile::NamedTempFile;

fn operator(text: &str) -> NamedTempFile {
    let mut f = NamedTempFile::new().unwrap();
    f.write_all(text.as_bytes()).unwrap();
    f
}

/// A fully resolved over-budget layer: 100 + 200 + 0 + 50 + 20 = 370 > 300. The live diarizer's
/// own copy and the live reserve are off, so neither is in the sum.
const OVER_BUDGET: &str = "\
[gpu]
vram_budget_mb = 300
headroom_mb = 50
reserved_external_mb = 20
[models.speakrs-community1.vram]
weights_mb = 100
workspace_mb = 200
[models.gender.vram]
weights_mb = 0
workspace_mb = 0
[live]
reserved_streams = 0
[live.diar]
workspace_mb = 0
";

#[test]
fn over_budget_profile_is_rejected() {
    let f = operator(OVER_BUDGET);
    let err = check_file(f.path()).unwrap_err().to_string();
    assert!(err.contains("gpu.vram_budget_mb"), "{err}");
    assert!(err.contains("over budget"), "{err}");
    assert!(err.contains("370"), "{err}");
}

#[test]
fn a_budget_that_fits_passes_and_reports_its_sum() {
    let f = operator(&OVER_BUDGET.replace("= 300", "= 400"));
    let loaded = check_file(f.path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370));
    assert_eq!(loaded.budget.budget_mb, Some(400));
}

/// The live diarizer's own copy of speakrs is pinned at start: its weights and
/// `live.diar.workspace_mb` count, unless speakrs runs on the CPU or diarization is not served.
#[test]
fn the_live_diarizer_copy_counts_against_the_budget() {
    let copy = OVER_BUDGET.replace("= 300", "= 1000").replace(
        "[live.diar]\nworkspace_mb = 0",
        "[live.diar]\nworkspace_mb = 30",
    );
    let loaded = check_file(operator(&copy).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370 + 100 + 30));
    let asr_only = format!("{copy}[server]\nroles = [\"asr\"]\n");
    let loaded = check_file(operator(&asr_only).path()).unwrap();
    assert_eq!(
        loaded.budget.committed_mb,
        Some(70),
        "no diarization, no lease"
    );
}

/// A pinned streaming model is loaded at start, so its `live.streaming.weights_mb` is committed
/// like any pinned lease; lazy it commits nothing, and with no streaming slot there is no model
/// to hold.
#[test]
fn a_pinned_streaming_model_counts_against_the_budget_and_a_lazy_one_does_not() {
    let wide = OVER_BUDGET.replace("= 300", "= 5000");
    let lazy = check_file(operator(&wide).path()).unwrap();
    assert_eq!(lazy.budget.committed_mb, Some(370));
    let pinned = format!("{wide}[live.streaming]\nresidency = \"pinned\"\nweights_mb = 2358\n");
    let loaded = check_file(operator(&pinned).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370 + 2358));
    let no_slots = pinned.replace("[live]\n", "[live]\nmax_streams = 0\n");
    let loaded = check_file(operator(&no_slots).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370));
    let tight = pinned.replace("= 5000", "= 2700");
    let err = check_file(operator(&tight).path()).unwrap_err().to_string();
    assert!(err.contains("over budget") && err.contains("2728"), "{err}");
}

/// The live reserve is committed from the start: `reserved_streams` sessions of `stream_vram_mb`,
/// `max_streams` of them when unset (4 x 15 MB shipped), never more than the live slots.
#[test]
fn the_live_reserve_counts_against_the_budget() {
    let unset = OVER_BUDGET
        .replace("= 300", "= 1000")
        .replace("reserved_streams = 0\n", "");
    let loaded = check_file(operator(&unset).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370 + 4 * 15));
    assert_eq!(loaded.config.live.reserved_sessions(), 4);
    let two = unset.replace("[live]\n", "[live]\nreserved_streams = 2\n");
    let loaded = check_file(operator(&two).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370 + 2 * 15));
    // Above `max_streams` reserves re-decode sessions too: 4 streams + 2 + 1 re-decode slots.
    let seven = unset.replace("[live]\n", "[live]\nreserved_streams = 7\n");
    assert_eq!(
        check_file(operator(&seven).path())
            .unwrap()
            .budget
            .committed_mb,
        Some(370 + 7 * 15)
    );
    let eight = unset.replace("[live]\n", "[live]\nreserved_streams = 8\n");
    let err = check_file(operator(&eight).path()).unwrap_err().to_string();
    assert!(err.contains("live.reserved_streams"), "{err}");
    let over = unset.replace("= 1000", "= 429");
    let err = check_file(operator(&over).path()).unwrap_err().to_string();
    assert!(err.contains("the live reserve (60)"), "{err}");
}

#[test]
fn live_yield_wait_ms_is_bounded() {
    let long = OVER_BUDGET
        .replace("= 300", "= 400")
        .replace("[live]\n", "[live]\nyield_wait_ms = 30001\n");
    let err = check_file(operator(&long).path()).unwrap_err().to_string();
    assert!(err.contains("live.yield_wait_ms"), "{err}");
}

#[test]
fn a_lazy_model_does_not_count_against_the_budget() {
    let f = operator(
        &format!("{OVER_BUDGET}[models.speakrs-community1]\nresidency = \"lazy\"\n")
            .replace("= 300", "= 100"),
    );
    assert_eq!(check_file(f.path()).unwrap().budget.committed_mb, Some(70));
}

#[test]
fn budget_above_device_total_is_rejected() {
    let f = operator(&OVER_BUDGET.replace("= 300", "= 20000"));
    let card = GpuFacts {
        name: "NVIDIA GeForce RTX 3080 Ti".into(),
        total_mb: 12_288,
        compute_capability: (8, 6),
        sm_count: 80,
    };
    let err = load(&LoadInputs {
        operator_file: Some(f.path()),
        env: &MapEnv::new([("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g")]),
        gpu: Some(card),
    })
    .unwrap_err()
    .to_string();
    assert!(err.contains("exceeds the card's total memory"), "{err}");
}

#[test]
fn a_pending_term_leaves_the_sum_unknown_and_listed() {
    let loaded = check_file(operator("").path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, None);
    let rows: Vec<_> = loaded
        .pending
        .iter()
        .map(|p| (p.key_path.as_str(), p.row.as_str()))
        .collect();
    assert!(
        rows.contains(&("models.speakrs-community1.vram.weights_mb", "S1")),
        "{rows:?}"
    );
    assert!(
        rows.contains(&("gpu.vram_budget_mb", "GPU-BUDGET")),
        "{rows:?}"
    );
    assert!(
        loaded
            .pending
            .iter()
            .all(|p| p.layer == "built-in defaults")
    );
    let err = loaded.require_resolved().unwrap_err().to_string();
    assert!(err.contains("pending S1"), "{err}");
}

#[test]
fn range_errors_name_key_value_and_layer() {
    for (text, key) in [
        (
            "[admission]\nbackfill_min_share = 0.9\n",
            "admission.backfill_min_share",
        ),
        ("[shutdown]\ndrain_s = 0\n", "shutdown.drain_s"),
        (
            "[pipeline.edges]\ndecode_diar = 0\n",
            "pipeline.edges.decode_diar",
        ),
        (
            "[models.speakrs-community1.diar]\nqueue_size = 0\n",
            "models.speakrs-community1.diar.queue_size",
        ),
        (
            "[models.speakrs-community1.diar]\nmax_queue_delay_us = 9999999\n",
            "models.speakrs-community1.diar.max_queue_delay_us",
        ),
        ("[server]\nhttp_bind = \"nope\"\n", "server.http_bind"),
        (
            "[server]\nresult_chunk_bytes = 99999999999\n",
            "server.result_chunk_bytes",
        ),
        ("[text]\nmax_batch = 0\n", "text.max_batch"),
        ("[text]\ncpu_threads = 0\n", "text.cpu_threads"),
        ("[text]\nembed = [\"toxicity-en\"]\n", "text.embed"),
        (
            "[cpu.desktop]\ncores_share = 0.0\n",
            "cpu.desktop.cores_share",
        ),
        (
            "[cpu.server]\ncores_share = 1.5\n",
            "cpu.server.cores_share",
        ),
        ("[cpu.desktop]\nnice = 20\n", "cpu.desktop.nice"),
        (
            "[cpu.server]\nbackfill_max_running = 999\n",
            "cpu.server.backfill_max_running",
        ),
        ("[server]\nroles = []\n", "server.roles"),
        (
            "[openai]\nmax_upload_bytes = 0\n",
            "openai.max_upload_bytes",
        ),
        ("[openai]\nupload_dir = \"uploads\"\n", "openai.upload_dir"),
        ("[server]\nroles = [\"all\", \"asr\"]\n", "server.roles"),
        ("[server]\nroles = [\"asr\", \"asr\"]\n", "server.roles"),
    ] {
        let f = operator(text);
        let err = check_file(f.path()).unwrap_err();
        let issue = err
            .issues()
            .iter()
            .find(|i| i.key_path == key)
            .unwrap_or_else(|| panic!("{key}: {err}"));
        assert!(issue.layer.contains("operator file"), "{issue}");
        assert!(!issue.value.is_empty(), "{issue}");
    }
}

#[test]
fn the_cpu_profile_and_the_roles_are_read_from_the_environment() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([
            ("OT_ENGINE__CPU__PROFILE", "desktop"),
            ("OT_ENGINE__SERVER__ROLES", "[\"asr\", \"text\"]"),
        ]),
        gpu: None,
    })
    .unwrap();
    assert_eq!(loaded.config.cpu.profile, CpuProfile::Desktop);
    assert_eq!(
        loaded.config.server.roles,
        vec![EngineRole::Asr, EngineRole::Text]
    );
    assert!(EngineRole::Asr.served_by(&loaded.config.server.roles));
    assert!(!EngineRole::Diarization.served_by(&loaded.config.server.roles));
    assert!(EngineRole::Diarization.served_by(&[EngineRole::All]));
}

#[test]
fn all_range_problems_are_reported_together() {
    let f = operator("[shutdown]\ndrain_s = 0\n[admission]\nmax_queue_size = 0\n");
    assert_eq!(check_file(f.path()).unwrap_err().issues().len(), 2);
}

#[test]
fn pending_marker_with_extra_keys_is_rejected() {
    let f = operator("[gpu]\nheadroom_mb = { pending = \"S1\", mb = 5 }\n");
    assert!(
        check_file(f.path())
            .unwrap_err()
            .to_string()
            .contains("unknown key `mb`")
    );
}

#[test]
fn a_pinned_asr_model_counts_against_the_budget() {
    let pinned = format!(
        "{}[models.whisper-large-v3-turbo]\nresidency = \"pinned\"\n\
         [models.whisper-large-v3-turbo.vram]\nweights_mb = 10\nworkspace_mb = 20\n",
        OVER_BUDGET.replace("= 300", "= 400")
    );
    let loaded = check_file(operator(&pinned).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(400));
    let over = pinned.replace("weights_mb = 10", "weights_mb = 11");
    let err = check_file(operator(&over).path()).unwrap_err().to_string();
    assert!(err.contains("over budget"), "{err}");
}

/// The committed 370 MB of `OVER_BUDGET`, plus a lazy Whisper of 1 000 + 2 000 MB that loads on
/// the first job. GPUM, 2026-12-06: a budget of 5 860 MB passed `config check` ("4033 of 5860
/// committed") although Whisper can never load beside the pinned models under it.
fn lazy_whisper(budget_mb: u64, extra: &str) -> String {
    format!(
        "{}[models.whisper-large-v3-turbo.vram]\nweights_mb = 1000\nworkspace_mb = 2000\n{extra}",
        OVER_BUDGET.replace("= 300", &format!("= {budget_mb}"))
    )
}

/// The registry loads the lazy Whisper with the largest lane that fits and a lane of one group is
/// its smallest, so a budget refuses speech recognition only when that smallest lease cannot fit.
/// The rows are for the default 8 groups; the turbo slot's one-group lease is taken as its
/// two-group lease, 559 of the 1307 MB workspace row (`resident_bytes` of the lane, row comments in
/// `rtx3080ti-12g.toml`): 1000 + ceil(2000 x 559 / 1307) = 1000 + 856 = 1856 MB here, beside the
/// 370 MB committed.
#[test]
fn a_budget_that_can_never_load_the_lazy_whisper_is_reported() {
    let err = check_file(operator(&lazy_whisper(2_225, "")).path())
        .unwrap_err()
        .to_string();
    assert!(err.contains("models.whisper-large-v3-turbo.vram"), "{err}");
    assert!(err.contains("never"), "{err}");
    assert!(err.contains("2226"), "{err}");
    let loaded = check_file(operator(&lazy_whisper(2_226, "")).path()).unwrap();
    assert_eq!(loaded.budget.committed_mb, Some(370));
    assert_eq!(loaded.budget.lazy_asr_mb, Some(3_000), "the full lane");
}

/// A lane of one group has no smaller lane to fall back to, so its rows are its smallest lease.
#[test]
fn a_lane_of_one_group_needs_its_whole_lease() {
    let one = "[models.whisper-large-v3-turbo.native.lane]\ngroups = 1\nwidth = 5\n";
    let err = check_file(operator(&lazy_whisper(3_369, one)).path())
        .unwrap_err()
        .to_string();
    assert!(err.contains("3370"), "{err}");
    check_file(operator(&lazy_whisper(3_370, one)).path()).unwrap();
}

#[test]
fn a_process_that_serves_no_recognition_or_runs_it_on_the_host_needs_no_whisper_room() {
    let diarization_only = lazy_whisper(400, "[server]\nroles = [\"diarization\"]\n");
    assert!(check_file(operator(&diarization_only).path()).is_ok());
    // INT8 is CUDA only, so the host names FP16 whatever the built-in default is.
    let host = lazy_whisper(
        400,
        "[models.whisper-large-v3-turbo.native]\ndevice = \"cpu\"\nweights = \"f16\"\n",
    );
    assert!(check_file(operator(&host).path()).is_ok());
}

#[test]
fn load_order_names_the_whisper_model_the_slot_serves() {
    let tiny = "[gpu]\nclasses = [\"light-tiny\"]\n";
    let ok = operator(&format!(
        "{tiny}[registry]\nload_order = [\"speakrs-community1\", \"whisper-tiny\"]\n"
    ));
    assert!(check_file(ok.path()).is_ok());
    let stale = operator(&format!(
        "{tiny}[registry]\nload_order = [\"whisper-large-v3-turbo\"]\n"
    ));
    let err = check_file(stale.path()).unwrap_err().to_string();
    assert!(
        err.contains("whisper-tiny"),
        "the error lists the id the registry knows: {err}"
    );
}

#[test]
fn load_order_names_known_models_once() {
    let ok = operator(
        "[registry]\nload_order = [\"speakrs-community1\", \"whisper-large-v3-turbo\", \
         \"parakeet-tdt-0_6b-v3\"]\n",
    );
    assert!(check_file(ok.path()).is_ok());
    let bad = operator(
        "[registry]\nload_order = [\"parakeet\", \"speakrs-community1\", \"speakrs-community1\"]\n",
    );
    let err = check_file(bad.path()).unwrap_err().to_string();
    assert!(
        err.contains("registry.load_order") && err.contains("not a model id"),
        "{err}"
    );
    assert!(err.contains("listed twice"), "{err}");
}

#[test]
fn batching_tables_follow_the_batcher_rules() {
    let ok = operator(
        "[models.whisper-large-v3-turbo.batching]\npreferred_batch_sizes = [4, 8]\n\
         max_batch = 8\nmax_queue_delay_us = 2000\n",
    );
    assert!(check_file(ok.path()).is_ok());
    let bad = operator(
        "[models.parakeet-tdt-0_6b-v3.batching]\npreferred_batch_sizes = [8, 4, 16]\n\
         max_batch = 8\nlive_open_max_batch = 9\n",
    );
    let err = check_file(bad.path()).unwrap_err().to_string();
    let p = "models.parakeet-tdt-0_6b-v3.batching";
    assert!(err.contains(&format!("{p}.preferred_batch_sizes")), "{err}");
    assert!(err.contains("strictly ascending"), "{err}");
    assert!(err.contains(&format!("{p}.live_open_max_batch")), "{err}");
}

#[test]
fn the_whisper_model_selects_the_native_runtime_by_default() {
    let loaded = check_file(operator("").path()).unwrap();
    let w = &loaded.config.models.whisper_large_v3_turbo;
    assert_eq!(w.backend, ot_engine_config::AsrRuntime::Native);
    assert_eq!((w.native.lane.groups, w.native.lane.width), (8, 5));
    assert!(
        w.native
            .dir
            .ends_with("41f01f3fe87f28c78e2fbf8b568835947dd65ed9")
    );
    // The shipped default storage. INT8 becomes the default only when its accuracy rows pass,
    // then this line and `weights` in config/defaults.toml change, nothing else
    // (provisioning and the served directory follow the default: ot-engine-server's
    // tests/export_whisper.rs).
    assert_eq!(w.native.weights, ot_engine_config::NativeWeights::F16);
}

#[test]
fn int8_weights_are_read_and_refused_on_the_host_reference() {
    let int8 = "[models.whisper-large-v3-turbo.native]\nweights = \"i8\"\n";
    let loaded = check_file(operator(int8).path()).unwrap();
    let native = &loaded.config.models.whisper_large_v3_turbo.native;
    assert_eq!(native.weights, ot_engine_config::NativeWeights::I8);
    let on_cpu = format!("{int8}device = \"cpu\"\n");
    let err = check_file(operator(&on_cpu).path()).unwrap_err();
    assert!(
        err.issues()
            .iter()
            .any(|i| i.key_path == "models.whisper-large-v3-turbo.native.weights"),
        "{err}"
    );
}

#[test]
fn native_lane_shapes_and_runtimes_outside_the_supported_set_are_refused() {
    for (text, key) in [
        (
            "[models.whisper-large-v3-turbo.native.lane]\nwidth = 9\n",
            "models.whisper-large-v3-turbo.native.lane.width",
        ),
        (
            "[models.whisper-large-v3-turbo.native.lane]\ngroups = 0\n",
            "models.whisper-large-v3-turbo.native.lane.groups",
        ),
        (
            "[models.whisper-large-v3-turbo.native]\nsteps_per_check = 0\n",
            "models.whisper-large-v3-turbo.native.steps_per_check",
        ),
        (
            "[models.whisper-large-v3-turbo.native]\ndir = \" \"\n",
            "models.whisper-large-v3-turbo.native.dir",
        ),
        (
            "[models.whisper-large-v3-turbo.native]\nmodel = \"parakeet-tdt-0_6b-v3\"\n",
            "models.whisper-large-v3-turbo.native.model",
        ),
        (
            "[models.whisper-large-v3-turbo]\nbackend = \"scriptrs\"\n",
            "models.whisper-large-v3-turbo.backend",
        ),
        (
            "[models.parakeet-tdt-0_6b-v3]\nbackend = \"native\"\n",
            "models.parakeet-tdt-0_6b-v3.backend",
        ),
        (
            "[models.parakeet-tdt-0_6b-v2]\nbackend = \"native\"\n",
            "models.parakeet-tdt-0_6b-v2.backend",
        ),
        (
            "[models.parakeet-tdt-0_6b-v2.batching]\nmax_batch = 8\n\
             [models.parakeet-tdt-0_6b-v2.scriptrs]\ndecoder_rows = 4\n",
            "models.parakeet-tdt-0_6b-v2.scriptrs.decoder_rows",
        ),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
}

#[test]
fn the_language_id_thresholds_are_a_probability_and_a_small_probe_count() {
    let loaded = check_file(operator("").path()).unwrap();
    assert!((loaded.config.lid.min_confidence - 0.5).abs() < f32::EPSILON);
    assert_eq!(loaded.config.lid.verify_probes, 3);
    for (text, key) in [
        ("[lid]\nmin_confidence = 0.0\n", "lid.min_confidence"),
        ("[lid]\nmin_confidence = 1.5\n", "lid.min_confidence"),
        ("[lid]\nverify_probes = 9\n", "lid.verify_probes"),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
    assert!(
        check_file(operator("[lid]\nverify_probes = 0\nmin_confidence = 1.0\n").path()).is_ok()
    );
}

#[test]
fn text_roles_name_each_role_once_and_all_alone() {
    let ok = operator("[text]\nroles = [\"text.embed\", \"text.rerank\"]\n");
    assert!(check_file(ok.path()).is_ok());
    let none = operator("[text]\nroles = []\n");
    assert!(check_file(none.path()).is_ok());
    let twice = operator("[text]\nroles = [\"text.pii\", \"text.pii\"]\n");
    let err = check_file(twice.path()).unwrap_err().to_string();
    assert!(
        err.contains("text.roles") && err.contains("listed twice"),
        "{err}"
    );
    let mixed = operator("[text]\nroles = [\"all\", \"text.pii\"]\n");
    let err = check_file(mixed.path()).unwrap_err().to_string();
    assert!(err.contains("must be listed alone"), "{err}");
    let zero = operator("[text]\nworkers = 0\n");
    let err = check_file(zero.path()).unwrap_err().to_string();
    assert!(err.contains("text.workers"), "{err}");
}

#[test]
fn a_gender_clip_cap_outside_two_to_twenty_seconds_is_rejected() {
    for bad in ["1.5", "20.5"] {
        let f = operator(&format!("[models.gender]\nmax_clip_seconds = {bad}\n"));
        let err = check_file(f.path()).unwrap_err().to_string();
        assert!(err.contains("models.gender.max_clip_seconds"), "{err}");
    }
    let f = operator("[models.gender]\nmax_clip_seconds = 2.0\n");
    assert!(check_file(f.path()).is_ok());
}

#[test]
fn an_alignment_chunk_outside_one_to_twenty_seconds_is_rejected() {
    for bad in ["0.5", "20.5"] {
        let f = operator(&format!("[models.align]\nmax_chunk_seconds = {bad}\n"));
        let err = check_file(f.path()).unwrap_err().to_string();
        assert!(err.contains("models.align.max_chunk_seconds"), "{err}");
    }
    let f = operator("[models.align]\nmax_chunk_seconds = 20.0\n");
    assert!(check_file(f.path()).is_ok());
    let unknown = operator("[models.align.xx]\ndir = \"/m\"\n");
    assert!(check_file(unknown.path()).is_err());
}

#[test]
fn parakeet_scriptrs_defaults_are_scriptrs_own_and_rows_must_hold_max_batch() {
    let loaded = check_file(operator("").path()).unwrap();
    let p = &loaded.config.models.parakeet_tdt_0_6b_v3;
    assert_eq!(
        (
            p.scriptrs.decoder_rows,
            p.scriptrs.frames_per_batch,
            p.scriptrs.min_batch
        ),
        (64, 8192, 6)
    );
    assert_eq!((p.slices.min_s, p.slices.max_s), (240, 600));
    assert!(
        p.scriptrs
            .dir
            .ends_with("01ffcdb65d1e0087f4f12bbe87f5413f9b429626")
    );
    let err = check_file(
        operator(
            "[models.parakeet-tdt-0_6b-v3.batching]\nmax_batch = 32\n\
             [models.parakeet-tdt-0_6b-v3.scriptrs]\ndecoder_rows = 16\n",
        )
        .path(),
    )
    .unwrap_err()
    .to_string();
    assert!(
        err.contains("models.parakeet-tdt-0_6b-v3.scriptrs.decoder_rows"),
        "{err}"
    );
    let err = check_file(operator("[models.parakeet-tdt-0_6b-v3.slices]\nmin_s = 700\n").path())
        .unwrap_err()
        .to_string();
    assert!(err.contains("models.parakeet-tdt-0_6b-v3.slices"), "{err}");
}

/// GPUM, 2026-12-06: the default `/models` is the read-only models root, so every start logged
/// "the tuned GEMM algorithms were not saved" and planned its products again. The tune belongs on
/// the volume the engine writes and keeps: the spool's.
#[test]
fn the_gemm_tune_defaults_to_the_writable_spool_volume_not_the_models_root() {
    let c = check_file(operator("").path()).unwrap().config;
    let tune = &c.models.whisper_large_v3_turbo.native.tune_volume;
    assert_ne!(tune, "/models");
    assert_eq!(tune, &c.scratch.spool_dir);
}

/// A.3 moved the 5270 MB of the retired Python worker out of the gate card's profile: the engine
/// takes what other processes hold from NVML, so a declared reservation would count it twice.
#[test]
fn the_gate_card_profile_reserves_no_external_memory() {
    let profile = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles/rtx3080ti-12g.toml");
    let c = check_file(&profile).unwrap().config;
    assert_eq!(c.gpu.reserved_external_mb.value(), Some(&0));
}

/// speakrs' lease is what the diarization models take on the card, measured across the real
/// workloads, plus the margin at which the engine counts an overrun (10 %). With live sessions
/// beside batch work (wave Dec-13 step 6) the engine's lease watch read 3,644,642,280 B taken,
/// 3475.8 MiB, other models' leases (the gender classifier, the live copy) subtracted; the batch-only
/// peak (2482 MiB over 24 AMI and ICSI recordings) was lower. The CUDA context is in no lease.
#[test]
fn the_gate_card_speakrs_lease_is_its_measured_peak_plus_the_overrun_margin() {
    let profile = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles/rtx3080ti-12g.toml");
    let c = check_file(&profile).unwrap().config;
    let vram = &c.models.speakrs_community1.vram;
    let (weights, workspace) = (
        *vram.weights_mb.value().unwrap(),
        *vram.workspace_mb.value().unwrap(),
    );
    assert_eq!((weights, workspace), (33, 3791));
    // Measured peak 3,644,642,280 B (live beside batch), plus 10 %.
    let lease = weights + workspace;
    assert!(
        lease * 1024 * 1024 * 10 >= 3_644_642_280 * 11,
        "the lease is below the measured peak plus the overrun margin: {lease}"
    );
    assert!(
        lease * 1024 * 1024 * 10 <= 3_644_642_280 * 12,
        "the lease is more than 20 % over what the lease watch measured: {lease}"
    );
}

/// The live diarizer's own copy of the speakrs models is pinned at start beside the batch copy, so
/// the budget counts its lease: the weights plus `live.diar.workspace_mb`. On the gate card the
/// engine process took 868 MiB more at ready with the copy than without it (nvidia-smi, 1532 against
/// 2400 MiB, 2026-12-08), so the lease covers that, and the gate card still holds every pinned
/// lease and the lazy Whisper.
#[test]
fn the_gate_card_budget_counts_the_live_diarizer_copy_and_still_fits() {
    let profile = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles/rtx3080ti-12g.toml");
    let loaded = check_file(&profile).unwrap();
    let c = &loaded.config;
    let weights = *c.models.speakrs_community1.vram.weights_mb.value().unwrap();
    let copy = weights + u64::from(c.live.diar.workspace_mb);
    assert!(
        copy >= 868,
        "the copy's lease {copy} MB covers the measured 868 MiB"
    );
    let text = std::fs::read_to_string(&profile).unwrap();
    let without = check_file(operator(&format!("{text}\n[live.diar]\nworkspace_mb = 0\n")).path());
    let without = without.unwrap().budget.committed_mb.unwrap();
    let b = &loaded.budget;
    let (budget, committed, lazy) = (
        b.budget_mb.unwrap(),
        b.committed_mb.unwrap(),
        b.lazy_asr_mb.unwrap(),
    );
    assert_eq!(
        committed,
        without + copy,
        "the copy is in the committed sum"
    );
    // 6907 before the live reserve (WFIX5), plus 4 sessions x 15 MiB.
    assert_eq!((budget, committed, lazy), (11_908, 6_967, 2_852));
    assert!(
        committed + lazy <= budget,
        "{committed} + {lazy} > {budget}"
    );
}

/// The Whisper rows are the native lane's derived lease at 8 lane groups, 2852 MiB (GPUM measured
/// that lane while it held 36 decode-capture rows at more than 2967 and at most 3167 MiB; the same
/// sum with them is 3068), not the CTranslate2-era 1545 + 2830.
#[test]
fn the_gate_card_profile_carries_the_native_whisper_footprint() {
    let profile = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles/rtx3080ti-12g.toml");
    let c = check_file(&profile).unwrap().config;
    let vram = &c.models.whisper_large_v3_turbo.vram;
    let total = vram.weights_mb.value().unwrap() + vram.workspace_mb.value().unwrap();
    assert_eq!(total, 2852);
    assert_eq!(c.models.whisper_large_v3_turbo.native.lane.groups, 8);
}

#[test]
fn playback_waits_past_the_players_first_byte_limit_are_rejected() {
    // hls.js gives up on a request with no first byte in 10 s; the engine must answer 503 first.
    let f = operator("[playback]\nsegment_wait_s = 12\nsession_ttl_s = 10\n");
    let err = check_file(f.path()).unwrap_err().to_string();
    assert!(err.contains("playback.segment_wait_s"), "{err}");
    assert!(
        err.contains("playback.session_ttl_s"),
        "a TTL under the idle time: {err}"
    );
}

#[test]
fn the_default_playback_bounds_pass() {
    let f = operator("[playback]\nmax_sessions = 4\n");
    assert!(check_file(f.path()).is_ok());
}

#[test]
fn a_playback_niceness_outside_the_unix_range_is_rejected() {
    let err = check_file(operator("[playback]\nnice = 20\n").path())
        .unwrap_err()
        .to_string();
    assert!(err.contains("playback.nice"), "{err}");
    assert!(check_file(operator("[playback]\nnice = 0\n").path()).is_ok());
}

#[test]
fn live_slots_without_a_key_directory_are_rejected() {
    let f = operator("[live]\nmax_streams = 4\nkeys_dir = \"\"\n");
    let err = check_file(f.path()).unwrap_err();
    let issue = err
        .issues()
        .iter()
        .find(|i| i.key_path == "live.keys_dir")
        .unwrap_or_else(|| panic!("{err}"));
    assert!(issue.layer.contains("operator file"), "{issue}");
    // With no slot configured the same empty directory is fine: live is off. (The defaults give
    // re-decode and streaming slots to every GPU profile, so "no slot" is spelled out.)
    check_file(
        operator(
            "[live]\nkeys_dir = \"\"\nmax_streams = 0\n\
             max_redecode_sessions = { parakeet = 0, whisper = 0 }\n",
        )
        .path(),
    )
    .unwrap();
    for (text, key) in [
        (
            "[live]\nmax_redecode_sessions = { parakeet = 2, whisper = 0 }\nengine_name = \"Engine_1\"\n",
            "live.engine_name",
        ),
        ("[live]\nmax_streams = 1\nring_s = 1\n", "live.ring_s"),
        (
            "[live]\nmax_streams = 1\nstream_vram_mb = 0\n",
            "live.stream_vram_mb",
        ),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
}

/// Each streaming set carries the word-time bias measured at the default lookahead (6, FP16, AMI
/// dev): English +0.29 s, Nemotron 3.5 +0.35 s, so the offsets are -290 and -350 ms. The other
/// lookaheads were not measured and are not shifted.
#[test]
fn the_streaming_sets_carry_their_measured_timing_offsets() {
    use ot_engine_config::LiveStreamingSet;
    assert_eq!(LiveStreamingSet::NemotronEn.timing_offset_ms(6), -290);
    assert_eq!(LiveStreamingSet::Nemotron35.timing_offset_ms(6), -350);
    for set in LiveStreamingSet::ALL {
        for &lookahead in set.lookaheads().iter().filter(|&&l| l != 6) {
            assert_eq!(set.timing_offset_ms(lookahead), 0, "{set:?} at {lookahead}");
        }
    }
}

/// The streaming model table: a lookahead the model was not trained with, an empty batch, an
/// unknown precision or key, and a missing set directory while streaming slots are configured
/// are each refused by name.
#[test]
fn the_live_streaming_table_is_checked() {
    let loaded = check_file(operator("[live]\nmax_streams = 1\n").path()).unwrap();
    let s = &loaded.config.live.streaming;
    assert_eq!(
        (s.lookahead, s.precision, s.max_batch, s.weights_mb),
        (6, LiveStreamingPrecision::Fp16, 32, 2358)
    );
    assert_eq!((s.batch_window_ms, s.tick_deadline_ms), (40, 2000));
    check_file(operator("[live.streaming]\nbatch_window_ms = 0\n").path()).unwrap();
    // Each set takes the lookaheads its model was trained with (scriptrs `StreamingConfig`).
    for (set, lookaheads, refused) in [
        ("nemotron-speech-streaming-en-0_6b", [0, 1, 6, 13], 3),
        ("nemotron-3_5-asr-streaming-0_6b", [0, 3, 6, 13], 1),
    ] {
        for lookahead in lookaheads {
            let text = format!("[live.streaming]\nset = \"{set}\"\nlookahead = {lookahead}\n");
            check_file(operator(&text).path()).unwrap();
        }
        let text = format!("[live.streaming]\nset = \"{set}\"\nlookahead = {refused}\n");
        let err = check_file(operator(&text).path()).unwrap_err();
        assert!(
            err.issues()
                .iter()
                .any(|i| i.key_path == "live.streaming.lookahead"),
            "{set} at {refused}: {err}"
        );
    }
    check_file(operator("[live.streaming]\nprecision = \"fp32\"\n").path()).unwrap();
    for (text, key) in [
        (
            "[live.streaming]\nlookahead = 2\n",
            "live.streaming.lookahead",
        ),
        (
            "[live.streaming]\nmax_batch = 0\n",
            "live.streaming.max_batch",
        ),
        (
            "[live.streaming]\nweights_mb = 0\n",
            "live.streaming.weights_mb",
        ),
        (
            "[live]\nmax_streams = 1\n[live.streaming]\ndir = \"\"\n",
            "live.streaming.dir",
        ),
        (
            "[live.streaming]\nbatch_window_ms = 501\n",
            "live.streaming.batch_window_ms",
        ),
        (
            "[live.streaming]\ntick_deadline_ms = 99\n",
            "live.streaming.tick_deadline_ms",
        ),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
    // With streaming off an empty directory is not used, so it is not an error.
    check_file(operator("[live]\nmax_streams = 0\n[live.streaming]\ndir = \"\"\n").path()).unwrap();
    for text in [
        "[live.streaming]\nprecision = \"bf16\"\n",
        "[live.streaming]\nchunk_ms = 560\n",
        "[live.streaming]\nset = \"nemotron-speech-streaming-de\"\n",
    ] {
        assert!(check_file(operator(text).path()).is_err(), "{text}");
    }
}

/// An empty list is a working deployment, not an error: the page's own origin is always allowed
/// (`ot-engine-live` `origin_allowed`), so a same-origin SPA (nginx, the Vite proxy, any port)
/// needs no entry; a hard-coded dev port as the only entry serves one development setup.
#[test]
fn live_slots_with_no_listed_origin_pass() {
    check_file(operator("[live]\nmax_streams = 1\nallowed_origins = []\n").path()).unwrap();
}

/// One engine's slot count can be raised from the environment without restating the other
/// (docs-site operations/engine-preview.md, "Live sessions").
#[test]
fn one_re_decode_slot_count_is_set_from_the_environment() {
    let env = MapEnv::new([("OT_ENGINE__LIVE__MAX_REDECODE_SESSIONS__PARAKEET", "6")]);
    let base = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap();
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &env,
        gpu: None,
    })
    .unwrap();
    let r = loaded.config.live.max_redecode_sessions;
    assert_eq!(r.parakeet, 6);
    assert_eq!(r.whisper, base.config.live.max_redecode_sessions.whisper);
}

/// The shipped compose passes the API's `CORS_ORIGINS` as `OT_ENGINE__LIVE__ALLOWED_ORIGINS`, so
/// the engine accepts every form that setting takes (`.env.example`: comma-separated or a JSON
/// list), including the JSON list after `opentr.sh` sources `.env` (bash strips its quotes), and
/// unset (empty). Entries are compared as the API compares them: case and a trailing `/` ignored.
#[test]
fn live_allowed_origins_take_every_form_of_cors_origins() {
    let a = "https://a.example";
    let b = "https://b.example:8443";
    for (value, want) in [
        ("", vec![]),
        ("https://a.example", vec![a]),
        ("https://A.example/, https://b.example:8443", vec![a, b]),
        (
            r#"["https://a.example","https://b.example:8443"]"#,
            vec![a, b],
        ),
        ("[https://a.example,https://b.example:8443]", vec![a, b]),
    ] {
        let env = MapEnv::new([("OT_ENGINE__LIVE__ALLOWED_ORIGINS", value)]);
        let loaded = load(&LoadInputs {
            operator_file: None,
            env: &env,
            gpu: None,
        })
        .unwrap_or_else(|e| panic!("{value:?}: {e}"));
        assert_eq!(loaded.config.live.allowed_origins, want, "{value:?}");
    }
    let listed =
        check_file(operator("[live]\nallowed_origins = [\"HTTPS://C.example/\"]\n").path())
            .unwrap();
    assert_eq!(listed.config.live.allowed_origins, ["https://c.example"]);
}

#[test]
fn live_voiceprint_bounds_load_from_defaults_and_out_of_range_ones_are_rejected() {
    let loaded = check_file(operator("[live]\nmax_streams = 1\n").path()).unwrap();
    let vp = loaded.config.live.voiceprint;
    assert_eq!(
        (
            vp.index_memory_mb,
            vp.max_indexes,
            vp.max_profiles_per_index
        ),
        (512, 256, 250_000)
    );
    assert_eq!(
        (vp.revalidate_s, vp.call.attempts, vp.load.timeout_ms),
        (60, 3, 60_000)
    );
    for (layer, key) in [
        ("index_memory_mb = 0", "live.voiceprint.index_memory_mb"),
        ("max_indexes = 0", "live.voiceprint.max_indexes"),
        ("delete_log = 0", "live.voiceprint.delete_log"),
        (
            "max_profiles_per_index = 0",
            "live.voiceprint.max_profiles_per_index",
        ),
        ("revalidate_s = 1", "live.voiceprint.revalidate_s"),
        ("chunk_timeout_ms = 10", "live.voiceprint.chunk_timeout_ms"),
        (
            "call = { timeout_ms = 2000, attempts = 0, backoff_ms = 100 }",
            "live.voiceprint.call.attempts",
        ),
        (
            "load = { timeout_ms = 5, attempts = 3, backoff_ms = 500 }",
            "live.voiceprint.load.timeout_ms",
        ),
        (
            "load = { timeout_ms = 60000, attempts = 3, backoff_ms = 600000 }",
            "live.voiceprint.load.backoff_ms",
        ),
    ] {
        let f = operator(&format!(
            "[live]\nmax_streams = 1\n[live.voiceprint]\n{layer}\n"
        ));
        let err = check_file(f.path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
}

#[test]
fn a_live_archive_endpoint_needs_its_bucket_and_credentials() {
    let f = operator("[live]\nmax_streams = 1\n[live.archive]\nendpoint = \"http://minio:9000\"\n");
    let err = check_file(f.path()).unwrap_err();
    for key in [
        "live.archive.bucket",
        "live.archive.access_key_file",
        "live.archive.secret_key_file",
    ] {
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
    // No endpoint: the archive is off and nothing else is asked of it.
    check_file(operator("[live]\nmax_streams = 1\n").path()).unwrap();
}

#[test]
fn the_live_archive_segment_queue_and_delay_are_bounded() {
    let base = "[live]\nmax_streams = 1\n[live.archive]\nendpoint = \"http://minio:9000\"\nbucket = \"b\"\naccess_key_file = \"/k\"\nsecret_key_file = \"/s\"\n";
    check_file(operator(base).path()).unwrap();
    for (extra, key) in [
        ("segment_s = 1\n", "live.archive.segment_s"),
        ("segment_s = 61\n", "live.archive.segment_s"),
        // Less than the segment being written plus one queued.
        (
            "segment_s = 10\nmax_pending_s = 19\n",
            "live.archive.max_pending_s",
        ),
        ("delayed_after_s = 0\n", "live.archive.delayed_after_s"),
        (
            "max_pending_s = 40\ndelayed_after_s = 41\n",
            "live.archive.delayed_after_s",
        ),
    ] {
        let err = check_file(operator(&format!("{base}{extra}")).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{extra}: {err}"
        );
    }
}

#[test]
fn the_live_redecode_and_endpoint_constants_are_checked() {
    for (text, key) in [
        (
            "[live]\nmax_streams = 1\n[live.redecode]\nhop_ms = 0\n",
            "live.redecode.hop_ms",
        ),
        (
            "[live]\nmax_streams = 1\n[live.redecode]\nwindow_deadline_ms = 10\n",
            "live.redecode.window_deadline_ms",
        ),
        (
            "[live]\nmax_streams = 1\n[live.redecode]\npreroll_s = -0.1\n",
            "live.redecode.preroll_s",
        ),
        (
            "[live]\nmax_streams = 1\n[live.redecode]\nlanguage_lock_voiced_s = 0.0\n",
            "live.redecode.language_lock_voiced_s",
        ),
        (
            "[live]\nmax_streams = 1\n[live.redecode.whisper]\nframe_threshold = 0\n",
            "live.redecode.whisper.frame_threshold",
        ),
        (
            "[live]\nmax_streams = 1\n[live.endpoint]\nthreshold = 0.3\n",
            "live.endpoint.neg_threshold",
        ),
        (
            "[live]\nmax_streams = 1\n[live.endpoint]\nrule3_max_utterance_s = nan\n",
            "live.endpoint.rule3_max_utterance_s",
        ),
        (
            "[live]\nmax_streams = 1\n[live.endpoint.redecode]\nrule2_silence_s = 0.0\n",
            "live.endpoint.redecode.rule2_silence_s",
        ),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
    // The shipped defaults are the references' constants and pass.
    check_file(operator("[live]\nmax_streams = 1\n").path()).unwrap();
}

#[test]
fn live_diar_settings_load_from_defaults_and_out_of_range_ones_are_rejected() {
    let loaded = check_file(operator("[live]\nmax_streams = 1\n").path()).unwrap();
    let d = loaded.config.live.diar;
    assert_eq!((d.tick_ms, d.step_ms, d.latency_ms), (500, 500, 1_000));
    assert_eq!(
        (d.tau_active, d.rho_update, d.delta_new),
        (0.507, 0.006, 1.057)
    );
    assert_eq!(d.max_speakers, 0, "no cap on speakers by default");
    assert!(!d.consolidation, "consolidation is off until measured");
    assert_eq!(
        (d.consolidation_every_ms, d.consolidation_span_ms),
        (60_000, 600_000)
    );
    assert_eq!((d.consolidation_min_cosine, d.relabel_margin), (0.75, 0.1));
    for (layer, key) in [
        ("tick_ms = 5", "live.diar.tick_ms"),
        ("step_ms = 50", "live.diar.step_ms"),
        ("latency_ms = 250", "live.diar.latency_ms"),
        ("latency_ms = 1250", "live.diar.latency_ms"),
        ("latency_ms = 20000", "live.diar.latency_ms"),
        ("tau_active = 0.0", "live.diar.tau_active"),
        ("rho_update = 1.5", "live.diar.rho_update"),
        ("delta_new = 2.5", "live.diar.delta_new"),
        ("max_windows_per_tick = 0", "live.diar.max_windows_per_tick"),
        ("call_deadline_ms = 10", "live.diar.call_deadline_ms"),
        (
            "consolidation_every_ms = 1000",
            "live.diar.consolidation_every_ms",
        ),
        (
            "consolidation_span_ms = 30000",
            "live.diar.consolidation_span_ms",
        ),
        (
            "consolidation_span_ms = 7200000",
            "live.diar.consolidation_span_ms",
        ),
        (
            "consolidation_min_cosine = 0.0",
            "live.diar.consolidation_min_cosine",
        ),
        ("relabel_margin = 1.5", "live.diar.relabel_margin"),
    ] {
        let f = operator(&format!("[live]\nmax_streams = 1\n[live.diar]\n{layer}\n"));
        let err = check_file(f.path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
}

/// The Parakeet stage under the read-only `scratch.root` failed every load with EROFS.
/// A directory the engine writes that an operator moves under the root is refused at start.
#[test]
fn a_directory_the_engine_writes_is_refused_under_the_read_only_scratch_root() {
    for key in [
        "[scratch]\nspool_dir = \"/scratch/opentranscribe/spool\"",
        "[openai]\nupload_dir = \"/scratch/opentranscribe/uploads\"",
        "[playback]\ncache_dir = \"/scratch/opentranscribe\"",
        "[models.whisper-large-v3-turbo.native]\ntune_volume = \"/scratch/opentranscribe/t\"",
    ] {
        let err = check_file(operator(&format!("{key}\n")).path())
            .unwrap_err()
            .to_string();
        assert!(err.contains("read-only scratch.root"), "{key}: {err}");
    }
    check_file(operator("[scratch]\nspool_dir = \"/scratch/opentranscribe-spool\"\n").path())
        .unwrap();
}

/// `openai.upload_dir` unset follows `scratch.spool_dir`; set, it is taken as written.
#[test]
fn the_upload_directory_defaults_under_the_spool_directory() {
    let moved = check_file(operator("[scratch]\nspool_dir = \"/data/spool\"\n").path()).unwrap();
    assert_eq!(moved.config.openai_upload_dir(), "/data/spool/uploads");
    let default = check_file(operator("").path()).unwrap();
    assert_eq!(default.config.openai.upload_dir, None);
    assert_eq!(
        default.config.openai_upload_dir(),
        format!("{}/uploads", default.config.scratch.spool_dir)
    );
    let set = check_file(operator("[openai]\nupload_dir = \"/data/up\"\n").path()).unwrap();
    assert_eq!(set.config.openai_upload_dir(), "/data/up");
}

/// The live control loop ships off (`live.control = "static"`), with the plan's loop values ready
/// for an operator who opts in; they wait for the live-under-batch-load rows.
#[test]
fn live_control_is_static_by_default_with_the_loop_values_ready() {
    let live = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap()
    .config
    .live;
    assert_eq!(live.control, LiveControl::Static);
    let a = &live.aimd;
    assert_eq!(
        (a.window_ms, a.steps, a.recover_windows, a.min_samples),
        (2_000, 16, 1, 10)
    );
    assert_eq!(a.budget_ms.get("nvidia_streaming"), Some(&150));
    assert_eq!(a.budget_ms.len(), 1);
}

/// "aimd" on an engine where no watched engine has a slot would watch nothing; the defaults
/// budget only the streaming engine, so with its slots off there is nothing to watch. A budget for
/// a re-decode engine with slots (its window latency) gives the loop something to watch.
#[test]
fn live_control_that_would_watch_nothing_is_rejected() {
    let off = "[live]\ncontrol = \"aimd\"\nmax_streams = 0\n";
    let err = check_file(operator(off).path()).unwrap_err();
    assert!(
        err.issues().iter().any(|i| i.key_path == "live.control"),
        "{err}"
    );
    check_file(operator("[live]\nmax_streams = 1\ncontrol = \"aimd\"\n").path()).unwrap();
    let parakeet = "[live]\ncontrol = \"aimd\"\nmax_streams = 0\n[live.aimd]\nbudget_ms = { parakeet = 1500 }\n";
    check_file(operator(parakeet).path()).unwrap();
    let no_slot = "[live]\ncontrol = \"aimd\"\nmax_streams = 0\nmax_redecode_sessions = { parakeet = 0, whisper = 1 }\n\
                   [live.aimd]\nbudget_ms = { parakeet = 1500 }\n";
    let err = check_file(operator(no_slot).path()).unwrap_err();
    assert!(
        err.issues().iter().any(|i| i.key_path == "live.control"),
        "a budget for an engine with no slot watches nothing: {err}"
    );
    assert!(check_file(operator("[live]\ncontrol = \"fast\"\n").path()).is_err());
}

#[test]
fn live_control_loop_values_out_of_range_are_rejected() {
    for (text, key) in [
        ("[live.aimd]\nwindow_ms = 10\n", "live.aimd.window_ms"),
        ("[live.aimd]\nsteps = 0\n", "live.aimd.steps"),
        (
            "[live.aimd]\nrecover_windows = 0\n",
            "live.aimd.recover_windows",
        ),
        ("[live.aimd]\nmin_samples = 0\n", "live.aimd.min_samples"),
        (
            "[live.aimd]\nbudget_ms = { nvidia_streaming = 0 }\n",
            "live.aimd.budget_ms.nvidia_streaming",
        ),
        (
            "[live.aimd]\nbudget_ms = { nvidia_streaming = 150, vosk = 900 }\n",
            "live.aimd.budget_ms.vosk",
        ),
    ] {
        let err = check_file(operator(text).path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{key}: {err}"
        );
    }
}
