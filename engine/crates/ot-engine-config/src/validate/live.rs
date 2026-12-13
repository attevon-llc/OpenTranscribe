//! The checks of `[live]` and its sections (archive, re-decode, endpointing, voiceprints,
//! diarization), split from the rest of the range checks.

use super::Checker;
use crate::schema::{
    LiveArchiveConfig, LiveConfig, LiveDiarConfig, LiveEndpointConfig, LiveRedecodeConfig,
    LiveRetryConfig, LiveStreamingConfig, LiveVoiceprintConfig,
};

fn live_archive(k: &mut Checker<'_>, a: &LiveArchiveConfig) {
    if !a.enabled() {
        return;
    }
    for (key, value) in [
        ("live.archive.bucket", &a.bucket),
        ("live.archive.access_key_file", &a.access_key_file),
        ("live.archive.secret_key_file", &a.secret_key_file),
    ] {
        if value.is_empty() {
            k.fail(key, value, "must be set when live.archive.endpoint is");
        }
    }
    k.range(
        "live.archive.request_timeout_s",
        a.request_timeout_s,
        1,
        600,
    );
    k.range("live.archive.max_retries", a.max_retries.into(), 0, 10);
    k.range("live.archive.segment_s", a.segment_s.into(), 2, 60);
    // The segment being written plus one queued: the queue never has to drop the newest.
    k.range(
        "live.archive.max_pending_s",
        a.max_pending_s.into(),
        2 * u64::from(a.segment_s),
        3600,
    );
    k.range(
        "live.archive.delayed_after_s",
        a.delayed_after_s.into(),
        1,
        a.max_pending_s.into(),
    );
    k.range(
        "live.archive.segment_retries",
        a.segment_retries.into(),
        0,
        20,
    );
}

fn live_retry(k: &mut Checker<'_>, prefix: &str, r: &LiveRetryConfig) {
    k.range(&format!("{prefix}.timeout_ms"), r.timeout_ms, 100, 600_000);
    k.range(&format!("{prefix}.attempts"), r.attempts.into(), 1, 10);
    k.range(&format!("{prefix}.backoff_ms"), r.backoff_ms, 0, 60_000);
}

fn live_voiceprint(k: &mut Checker<'_>, v: &LiveVoiceprintConfig) {
    k.range(
        "live.voiceprint.index_memory_mb",
        v.index_memory_mb,
        1,
        1 << 20,
    );
    k.range(
        "live.voiceprint.max_indexes",
        v.max_indexes.into(),
        1,
        65_536,
    );
    k.range(
        "live.voiceprint.delete_log",
        v.delete_log.into(),
        1,
        1 << 20,
    );
    k.range(
        "live.voiceprint.max_profiles_per_index",
        v.max_profiles_per_index.into(),
        1,
        10_000_000,
    );
    k.range("live.voiceprint.revalidate_s", v.revalidate_s, 5, 3_600);
    k.range(
        "live.voiceprint.chunk_timeout_ms",
        v.chunk_timeout_ms,
        100,
        600_000,
    );
    live_retry(k, "live.voiceprint.call", &v.call);
    live_retry(k, "live.voiceprint.load", &v.load);
}

fn live_diar(k: &mut Checker<'_>, d: &LiveDiarConfig) {
    k.range("live.diar.tick_ms", d.tick_ms.into(), 20, 5_000);
    k.range("live.diar.workspace_mb", d.workspace_mb.into(), 0, 16_384);
    k.range("live.diar.step_ms", d.step_ms.into(), 100, 5_000);
    // The latency is a whole number of steps inside the 10 s window (diart rounds it to one).
    k.range(
        "live.diar.latency_ms",
        d.latency_ms.into(),
        d.step_ms.into(),
        10_000,
    );
    if d.step_ms > 0 && !d.latency_ms.is_multiple_of(d.step_ms) {
        k.fail(
            "live.diar.latency_ms",
            d.latency_ms,
            "must be a whole number of live.diar.step_ms",
        );
    }
    positive(k, "live.diar.tau_active", d.tau_active, 1.0);
    positive(k, "live.diar.rho_update", d.rho_update, 1.0);
    positive(k, "live.diar.delta_new", d.delta_new, 2.0);
    k.range("live.diar.max_speakers", d.max_speakers.into(), 0, 10_000);
    k.range(
        "live.diar.max_windows_per_tick",
        d.max_windows_per_tick.into(),
        1,
        64,
    );
    k.range(
        "live.diar.call_deadline_ms",
        d.call_deadline_ms.into(),
        100,
        60_000,
    );
    k.range(
        "live.diar.consolidation_every_ms",
        d.consolidation_every_ms.into(),
        5_000,
        3_600_000,
    );
    // The span bounds what a pass holds and clusters: one interval at least, one hour at most.
    k.range(
        "live.diar.consolidation_span_ms",
        d.consolidation_span_ms.into(),
        d.consolidation_every_ms.into(),
        3_600_000,
    );
    positive(
        k,
        "live.diar.consolidation_min_cosine",
        d.consolidation_min_cosine,
        1.0,
    );
    if !(d.relabel_margin.is_finite() && (0.0..=1.0).contains(&d.relabel_margin)) {
        k.fail(
            "live.diar.relabel_margin",
            d.relabel_margin,
            "must be between 0 and 1",
        );
    }
}

/// A finite number in `(0, hi]`.
fn positive(k: &mut Checker<'_>, key: &str, value: f64, hi: f64) {
    if !(value.is_finite() && value > 0.0 && value <= hi) {
        k.fail(key, value, format!("must be above 0 and at most {hi}"));
    }
}

