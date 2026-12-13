//! Budget and range checks. Every issue names the key path, the value and the layer.

mod fleet;
mod mirror;

use crate::error::Issue;
use crate::profile::GpuFacts;
use crate::resolvable::Resolvable;
use crate::schema::{
    AsrRuntime, BatchingConfig, CpuBudgetConfig, DecodeConfig, EngineConfig, EngineRole, LidConfig,
    NativeDevice, NativeWeights, ParakeetModelConfig, Residency, SpeakrsMode, TextRole,
};

mod live;

/// The VRAM budget check. Both numbers are `None` while any term of the sum is pending.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct BudgetSummary {
    /// `gpu.vram_budget_mb`, if known.
    pub budget_mb: Option<u64>,
    /// Pinned weights + workspaces + arena + headroom + external reservation + the live
    /// reserve, if all known.
    pub committed_mb: Option<u64>,
    /// What the lazy native Whisper takes when its first job loads it, beyond `committed_mb`, if
    /// this process serves recognition on the card and the figure is known.
    pub lazy_asr_mb: Option<u64>,
}

struct Checker<'a> {
    origin: &'a dyn Fn(&str) -> String,
    issues: Vec<Issue>,
}

impl Checker<'_> {
    fn fail(&mut self, key: &str, value: impl ToString, message: impl Into<String>) {
        self.issues.push(Issue {
            key_path: key.to_owned(),
            value: value.to_string(),
            layer: (self.origin)(key),
            message: message.into(),
        });
    }

    fn range(&mut self, key: &str, value: u64, lo: u64, hi: u64) {
        if !(lo..=hi).contains(&value) {
            self.fail(key, value, format!("must be between {lo} and {hi}"));
        }
    }

    fn at_least_one(&mut self, key: &str, value: u64) {
        self.range(key, value, 1, u64::MAX);
    }

    fn resolved_range(&mut self, key: &str, value: &Resolvable<u32>, lo: u64, hi: u64) {
        if let Some(v) = value.value() {
            self.range(key, u64::from(*v), lo, hi);
        }
    }

    fn bind(&mut self, key: &str, value: &str) {
        if value.parse::<std::net::SocketAddr>().is_err() {
            self.fail(key, value, "must be a socket address such as 0.0.0.0:8710");
        }
    }
}

/// Check ranges, then the VRAM budget.
///
/// `gpu` is the card, when known: the budget may not exceed its total.
///
/// # Errors
/// Every problem found, not only the first.
pub fn validate(
    c: &EngineConfig,
    gpu: Option<&GpuFacts>,
    origin: &dyn Fn(&str) -> String,
) -> Result<BudgetSummary, Vec<Issue>> {
    validate_sized(c, gpu, origin, None)
}

/// [`validate`], with the least the lazy Whisper can lease when the model's dimensions gave it
/// (`smallest_whisper_mb`, the whole resident model at one group). Without it the smallest lane
/// is bounded from the turbo slot's measured rows ([`smallest_lane_workspace_mb`]).
pub(crate) fn validate_sized(
    c: &EngineConfig,
    gpu: Option<&GpuFacts>,
    origin: &dyn Fn(&str) -> String,
    smallest_whisper_mb: Option<u64>,
) -> Result<BudgetSummary, Vec<Issue>> {
    let mut k = Checker {
        origin,
        issues: Vec::new(),
    };
    ranges(&mut k, c);
    live::live(&mut k, &c.live);
    let summary = budget(&mut k, c, gpu, smallest_whisper_mb);
    if k.issues.is_empty() {
        Ok(summary)
    } else {
        Err(k.issues)
    }
}

fn ranges(k: &mut Checker<'_>, c: &EngineConfig) {
    let a = &c.admission;
    k.at_least_one(
        "admission.max_audio_seconds_in_flight",
        a.max_audio_seconds_in_flight,
    );
    k.at_least_one("admission.max_queue_size", a.max_queue_size.into());
    k.at_least_one("admission.unknown_duration_s", a.unknown_duration_s);
    k.range("admission.load_wait_s", a.load_wait_s, 1, 600);
    if !(0.0..=0.5).contains(&a.backfill_min_share) {
        k.fail(
            "admission.backfill_min_share",
            a.backfill_min_share,
            "must be between 0 and 0.5",
        );
    }
    let e = &c.pipeline.edges;
    k.at_least_one("pipeline.edges.fetch_decode", e.fetch_decode.into());
    k.at_least_one("pipeline.edges.decode_diar", e.decode_diar.into());
    k.at_least_one("pipeline.edges.diar_post", e.diar_post.into());
    decode(k, &c.decode);
    class_sources(k, c);
    k.at_least_one("scratch.spool_max_bytes", c.scratch.spool_max_bytes);
    writable_outside_scratch_root(k, c);
    let s = &c.server;
    k.bind("server.http_bind", &s.http_bind);
    k.bind("server.grpc_bind", &s.grpc_bind);
    k.range(
        "server.max_message_bytes",
        s.max_message_bytes,
        1 << 10,
        1 << 30,
    );
    k.range(
        "server.result_chunk_bytes",
        s.result_chunk_bytes,
        1,
        s.max_message_bytes,
    );
    k.range("server.result_ttl_s", s.result_ttl_s, 1, 86_400);
    k.at_least_one("server.result_cache_max", s.result_cache_max.into());
    k.range("shutdown.drain_s", c.shutdown.drain_s, 1, 600);
    k.range(
        "observability.nvml_sample_ms",
        c.observability.nvml_sample_ms,
        100,
        60_000,
    );
    model_ranges(k, c);
    registry(k, c);
    fleet::fleet(k, c);
    mirror::mirror(k, c);
    text(k, c);
    cpu(k, c);
    roles(k, c);
    openai(k, c);
    playback(k, c);
    let light = c.models.parakeet_tdt_ctc_110m.as_ref();
    let mut batchers = vec![
        (
            "whisper-large-v3-turbo",
            &c.models.whisper_large_v3_turbo.batching,
        ),
        (
            "parakeet-tdt-0_6b-v3",
            &c.models.parakeet_tdt_0_6b_v3.batching,
        ),
        (
            "parakeet-tdt-0_6b-v2",
            &c.models.parakeet_tdt_0_6b_v2.batching,
        ),
    ];
    batchers.extend(light.map(|m| ("parakeet-tdt-ctc-110m", &m.batching)));
    for (id, b) in batchers {
        batching(k, &format!("models.{id}.batching"), b);
    }
    runtimes(k, c);
    parakeet(k, "parakeet-tdt-0_6b-v3", &c.models.parakeet_tdt_0_6b_v3);
    parakeet(k, "parakeet-tdt-0_6b-v2", &c.models.parakeet_tdt_0_6b_v2);
    if let Some(m) = light {
        parakeet(k, "parakeet-tdt-ctc-110m", m);
    }
    lid(k, &c.lid);
}

/// The decode child: concurrency, read size, the first-audio and speed watchdogs, its
/// address space and the input spool cap.
fn decode(k: &mut Checker<'_>, d: &DecodeConfig) {
    k.resolved_range("decode.concurrency", &d.concurrency, 1, 256);
    k.at_least_one("decode.read_chunk_mib", d.read_chunk_mib);
    k.range(
        "decode.first_audio_timeout_s",
        d.first_audio_timeout_s,
        1,
        600,
    );
    if d.min_rt_factor <= 0.0 || !d.min_rt_factor.is_finite() {
        k.fail(
            "decode.min_rt_factor",
            d.min_rt_factor,
            "must be a positive number",
        );
    }
    k.range("decode.address_space_mib", d.address_space_mib, 64, 1 << 20);
    k.range(
        "decode.input_spool_max_mib",
        d.input_spool_max_mib,
        1,
        1 << 30,
    );
}

/// Every directory the engine writes is outside `scratch.root`, which compose mounts read-only
/// into the engine: a write there fails with EROFS at the first job, not at start (the
/// Parakeet stage).
fn writable_outside_scratch_root(k: &mut Checker<'_>, c: &EngineConfig) {
    let root = std::path::Path::new(&c.scratch.root);
    let upload_dir = c.openai_upload_dir();
    for (key, dir) in [
        ("scratch.spool_dir", &c.scratch.spool_dir),
        ("openai.upload_dir", &upload_dir),
        ("playback.cache_dir", &c.playback.cache_dir),
        (
            "models.whisper-large-v3-turbo.native.tune_volume",
            &c.models.whisper_large_v3_turbo.native.tune_volume,
        ),
    ] {
        if std::path::Path::new(dir).starts_with(root) {
            k.fail(key, dir, "must be outside the read-only scratch.root");
        }
    }
}