fn live_redecode(k: &mut Checker<'_>, r: &LiveRedecodeConfig) {
    k.range("live.redecode.hop_ms", r.hop_ms.into(), 100, 10_000);
    k.range(
        "live.redecode.prompt_chars",
        r.prompt_chars.into(),
        0,
        1_000,
    );
    k.range(
        "live.redecode.window_deadline_ms",
        r.window_deadline_ms,
        1_000,
        60_000,
    );
    k.range(
        "live.redecode.partial_lag_slack_ms",
        r.partial_lag_slack_ms.into(),
        0,
        10_000,
    );
    positive(k, "live.redecode.preroll_s", r.preroll_s, 5.0);
    positive(k, "live.redecode.trim_buffer_s", r.trim_buffer_s, 30.0);
    positive(
        k,
        "live.redecode.language_lock_voiced_s",
        r.language_lock_voiced_s,
        30.0,
    );
    // An encoder frame is 20 ms; 1500 frames are the whole 30 s window.
    k.range(
        "live.redecode.whisper.frame_threshold",
        r.whisper.frame_threshold.into(),
        1,
        1_500,
    );
}

fn live_endpoint(k: &mut Checker<'_>, e: &LiveEndpointConfig) {
    positive(k, "live.endpoint.threshold", e.threshold, 1.0);
    positive(k, "live.endpoint.neg_threshold", e.neg_threshold, 1.0);
    if e.neg_threshold > e.threshold {
        k.fail(
            "live.endpoint.neg_threshold",
            e.neg_threshold,
            "must not exceed live.endpoint.threshold",
        );
    }
    k.range(
        "live.endpoint.speech_pad_ms",
        e.speech_pad_ms.into(),
        0,
        5_000,
    );
    positive(k, "live.endpoint.rule1_silence_s", e.rule1_silence_s, 60.0);
    positive(
        k,
        "live.endpoint.rule3_max_utterance_s",
        e.rule3_max_utterance_s,
        300.0,
    );
    positive(k, "live.endpoint.preroll_s", e.preroll_s, 30.0);
    let r = &e.redecode;
    k.range(
        "live.endpoint.redecode.min_silence_ms",
        r.min_silence_ms.into(),
        0,
        10_000,
    );
    positive(
        k,
        "live.endpoint.redecode.rule2_silence_s",
        r.rule2_silence_s,
        60.0,
    );
}

pub(super) fn live(k: &mut Checker<'_>, l: &LiveConfig) {
    k.range("live.max_streams", l.max_streams.into(), 0, 1024);
    k.range("live.stream_vram_mb", l.stream_vram_mb, 1, 1024);
    if let Some(reserved) = l.reserved_streams {
        k.range(
            "live.reserved_streams",
            reserved.into(),
            0,
            l.total_slots().into(),
        );
    }
    k.range("live.yield_wait_ms", l.yield_wait_ms, 0, 30_000);
    live_streaming(k, &l.streaming, l.max_streams > 0);
    let r = &l.max_redecode_sessions;
    k.range(
        "live.max_redecode_sessions.parakeet",
        r.parakeet.into(),
        0,
        1024,
    );
    k.range(
        "live.max_redecode_sessions.whisper",
        r.whisper.into(),
        0,
        1024,
    );
    if !l.enabled() {
        return;
    }
    k.range(
        "live.max_session_idle_ms",
        l.max_session_idle_ms,
        1_000,
        600_000,
    );
    k.range("live.ring_s", l.ring_s.into(), 5, 120);
    for (key, value) in [
        ("live.engine_name", &l.engine_name),
        ("live.keys_dir", &l.keys_dir),
        ("live.control_url", &l.control_url),
        ("live.redis_url", &l.redis_url),
    ] {
        if value.is_empty() {
            k.fail(key, value, "must be set while live slots are configured");
        }
    }
    live_archive(k, &l.archive);
    live_redecode(k, &l.redecode);
    live_endpoint(k, &l.endpoint);
    live_voiceprint(k, &l.voiceprint);
    live_diar(k, &l.diar);
    for (key, value, message) in l.control_problems() {
        k.fail(&key, value, message);
    }
    let routable = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-';
    if !l.engine_name.chars().all(routable) {
        k.fail(
            "live.engine_name",
            &l.engine_name,
            "only a-z, 0-9 and - (the proxy path)",
        );
    }
}

fn live_streaming(k: &mut Checker<'_>, s: &LiveStreamingConfig, serving: bool) {
    let trained = s.set.lookaheads();
    if !trained.contains(&s.lookahead) {
        k.fail(
            "live.streaming.lookahead",
            s.lookahead,
            format!("must be one {} was trained with: {trained:?}", s.set.name()),
        );
    }
    k.range("live.streaming.max_batch", s.max_batch.into(), 1, 1024);
    k.range("live.streaming.weights_mb", s.weights_mb, 1, 65_536);
    // The engine cuts a window to the chunk length of its lookahead (80 to 1120 ms).
    k.range(
        "live.streaming.batch_window_ms",
        s.batch_window_ms.into(),
        0,
        500,
    );
    k.range(
        "live.streaming.tick_deadline_ms",
        s.tick_deadline_ms.into(),
        100,
        60_000,
    );
    if serving && s.dir.is_empty() {
        k.fail(
            "live.streaming.dir",
            &s.dir,
            "must be set while live.max_streams gives streaming slots",
        );
    }
}