/// The OpenAI-compatible upload limits.
fn openai(k: &mut Checker<'_>, c: &EngineConfig) {
    k.range(
        "openai.max_upload_bytes",
        c.openai.max_upload_bytes,
        1,
        1 << 36,
    );
    if let Some(dir) = c
        .openai
        .upload_dir
        .as_deref()
        .filter(|d| !d.starts_with('/'))
    {
        k.fail("openai.upload_dir", dir, "must be an absolute path");
    }
}

/// `lid.min_confidence` is a probability and the probe count is small.
fn lid(k: &mut Checker<'_>, l: &LidConfig) {
    if !(l.min_confidence > 0.0 && l.min_confidence <= 1.0) {
        k.fail(
            "lid.min_confidence",
            l.min_confidence,
            "must be a probability above 0 and at most 1",
        );
    }
    k.range("lid.verify_probes", l.verify_probes.into(), 0, 8);
}

/// Each model names a runtime of its family, and the native lane is a shape the device search
/// supports (beams up to 8, `ot_whisper::search::MAX_BEAM_SIZE`).
fn runtimes(k: &mut Checker<'_>, c: &EngineConfig) {
    let w = &c.models.whisper_large_v3_turbo;
    let p = "models.whisper-large-v3-turbo";
    if w.backend == AsrRuntime::Scriptrs {
        k.fail(
            &format!("{p}.backend"),
            "scriptrs",
            "a Whisper model runs on \"native\"",
        );
    }
    let n = &w.native;
    k.range(
        &format!("{p}.native.steps_per_check"),
        n.steps_per_check.into(),
        1,
        64,
    );
    k.range(
        &format!("{p}.native.lane.groups"),
        n.lane.groups.into(),
        1,
        64,
    );
    k.range(&format!("{p}.native.lane.width"), n.lane.width.into(), 1, 8);
    if n.weights == NativeWeights::I8 && n.device != NativeDevice::Cuda {
        k.fail(
            &format!("{p}.native.weights"),
            "i8",
            "INT8 weights run on the CUDA lane only (device = \"cuda\")",
        );
    }
    if !n.model.starts_with("whisper-") {
        k.fail(
            &format!("{p}.native.model"),
            &n.model,
            "must be the engine id of a Whisper model (whisper-large-v3-turbo, whisper-tiny, ...)",
        );
    }
    if n.dir.trim().is_empty() {
        k.fail(
            &format!("{p}.native.dir"),
            "",
            "must name the exported model directory",
        );
    }
    let mut parakeets = vec![
        ("parakeet-tdt-0_6b-v3", &c.models.parakeet_tdt_0_6b_v3),
        ("parakeet-tdt-0_6b-v2", &c.models.parakeet_tdt_0_6b_v2),
    ];
    parakeets.extend(
        c.models
            .parakeet_tdt_ctc_110m
            .as_ref()
            .map(|m| ("parakeet-tdt-ctc-110m", m)),
    );
    for (id, m) in parakeets {
        if m.backend != AsrRuntime::Scriptrs {
            k.fail(
                &format!("models.{id}.backend"),
                format!("{:?}", m.backend).to_lowercase(),
                "Parakeet runs on \"scriptrs\"",
            );
        }
    }
}

/// scriptrs refuses `decoder_rows < max_batch` and `min_batch > max_batch` at its first request;
/// here they fail at load. The slice bounds keep a slice's host `f32` and the cut window sane.
fn parakeet(k: &mut Checker<'_>, id: &str, m: &ParakeetModelConfig) {
    let p = &format!("models.{id}");
    let s = &m.scriptrs;
    for (key, v) in [
        ("decoder_rows", s.decoder_rows),
        ("frames_per_batch", s.frames_per_batch),
        ("min_batch", s.min_batch),
        ("feature_workers", s.feature_workers),
        ("max_requests", s.max_requests),
        ("cache_budget_mb", s.cache_budget_mb),
        ("live_open_launch_windows", s.live_open_launch_windows),
    ] {
        k.at_least_one(&format!("{p}.scriptrs.{key}"), v.into());
    }
    if s.dir.trim().is_empty() {
        k.fail(
            &format!("{p}.scriptrs.dir"),
            "",
            "must name the pinned model directory",
        );
    }
    if let Some(&max) = m.batching.max_batch.value() {
        if s.decoder_rows < max {
            k.fail(
                &format!("{p}.scriptrs.decoder_rows"),
                s.decoder_rows,
                format!("must be at least batching.max_batch ({max}): scriptrs refuses fewer rows"),
            );
        }
        if s.min_batch > max {
            k.fail(
                &format!("{p}.scriptrs.min_batch"),
                s.min_batch,
                format!("must not exceed batching.max_batch ({max})"),
            );
        }
    }
    let l = &m.slices;
    if !(0 < l.min_s && l.min_s <= l.target_s && l.target_s <= l.max_s && l.max_s <= 1_800) {
        k.fail(
            &format!("{p}.slices"),
            format!(
                "min_s {} target_s {} max_s {}",
                l.min_s, l.target_s, l.max_s
            ),
            "needs 0 < min_s <= target_s <= max_s <= 1800",
        );
    }
    k.at_least_one(
        &format!("{p}.slices.min_cut_silence_ms"),
        l.min_cut_silence_ms.into(),
    );
    k.at_least_one(
        &format!("{p}.slices.in_flight_per_job"),
        l.in_flight_per_job.into(),
    );
    k.at_least_one(&format!("{p}.slices.max_in_flight"), l.max_in_flight.into());
    if l.max_in_flight.saturating_mul(2) > s.max_requests {
        k.fail(
            &format!("{p}.slices.max_in_flight"),
            l.max_in_flight,
            format!(
                "twice it (batch slices and live windows) must not exceed scriptrs.max_requests \
                 ({}): a slice would wait on a full scheduler",
                s.max_requests
            ),
        );
    }
}

/// Triton's limits on a dynamic batcher: preferred sizes ascending and within `max_batch`.
fn batching(k: &mut Checker<'_>, p: &str, b: &BatchingConfig) {
    k.resolved_range(&format!("{p}.max_batch"), &b.max_batch, 1, 512);
    k.resolved_range(
        &format!("{p}.max_queue_delay_us"),
        &b.max_queue_delay_us,
        0,
        1_000_000,
    );
    k.at_least_one(&format!("{p}.max_queue_size"), b.max_queue_size.into());
    let max = b.max_batch.value().copied().unwrap_or(512);
    k.range(
        &format!("{p}.live_open_max_batch"),
        b.live_open_max_batch.into(),
        1,
        max.into(),
    );
    if let Some(sizes) = b.preferred_batch_sizes.value() {
        let key = format!("{p}.preferred_batch_sizes");
        if sizes.windows(2).any(|w| w[0] >= w[1]) {
            k.fail(&key, format!("{sizes:?}"), "must be strictly ascending");
        }
        if sizes.iter().any(|&s| s == 0 || s > max) {
            k.fail(
                &key,
                format!("{sizes:?}"),
                format!("each must be between 1 and max_batch ({max})"),
            );
        }
    }
}

/// Both CPU budgets are in range, whichever one `cpu.profile` picks.
fn cpu(k: &mut Checker<'_>, c: &EngineConfig) {
    let budgets: [(&str, &CpuBudgetConfig); 2] = [
        ("cpu.server", &c.cpu.server),
        ("cpu.desktop", &c.cpu.desktop),
    ];
    for (table, b) in budgets {
        if !(b.cores_share > 0.0 && b.cores_share <= 1.0) {
            k.fail(
                &format!("{table}.cores_share"),
                b.cores_share,
                "must be above 0 and at most 1",
            );
        }
        k.range(&format!("{table}.nice"), b.nice.into(), 0, 19);
        k.range(
            &format!("{table}.backfill_max_running"),
            b.backfill_max_running.into(),
            0,
            256,
        );
    }
}

/// `server.roles` names each part once, `all` alone, and at least one.
fn roles(k: &mut Checker<'_>, c: &EngineConfig) {
    let r = &c.server.roles;
    if r.is_empty() {
        k.fail(
            "server.roles",
            "[]",
            "must name at least one role, or \"all\"",
        );
    }
    for (i, role) in r.iter().enumerate() {
        if r[..i].contains(role) {
            k.fail("server.roles", format!("{role:?}"), "is listed twice");
        }
    }
    if r.len() > 1 && r.contains(&EngineRole::All) {
        k.fail(
            "server.roles",
            format!("{r:?}"),
            "\"all\" must be listed alone",
        );
    }
}

/// `[playback]` bounds: every count at least one, waits under hls.js's 10 s time to first byte,
/// a session's idle time within its TTL, and a segment cap above one segment of 1080p video.
fn playback(k: &mut Checker<'_>, c: &EngineConfig) {
    let p = &c.playback;
    if p.cache_dir.trim().is_empty() {
        k.fail("playback.cache_dir", &p.cache_dir, "must name a directory");
    }
    k.range("playback.cache_max_gib", p.cache_max_gib, 1, 1 << 20);
    k.at_least_one("playback.cache_idle_ttl_s", p.cache_idle_ttl_s);
    k.range(
        "playback.source_max_mib",
        p.source_max_mib,
        1,
        p.cache_max_gib.saturating_mul(1024).max(1),
    );
    k.range("playback.segment_s", p.segment_s.into(), 1, 30);
    k.range("playback.max_sessions", p.max_sessions.into(), 1, 64);
    k.at_least_one(
        "playback.restart_gap_segments",
        p.restart_gap_segments.into(),
    );
    k.at_least_one("playback.ahead_segments", p.ahead_segments.into());
    k.at_least_one("playback.session_idle_s", p.session_idle_s);
    k.range(
        "playback.session_ttl_s",
        p.session_ttl_s,
        p.session_idle_s.max(1),
        1 << 32,
    );
    k.range(
        "playback.cache_min_free_gib",
        p.cache_min_free_gib,
        0,
        1 << 20,
    );
    k.range("playback.manifest_wait_s", p.manifest_wait_s, 1, 9);
    k.range("playback.segment_wait_s", p.segment_wait_s, 1, 9);
    k.range("playback.max_box_mib", p.max_box_mib, 1, 1024);
    k.range("playback.max_segment_mib", p.max_segment_mib, 8, 1024);
    k.range(
        "playback.nvenc_max_sessions",
        p.nvenc_max_sessions.into(),
        0,
        16,
    );
    k.range("playback.nvenc_session_mib", p.nvenc_session_mib, 1, 4096);
    k.range("playback.nvdec_session_mib", p.nvdec_session_mib, 1, 4096);
    k.range(
        "playback.copy_max_segment_s",
        p.copy_max_segment_s.into(),
        p.segment_s.into(),
        300,
    );
    k.range(
        "playback.threads_per_session",
        p.threads_per_session.into(),
        1,
        64,
    );
    if !(p.cpu_rt_factor.is_finite() && (0.5..=100.0).contains(&p.cpu_rt_factor)) {
        k.fail(
            "playback.cpu_rt_factor",
            p.cpu_rt_factor,
            "must be between 0.5 and 100",
        );
    }
    k.range(
        "playback.address_space_mib",
        p.address_space_mib,
        256,
        1 << 20,
    );
    k.range(
        "playback.gpu_address_space_mib",
        p.gpu_address_space_mib,
        p.address_space_mib,
        1 << 20,
    );
    k.range("playback.nice", p.nice.into(), 0, 19);
}

/// `text.roles` names each role once and `all` alone; the lane sizes are bounded.
fn text(k: &mut Checker<'_>, c: &EngineConfig) {
    let t = &c.text;
    for (i, role) in t.roles.iter().enumerate() {
        if t.roles[..i].contains(role) {
            k.fail("text.roles", format!("{role:?}"), "is listed twice");
        }
    }
    if t.roles.len() > 1 && t.roles.contains(&TextRole::All) {
        k.fail(
            "text.roles",
            format!("{:?}", t.roles),
            "\"all\" must be listed alone",
        );
    }
    k.range("text.queue_size", t.queue_size.into(), 1, 65_536);
    k.range("text.workers", t.workers.into(), 1, 256);
    k.range("text.max_batch", t.max_batch.into(), 1, 64);
    k.range(
        "text.max_queue_delay_us",
        t.max_queue_delay_us.into(),
        0,
        1_000_000,
    );
    k.range("text.idle_evict_s", t.idle_evict_s, 0, 86_400);
    k.range("text.cpu_threads", t.cpu_threads.into(), 1, 256);
    let sets = [
        ("text.classify", &t.classify),
        ("text.rerank", &t.rerank),
        ("text.embed", &t.embed),
        ("text.ner", &t.ner),
    ];
    for (i, (key, list)) in sets.iter().enumerate() {
        for (j, set) in list.iter().enumerate() {
            let earlier =
                list[..j].contains(set) || sets[..i].iter().any(|(_, other)| other.contains(set));
            if earlier {
                k.fail(key, set, "is listed twice; a model set serves one role");
            }
        }
    }
}

/// `registry.min_residency_s` is bounded; `registry.load_order` names each model once, and only
/// models the config has.
fn registry(k: &mut Checker<'_>, c: &EngineConfig) {
    let r = &c.registry;
    k.range("registry.min_residency_s", r.min_residency_s, 0, 86_400);
    let known: Vec<&str> = c
        .models
        .placements()
        .into_iter()
        .map(|(id, _, _)| id)
        .collect();
    for (i, id) in r.load_order.iter().enumerate() {
        if !known.contains(&id.as_str()) {
            k.fail(
                "registry.load_order",
                id,
                format!("is not a model id; known: {}", known.join(", ")),
            );
        } else if r.load_order[..i].contains(id) {
            k.fail("registry.load_order", id, "is listed twice");
        }
    }
}

/// `gpu.class_sources` names keys the configuration has, so a misspelt key cannot hide a value that
/// is still provisional.
fn class_sources(k: &mut Checker<'_>, c: &EngineConfig) {
    let Ok(root) = toml::Value::try_from(c) else {
        return;
    };
    for key in c.gpu.class_sources.keys() {
        // A value, or one an upper layer set back to `{ pending = "<row>" }` (then reported as
        // pending, not as a misspelt key).
        let found = key
            .split('.')
            .try_fold(&root, |node, part| node.as_table()?.get(part))
            .is_some_and(|v| {
                v.as_table()
                    .is_none_or(|t| t.len() == 1 && t.contains_key("pending"))
            });
        if !found {
            k.fail(
                "gpu.class_sources",
                key,
                "is not a key of the configuration with a value",
            );
        }
    }
}

fn model_ranges(k: &mut Checker<'_>, c: &EngineConfig) {
    let a = c.models.align.max_chunk_seconds;
    if !(1.0..=20.0).contains(&a) {
        k.fail(
            "models.align.max_chunk_seconds",
            a,
            "must be between 1 and 20 (the alignment model's clip limit)",
        );
    }
    let g = c.models.gender.max_clip_seconds;
    if !(2.0..=20.0).contains(&g) {
        k.fail(
            "models.gender.max_clip_seconds",
            g,
            "must be between 2 (the Python setting's floor) and 20 (the model's limit)",
        );
    }
    let m = &c.models.speakrs_community1;
    let p = "models.speakrs-community1";
    k.resolved_range(
        &format!("{p}.diar.max_files_per_unit"),
        &m.diar.max_files_per_unit,
        1,
        64,
    );
    k.resolved_range(
        &format!("{p}.diar.max_queue_delay_us"),
        &m.diar.max_queue_delay_us,
        0,
        100_000,
    );
    k.at_least_one(&format!("{p}.diar.queue_size"), m.diar.queue_size.into());
    let e = &m.embed;
    k.at_least_one(
        &format!("{p}.embed.max_windows_per_request"),
        e.max_windows_per_request.into(),
    );
    k.resolved_range(
        &format!("{p}.embed.max_windows_per_unit"),
        &e.max_windows_per_unit,
        1,
        4096,
    );
    if let Some(unit) = e.max_windows_per_unit.value()
        && *unit > e.max_windows_per_request
    {
        k.fail(
            &format!("{p}.embed.max_windows_per_unit"),
            unit,
            format!(
                "must not exceed max_windows_per_request ({})",
                e.max_windows_per_request
            ),
        );
    }
    k.resolved_range(
        &format!("{p}.embed.max_queue_delay_us"),
        &e.max_queue_delay_us,
        0,
        100_000,
    );
    k.at_least_one(&format!("{p}.embed.queue_size"), e.queue_size.into());
}

/// Sum every term; a pending term leaves the sum unknown instead of guessing it.
fn budget(
    k: &mut Checker<'_>,
    c: &EngineConfig,
    gpu: Option<&GpuFacts>,
    smallest_whisper_mb: Option<u64>,
) -> BudgetSummary {
    let g = &c.gpu;
    let budget_mb = g.vram_budget_mb.value().copied();
    if let (Some(budget), Some(card)) = (budget_mb, gpu)
        && budget > card.total_mb
    {
        k.fail(
            "gpu.vram_budget_mb",
            budget,
            format!(
                "exceeds the card's total memory ({} MB on {})",
                card.total_mb, card.name
            ),
        );
    }
    // A part the process does not serve loads no model (`server.roles`), so its lease is not
    // committed: a 4 GB card serves recognition without holding speakrs's lease.
    let diarization = EngineRole::Diarization.served_by(&c.server.roles);
    let pinned = c
        .models
        .placements()
        .into_iter()
        .filter(|(id, residency, _)| {
            *residency == Residency::Pinned
                && (diarization || !matches!(*id, "speakrs-community1" | "gender"))
        })
        .flat_map(|(_, _, vram)| {
            [
                vram.weights_mb.value().copied(),
                vram.workspace_mb.value().copied(),
            ]
        });
    let terms = [
        g.headroom_mb.value().copied(),
        g.reserved_external_mb.value().copied(),
        Some(g.pcm_arena_mb),
        live_diar_copy(c, diarization),
        Some(c.live.reserve_mb()),
        Some(pinned_streaming_mb(c)),
    ];
    let committed_mb = terms.into_iter().chain(pinned).sum::<Option<u64>>();
    if let (Some(budget), Some(committed)) = (budget_mb, committed_mb)
        && committed > budget
    {
        k.fail(
            "gpu.vram_budget_mb",
            budget,
            format!(
                "over budget: pinned weights + workspaces ({} MB) + pcm_arena_mb ({}) + headroom_mb ({}) \
                 + reserved_external_mb ({}) + the live reserve ({}) = {committed} MB",
                committed - g.pcm_arena_mb - g.headroom_mb.value().copied().unwrap_or(0)
                    - g.reserved_external_mb.value().copied().unwrap_or(0)
                    - c.live.reserve_mb(),
                g.pcm_arena_mb,
                g.headroom_mb.value().copied().unwrap_or(0),
                g.reserved_external_mb.value().copied().unwrap_or(0),
                c.live.reserve_mb(),
            ),
        );
    }
    let lazy_asr_mb = lazy_asr(k, c, (budget_mb, committed_mb), smallest_whisper_mb);
    BudgetSummary {
        budget_mb,
        committed_mb,
        lazy_asr_mb,
    }
}

/// The streaming model's weights lease, MiB, when it is pinned and has slots: loaded at start, so
/// committed like any pinned lease. Lazy, or with no slot, it commits nothing.
fn pinned_streaming_mb(c: &EngineConfig) -> u64 {
    let s = &c.live.streaming;
    if s.residency == Residency::Pinned && c.live.max_streams > 0 {
        s.weights_mb
    } else {
        0
    }
}

/// The lease of the live diarizer's own copy of the speakrs models, pinned at start: their weights
/// plus `live.diar.workspace_mb`. Nothing is loaded (`Some(0)`) when the copy is off, speakrs runs
/// on the CPU, or this process does not serve diarization.
fn live_diar_copy(c: &EngineConfig, diarization: bool) -> Option<u64> {
    let m = &c.models.speakrs_community1;
    let workspace = u64::from(c.live.diar.workspace_mb);
    if !diarization || workspace == 0 || m.mode == SpeakrsMode::Cpu {
        return Some(0);
    }
    m.vram.weights_mb.value().map(|w| w + workspace)
}

/// The turbo slot's decode lane at its default 8 groups leases `workspace_mb`; a lane of two groups
/// leases 559 MiB of workspace, and fewer groups never lease more (`ot_whisper::residency::
/// resident_bytes` of the lane with its decode-capture rows: 2104 MiB in all at 2 groups, 2852 at
/// 8, less the 1545 MiB weights row; row comments in `rtx3080ti-12g.toml`). This crate cannot
/// compute `ot_whisper::residency::resident_bytes` (it depends on no engine crate); the caller of
/// `load_with` does, through a `WhisperSizer`, and then the smallest lane is exact. Without a
/// sizer (a build without the native Whisper, or no export on the host) the smallest lane, which
/// `ot_whisper::residency::fit_lane` falls back to, is bounded by that two-group figure.
const TURBO_SMALL_LANE_WORKSPACE_MB: u64 = 559;
/// The workspace row the two-group lease scales against: the default 8 groups.
const TURBO_DEFAULT_LANE_WORKSPACE_MB: u64 = 1307;
const TURBO_DEFAULT_GROUPS: u32 = 8;

/// The least the lazy Whisper can lease and still load: the registry leases the largest lane that
/// fits, down to one group. Only the turbo slot at its default lane has a documented bound; any
/// other slot or lane shape is taken at its full rows, which is never an under-estimate.
pub(crate) fn smallest_lane_workspace_mb(workspace_mb: u64, model: &str, groups: u32) -> u64 {
    if model == "whisper-large-v3-turbo" && groups == TURBO_DEFAULT_GROUPS {
        (workspace_mb * TURBO_SMALL_LANE_WORKSPACE_MB)
            .div_ceil(TURBO_DEFAULT_LANE_WORKSPACE_MB)
            .min(workspace_mb)
    } else {
        workspace_mb
    }
}

/// The lazy native Whisper's lease on the card: it is not in the sum of what starts pinned, but
/// the first recognition job loads it, and a budget that cannot hold it beside the pinned models
/// refuses every such job (GPUM, 2026-12-06). The rows are the profile's, measured at the default
/// lane shape (`models.whisper-large-v3-turbo.native.lane`); the registry loads a smaller lane
/// when that one does not fit, so the budget is refused only when the smallest lane's lease does
/// not fit ([`smallest_lane_workspace_mb`]). The summary reports the full lane's lease.
fn lazy_asr(
    k: &mut Checker<'_>,
    c: &EngineConfig,
    (budget_mb, committed_mb): (Option<u64>, Option<u64>),
    smallest_whisper_mb: Option<u64>,
) -> Option<u64> {
    let m = &c.models.whisper_large_v3_turbo;
    let on_the_card = m.backend == AsrRuntime::Native
        && m.native.device == NativeDevice::Cuda
        && m.residency == Residency::Lazy
        && EngineRole::Asr.served_by(&c.server.roles);
    if !on_the_card {
        return None;
    }
    let lease = m
        .vram
        .weights_mb
        .value()
        .zip(m.vram.workspace_mb.value())
        .map(|(w, ws)| w + ws)?;
    let smallest = smallest_whisper_mb.unwrap_or_else(|| {
        m.vram.weights_mb.value().copied().unwrap_or(0)
            + smallest_lane_workspace_mb(
                m.vram.workspace_mb.value().copied().unwrap_or(0),
                &m.native.model,
                m.native.lane.groups,
            )
    });
    if let (Some(budget), Some(committed)) = (budget_mb, committed_mb)
        && committed + smallest > budget
    {
        k.fail(
            "models.whisper-large-v3-turbo.vram",
            lease,
            format!(
                "speech recognition could never load: the lazy Whisper needs at least {smallest} \
                 MB ({lease} MB at its full lane) beside the {committed} MB committed, {} MB, \
                 and gpu.vram_budget_mb is {budget}; raise the budget, shrink \
                 models.whisper-large-v3-turbo.native.lane, or serve only the diarization role",
                committed + smallest,
            ),
        );
    }
    Some(lease)
}
