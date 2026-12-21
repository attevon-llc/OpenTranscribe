//! The live ASR engines of this process: each loaded recogniser that has live slots
//! configured becomes a [`RedecodeEngine`] over the family's decoder, on the backend batch
//! transcription already loaded, so live and batch share one model copy.
//!
//! Every window of a session is a job of class `Live`, admitted like any other job (it is
//! charged its audio seconds, and refused while the engine drains) and given a deadline: a
//! window that has not been answered by then is failed, never waited for. A session's speech
//! start and end come from the shared endpointer over a Silero model leased from the recogniser's
//! VAD pool.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::{AsrBackend, Family, LanguageIdentifier};
use ot_engine_config::{EngineConfig, LiveCommitPolicy, LiveCompare, LiveConfig};
use ot_engine_core::metrics::{EngineLabels, EngineMetrics, LiveEngine};
use ot_engine_core::{Admission, AudioSeconds, Class, FairnessKey, JobCtx, JobId, JobSpec};
use ot_engine_live::asr::agreement::{AgreementConfig, Compare};
use ot_engine_live::asr::alignatt::AlignAttConfig;
use ot_engine_live::asr::backend_windows::JobSource;
use ot_engine_live::asr::decoder::FamilyDecoder;
use ot_engine_live::asr::parakeet::ParakeetDecoder;
use ot_engine_live::asr::redecode::{RedecodeEngine, SpeechFactory, WindowTimesObserver};
use ot_engine_live::asr::speech::EndpointSpeech;
use ot_engine_live::asr::streaming::TickObserver;
use ot_engine_live::asr::whisper::{LanguageLock, WhisperDecoder, WhisperPick};
use ot_engine_live::asr::window::{Policy, RedecodeConfig};
use ot_engine_live::asr::{LanguageCover, LiveAsr};
use ot_engine_live::error::LiveError;
use ot_engine_vad::endpoint::{EndpointConfig, VadIterParams};
use tokio_util::sync::CancellationToken;

use crate::asr::VadPool;

/// A loaded recogniser as live sessions use it.
#[derive(Clone)]
pub struct LiveAsrSource {
    /// The model's backend, the one batch jobs run on.
    pub backend: Arc<dyn AsrBackend>,
    /// The engine's language identification (Whisper's; a Parakeet decoder does not use it).
    pub identifier: Arc<dyn LanguageIdentifier>,
    /// The VAD models the sessions' endpointers lease.
    pub vad: Arc<VadPool>,
    /// For the Whisper source, the model a live Whisper session decodes and identifies on, asked
    /// when it opens for the model it names: the deployment's chosen offline model
    /// (`Recogniser::live_whisper`). `None`: `backend` and `identifier`.
    pub whisper: Option<WhisperPick>,
}

impl std::fmt::Debug for LiveAsrSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LiveAsrSource").finish_non_exhaustive()
    }
}

/// What building the engines reads from the rest of the server.
#[derive(Clone, Copy)]
pub(crate) struct LiveAsrDeps<'a> {
    /// Where every window's job is admitted.
    pub admission: &'a Admission,
    /// The recognisers that are loaded.
    pub sources: &'a [LiveAsrSource],
    /// Where the engines' latencies are recorded.
    pub metrics: &'a EngineMetrics,
    /// The card's model registry, when the process has a card: the streaming engine's model is
    /// one of its lazy models.
    #[cfg(feature = "parakeet")]
    pub registry: Option<&'a ot_engine_gpu::ModelRegistry>,
    /// The live control loop, when it runs: each engine it has a budget for records its
    /// latency into it.
    pub control: Option<&'a Arc<ot_engine_gpu::sched::Aimd>>,
}

impl std::fmt::Debug for LiveAsrDeps<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LiveAsrDeps")
            .field("sources", &self.sources.len())
            .finish_non_exhaustive()
    }
}

/// One engine per loaded family that has live slots, and the NVIDIA streaming engine when it has
/// slots and its set is provisioned ([`crate::live_stream`]); an engine that cannot start is left
/// out, with the reason in the log, and the others still serve.
pub(crate) fn engines(cfg: &EngineConfig, deps: LiveAsrDeps<'_>) -> Vec<Arc<dyn LiveAsr>> {
    let live = &cfg.live;
    let mut engines: Vec<Arc<dyn LiveAsr>> = Vec::new();
    for source in deps.sources {
        let family = source.backend.descriptor().family;
        let slots = match family {
            Family::Whisper => live.max_redecode_sessions.whisper,
            Family::Parakeet => live.max_redecode_sessions.parakeet,
        };
        if slots == 0 {
            continue;
        }
        match start(cfg, deps.admission, source, family) {
            Ok(engine) => {
                let engine = engine
                    .with_window_latency(window_latency(deps, family))
                    .with_window_times(window_times(deps.metrics, family));
                engines.push(Arc::new(engine));
            }
            Err(e) => tracing::error!(error = %e, ?family, "live ASR is off for this model"),
        }
    }
    if live.max_streams > 0 {
        match streaming(cfg, deps) {
            Ok(engine) => engines.push(engine),
            Err(e) => tracing::warn!(error = %e, "the NVIDIA streaming live engine is off"),
        }
    }
    engines
}

/// The NVIDIA streaming engine on the converted set. Each lookahead sessions run at is a model of
/// the card's registry, registered the first time a session asks for it (the default one at
/// start). Lazy (`live.streaming.residency`), it is held loaded while sessions use it and given
/// back by the card's idle reaper (`text.idle_evict_s`, the one idle limit of the card) or when
/// another model needs the room; pinned, the default lookahead's model loads at start and stays. Its endpointer leases the VAD
/// models of the first loaded recogniser.
#[cfg(feature = "parakeet")]
fn streaming(cfg: &EngineConfig, deps: LiveAsrDeps<'_>) -> Result<Arc<dyn LiveAsr>, String> {
    use ot_engine_gpu::LoadError;
    use ot_engine_live::asr::stream_trigger::TickTiming;
    use ot_engine_live::asr::streaming::{
        BackendFactory, Lookaheads, StreamingEngine, TickSettings,
    };

    use crate::live_stream::{self, ScriptrsStreaming};

    let source = deps
        .sources
        .first()
        .ok_or("no recogniser is loaded, so there is no voice activity model to end utterances")?;
    let registry = deps
        .registry
        .ok_or("the process has no card, so there is no registry to load the model through")?;
    let reaper = (cfg.text.idle_evict_s > 0)
        .then(|| registry.idle_reaper(Duration::from_secs(cfg.text.idle_evict_s)))
        .transpose()
        .map_err(|e| format!("the idle reaper cannot start: {e}"))?;
    let histogram = deps
        .metrics
        .live
        .chunk_latency_seconds
        .get_or_create(&EngineLabels {
            engine: LiveEngine::NvidiaStreaming,
        })
        .clone();
    let latency: TickObserver = crate::live_cap::observe_tick(
        move |d| histogram.observe(d.as_secs_f64()),
        deps.control
            .and_then(|a| a.recorder(LiveEngine::NvidiaStreaming.as_str())),
    );
    let ticks = TickSettings {
        timing: TickTiming {
            batch_window: Duration::from_millis(cfg.live.streaming.batch_window_ms.into()),
            deadline: Duration::from_millis(cfg.live.streaming.tick_deadline_ms.into()),
        },
        observe: Some(tick_times(deps.metrics, latency)),
    };
    let speech = speech_factory(&cfg.live, source);
    let (owned, registry) = (Arc::new(cfg.clone()), registry.clone());
    // The engine of one installed set; also how a set installed while the engine runs is served
    // (`live_stream::StreamingHook`, the installer's activation path).
    let build = move |set: ot_engine_config::LiveStreamingSet| -> Result<Arc<dyn LiveAsr>, String> {
        let settings = live_stream::served_all(&owned)?
            .into_iter()
            .find(|s| s.set == set)
            .ok_or_else(|| format!("the streaming set {} is not installed", set.name()))?;
        let lookaheads = Lookaheads {
            default: u32::try_from(settings.lookahead).unwrap_or(owned.live.streaming.lookahead),
            offered: settings.set.lookaheads().to_vec(),
            timing_offsets_ms: settings
                .set
                .lookaheads()
                .iter()
                .map(|&l| (l, settings.set.timing_offset_ms(l)))
                .collect(),
        };
        let languages = live_stream::languages(settings.set);
        let (registry, reaper) = (registry.clone(), reaper.clone());
        let make: BackendFactory<_> = Box::new(move |lookahead| {
            let at = settings.for_lookahead(usize::try_from(lookahead).unwrap_or(usize::MAX));
            let load = at.clone();
            live_stream::register(&registry, &at, reaper.clone(), move || {
                ScriptrsStreaming::load(&load).map_err(|e| LoadError::Failed(e.to_string()))
            })
            .map_err(LiveError::Failed)
        });
        let engine = StreamingEngine::start(
            make,
            lookaheads,
            languages,
            Arc::clone(&speech),
            ticks.clone(),
        )
        .map_err(|e| e.to_string())?;
        Ok(Arc::new(engine))
    };
    // Every installed set, the configured one (English by default) first: a session runs on the
    // first that serves its language. None installed yet still mounts the kind, with no room (no
    // slot offered) until the model library installs one; a set that does not start (a pinned
    // model that did not load) is left out and the others still serve.
    let sets = live_stream::served_all(cfg)
        .unwrap_or_default()
        .into_iter()
        .map(|s| s.set)
        .collect();
    Ok(Arc::new(live_stream::StreamingSets::start(
        sets,
        Box::new(build),
    )))
}

/// A build without scriptrs (the CPU image) has no streaming backend.
#[cfg(not(feature = "parakeet"))]
fn streaming(_cfg: &EngineConfig, _deps: LiveAsrDeps<'_>) -> Result<Arc<dyn LiveAsr>, String> {
    Err("this build has no streaming backend (feature `parakeet`)".to_owned())
}

fn start(
    cfg: &EngineConfig,
    admission: &Admission,
    source: &LiveAsrSource,
    family: Family,
) -> Result<RedecodeEngine, LiveError> {
    let live = &cfg.live;
    let jobs = job_source(
        admission,
        Duration::from_millis(live.redecode.window_deadline_ms),
    );
    let (decoder, cover): (Arc<dyn FamilyDecoder>, LanguageCover) = match family {
        Family::Parakeet => {
            // The table of the model this source serves (v3 by default, v2 when only it loaded).
            let model = &source.backend.descriptor().engine_id;
            let max = crate::parakeet::model_table(cfg, model)
                .map_err(LiveError::Failed)?
                .batching
                .live_open_max_batch;
            let d = ParakeetDecoder::new(Arc::clone(&source.backend), jobs, max as usize)?;
            let cover = d.languages();
            (Arc::new(d), cover)
        }
        Family::Whisper => {
            let max = cfg
                .models
                .whisper_large_v3_turbo
                .batching
                .live_open_max_batch;
            let lock = LanguageLock::after_voiced(live.redecode.language_lock_voiced_s);
            let pick = source.whisper.clone().unwrap_or_else(|| {
                let (backend, identifier) =
                    (Arc::clone(&source.backend), Arc::clone(&source.identifier));
                Arc::new(move |_| (Arc::clone(&backend), Arc::clone(&identifier)))
            });
            let d = WhisperDecoder::following(pick, jobs, max as usize, lock)?;
            (Arc::new(d), LanguageCover::every())
        }
    };
    RedecodeEngine::start(
        decoder,
        redecode_config(live, family),
        cover,
        speech_factory(live, source),
    )
}

/// A re-decode engine's window latency, from when the window was queued to its answer: into
/// `ot_engine_live_chunk_latency_seconds{engine}` and, when the live control loop has a budget
/// for the engine, into the loop, which then shrinks batch work while live windows wait.
fn window_latency(deps: LiveAsrDeps<'_>, family: Family) -> TickObserver {
    let engine = match family {
        Family::Parakeet => LiveEngine::Parakeet,
        Family::Whisper => LiveEngine::Whisper,
    };
    let histogram = deps
        .metrics
        .live
        .chunk_latency_seconds
        .get_or_create(&EngineLabels { engine })
        .clone();
    crate::live_cap::observe_tick(
        move |d| histogram.observe(d.as_secs_f64()),
        deps.control.and_then(|a| a.recorder(engine.as_str())),
    )
}

/// The streaming engine's tick observer: each phase into `ot_engine_live_tick_seconds`, the chunk
/// count into `ot_engine_live_tick_chunks`, and the `process` call into `latency` (the chunk
/// latency row and the live control loop).
#[cfg(any(feature = "parakeet", test))]
fn tick_times(
    metrics: &EngineMetrics,
    latency: TickObserver,
) -> ot_engine_live::asr::streaming::TickTimesObserver {
    use ot_engine_core::metrics::{TickLabels, TickPhase};
    let engine = LiveEngine::NvidiaStreaming;
    let live = &metrics.live;
    let [feed, process, answer] =
        [TickPhase::Feed, TickPhase::Process, TickPhase::Answer].map(|phase| {
            live.tick_seconds
                .get_or_create(&TickLabels { engine, phase })
                .clone()
        });
    let chunks = live
        .tick_chunks
        .get_or_create(&EngineLabels { engine })
        .clone();
    Arc::new(move |t| {
        latency(t.process);
        feed.observe(t.feed.as_secs_f64());
        process.observe(t.process.as_secs_f64());
        answer.observe(t.answer.as_secs_f64());
        chunks.observe(t.chunks as f64);
    })
}

/// A re-decode engine's window split: wait into `ot_engine_live_window_queue_seconds{engine}`,
/// decode into `ot_engine_live_window_compute_seconds{engine}`.
fn window_times(metrics: &EngineMetrics, family: Family) -> WindowTimesObserver {
    let engine = match family {
        Family::Parakeet => LiveEngine::Parakeet,
        Family::Whisper => LiveEngine::Whisper,
    };
    let labels = EngineLabels { engine };
    let queue = metrics
        .live
        .window_queue_seconds
        .get_or_create(&labels)
        .clone();
    let compute = metrics
        .live
        .window_compute_seconds
        .get_or_create(&labels)
        .clone();
    Arc::new(move |t| {
        queue.observe(t.queue.as_secs_f64());
        compute.observe(t.compute.as_secs_f64());
    })
}

/// The context of one window's job: class `Live`, admitted for `seconds` of audio, with the
/// deadline after which the backend is told to stop (the context's cancel token) and the decoder
/// stops waiting.
fn job_source(admission: &Admission, deadline: Duration) -> JobSource {
    let admission = admission.clone();
    Arc::new(move |seconds| {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::nil(),
            class: Class::Live,
            fairness: FairnessKey::default(),
            declared_duration: Some(AudioSeconds(seconds)),
            deadline,
            device_bytes: 0,
        };
        let permit = admission
            .try_admit(&spec)
            .map_err(|e| LiveError::Failed(e.to_string()))?;
        let (ctx, _progress) = JobCtx::new(
            &spec,
            &permit,
            CancellationToken::new(),
            tokio::time::Instant::now() + deadline,
        );
        Ok(ctx)
    })
}

/// The re-decode loop of `family`: Whisper commits by the policy `[live.redecode.whisper]` names,
/// Parakeet by LocalAgreement-2 (AlignAtt reads Whisper's cross-attention).
fn redecode_config(live: &LiveConfig, family: Family) -> RedecodeConfig {
    let r = &live.redecode;
    let policy = match (family, r.whisper.commit_policy) {
        (Family::Whisper, LiveCommitPolicy::AlignAtt) => Policy::AlignAtt(AlignAttConfig {
            frame_threshold: r.whisper.frame_threshold,
        }),
        _ => Policy::LocalAgreement,
    };
    RedecodeConfig {
        policy,
        hop_ms: r.hop_ms,
        preroll_s: r.preroll_s,
        agreement: AgreementConfig {
            compare: match r.compare {
                LiveCompare::Exact => Compare::Exact,
                LiveCompare::Folded => Compare::Folded,
            },
            trim_buffer_s: r.trim_buffer_s,
            prompt_chars: r.prompt_chars as usize,
            ..AgreementConfig::default()
        },
    }
}

/// `endpoint` as the endpointer takes it: the re-decode engines' silence lengths over the shared
/// thresholds.
fn endpoint_config(live: &LiveConfig) -> EndpointConfig {
    let e = &live.endpoint;
    EndpointConfig {
        vad: VadIterParams {
            threshold: e.threshold,
            neg_threshold: Some(e.neg_threshold),
            min_silence_ms: e.redecode.min_silence_ms,
            speech_pad_ms: e.speech_pad_ms,
        },
        rule1_silence_s: e.rule1_silence_s as f32,
        rule2_silence_s: e.redecode.rule2_silence_s as f32,
        rule3_max_utterance_s: e.rule3_max_utterance_s as f32,
        preroll_s: e.preroll_s as f32,
    }
}

fn speech_factory(live: &LiveConfig, source: &LiveAsrSource) -> SpeechFactory {
    let (config, vad) = (endpoint_config(live), Arc::clone(&source.vad));
    Arc::new(move || {
        let model = vad
            .lease()
            .map_err(|e| LiveError::Failed(format!("voice activity model: {e}")))?;
        Ok(Box::new(EndpointSpeech::new(model, &config)?))
    })
}

#[cfg(test)]
mod tests {
    use ot_engine_asr::testing::{FakeBackend, word_per_second};
    use ot_engine_asr::{AsrError, LanguageScore, PcmSource, WindowSpec};
    use ot_engine_config::{LoadInputs, MapEnv};
    use ot_engine_core::admission::{AdmissionLimits, NoDeviceArena};
    use ot_engine_core::{Readiness, RejectReason};
    use ot_engine_live::protocol::LiveEngineKind;
    use ot_engine_vad::testing::ScriptedVad;
    use ot_engine_vad::{VadError, VadModel};

    use super::*;
    use crate::asr::VadSource;

    struct Identifier;

    impl LanguageIdentifier for Identifier {
        fn detect(
            &self,
            _ctx: &JobCtx,
            _pcm: PcmSource<'_>,
            probes: &[WindowSpec],
        ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
            Ok(probes.iter().map(|_| Vec::new()).collect())
        }
    }

    /// Hands out `loads` scripted models, then fails.
    struct Models(std::sync::atomic::AtomicUsize);

    impl VadSource for Models {
        fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
            let left = self.0.load(std::sync::atomic::Ordering::SeqCst);
            if left == 0 {
                return Err(VadError::Runtime("no model".into()));
            }
            self.0.store(left - 1, std::sync::atomic::Ordering::SeqCst);
            Ok(Box::new(ScriptedVad::new(vec![0.0; 8])))
        }
    }

    fn admission() -> (Admission, Readiness) {
        let readiness = Readiness::new();
        readiness.set_ready();
        let admission = Admission::new(
            AdmissionLimits {
                max_audio_seconds_in_flight: 100.0,
                unknown_duration_s: 1.0,
            },
            readiness.clone(),
            Arc::new(NoDeviceArena),
            Arc::new(EngineMetrics::default()),
        );
        (admission, readiness)
    }

    fn source(models: usize) -> LiveAsrSource {
        LiveAsrSource {
            backend: Arc::new(FakeBackend::new(
                Arc::new(word_per_second),
                8,
                Duration::ZERO,
            )),
            identifier: Arc::new(Identifier),
            vad: Arc::new(
                VadPool::new(
                    Box::new(Models(std::sync::atomic::AtomicUsize::new(models))),
                    4,
                )
                .unwrap(),
            ),
            whisper: None,
        }
    }

    fn config(whisper_slots: u32) -> EngineConfig {
        let mut cfg = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        cfg.live.max_redecode_sessions.whisper = whisper_slots;
        cfg
    }

    #[test]
    fn the_protocol_offers_the_lookaheads_every_streaming_set_accepts() {
        let mut every: Vec<u32> = ot_engine_config::LiveStreamingSet::ALL
            .iter()
            .flat_map(|s| s.lookaheads().iter().copied())
            .collect();
        every.sort_unstable();
        every.dedup();
        assert_eq!(
            ot_engine_live::protocol::STREAMING_LOOKAHEADS.to_vec(),
            every
        );
    }

    #[test]
    fn a_window_is_a_live_job_admitted_for_its_audio_with_the_deadline() {
        let (admission, readiness) = admission();
        let jobs = job_source(&admission, Duration::from_secs(2));
        let before = tokio::time::Instant::now();
        let ctx = jobs(1.5).unwrap();
        assert_eq!(ctx.class, Class::Live);
        let left = ctx.deadline.duration_since(before);
        assert!(
            (Duration::from_millis(1_900)..=Duration::from_millis(2_500)).contains(&left),
            "{left:?}"
        );
        let other = jobs(1.5).unwrap();
        assert_ne!(ctx.id, other.id, "every window is its own job");
        // Admission is the engine's: a draining engine takes no more windows.
        readiness.start_draining();
        let err = jobs(1.0).unwrap_err().to_string();
        assert!(err.contains(&RejectReason::Draining.to_string()), "{err}");
    }

    #[test]
    fn the_budget_that_bounds_batch_work_bounds_live_windows_too() {
        let (admission, _readiness) = admission();
        let jobs = job_source(&admission, Duration::from_secs(2));
        let held: Vec<_> = (0..4).map(|_| jobs(25.0).unwrap()).collect();
        assert!(jobs(25.0).is_err(), "100 s of audio in flight is the cap");
        drop(held);
        assert!(
            jobs(25.0).is_ok(),
            "windows that ended gave their seconds back"
        );
    }

    #[test]
    fn a_loaded_family_with_slots_gets_an_engine_and_one_without_gets_none() {
        let (admission, _readiness) = admission();
        let sources = [source(2)];
        let metrics = EngineMetrics::default();
        let deps = LiveAsrDeps {
            admission: &admission,
            sources: &sources,
            metrics: &metrics,
            #[cfg(feature = "parakeet")]
            registry: None,
            control: None,
        };
        let engines = engines(&config(2), deps);
        assert_eq!(engines.len(), 1);
        assert_eq!(engines[0].kind(), LiveEngineKind::Whisper);
        assert!(engines[0].serves("auto") && engines[0].serves("ja"));
        assert!(super::engines(&config(0), deps).is_empty());
    }

    #[test]
    fn live_whisper_commits_by_the_policy_the_configuration_names() {
        use ot_engine_live::protocol::CommitPolicy;
        let (admission, _readiness) = admission();
        let sources = [source(2)];
        let metrics = EngineMetrics::default();
        let deps = LiveAsrDeps {
            admission: &admission,
            sources: &sources,
            metrics: &metrics,
            #[cfg(feature = "parakeet")]
            registry: None,
            control: None,
        };
        let shipped = engines(&config(1), deps);
        assert_eq!(
            shipped[0].info().commit_policy,
            CommitPolicy::AlignAtt,
            "AlignAtt ships: the same WER as LocalAgreement-2, words final sooner"
        );
        let mut opt_in = config(1);
        opt_in.live.redecode.whisper.commit_policy = LiveCommitPolicy::LocalAgreement;
        assert_eq!(
            engines(&opt_in, deps)[0].info().commit_policy,
            CommitPolicy::LocalAgreement2,
            "LocalAgreement-2 stays selectable"
        );
        let cfg = config(1);
        let parakeet = redecode_config(&cfg.live, Family::Parakeet);
        assert_eq!(parakeet.policy, Policy::LocalAgreement);
        let whisper = redecode_config(&cfg.live, Family::Whisper);
        assert_eq!(
            whisper.policy,
            Policy::AlignAtt(AlignAttConfig {
                frame_threshold: 25
            })
        );
    }

    fn count(metrics: &EngineMetrics, series: &str) -> String {
        let text = metrics.render().unwrap();
        text.lines()
            .find(|l| l.starts_with(series))
            .map_or_else(String::new, |l| {
                l.rsplit(' ').next().unwrap_or("").to_owned()
            })
    }

    #[test]
    fn a_window_s_wait_and_decode_land_in_its_engine_s_queue_and_compute_rows() {
        let metrics = EngineMetrics::default();
        let observe = window_times(&metrics, Family::Parakeet);
        observe(ot_engine_live::asr::redecode::WindowTimes {
            queue: Duration::from_millis(300),
            compute: Duration::from_millis(20),
        });
        let queue = r#"ot_engine_live_window_queue_seconds_bucket{engine="parakeet",le="0.256"}"#;
        assert_eq!(
            count(&metrics, queue),
            "0",
            "300 ms is above the 256 ms bucket"
        );
        let queue = r#"ot_engine_live_window_queue_seconds_bucket{engine="parakeet",le="0.384"}"#;
        assert_eq!(count(&metrics, queue), "1");
        let compute =
            r#"ot_engine_live_window_compute_seconds_bucket{engine="parakeet",le="0.024"}"#;
        assert_eq!(count(&metrics, compute), "1");
        let whisper = r#"ot_engine_live_window_queue_seconds_count{engine="whisper"}"#;
        assert_eq!(count(&metrics, whisper), "0");
    }

    #[test]
    fn a_tick_s_phases_its_chunks_and_its_call_reach_their_rows() {
        let metrics = EngineMetrics::default();
        let calls: Arc<std::sync::Mutex<Vec<Duration>>> = Arc::default();
        let record = Arc::clone(&calls);
        let observe = tick_times(&metrics, Arc::new(move |d| record.lock().unwrap().push(d)));
        observe(&ot_engine_live::asr::streaming::TickTimes {
            feed: Duration::from_millis(3),
            process: Duration::from_millis(7),
            answer: Duration::from_millis(1),
            chunks: 2,
        });
        assert_eq!(*calls.lock().unwrap(), [Duration::from_millis(7)]);
        for (phase, le) in [("feed", "0.004"), ("process", "0.008"), ("answer", "0.001")] {
            let series = format!(
                r#"ot_engine_live_tick_seconds_bucket{{engine="nvidia_streaming",phase="{phase}",le="{le}"}}"#
            );
            assert_eq!(count(&metrics, &series), "1", "{series}");
        }
        let chunks = r#"ot_engine_live_tick_chunks_sum{engine="nvidia_streaming"}"#;
        assert_eq!(count(&metrics, chunks), "2.0");
    }

    #[test]
    fn a_session_whose_voice_activity_model_cannot_load_gets_no_speech_source() {
        // The pool loads one model at start; the first session leases it, the second finds the
        // pool empty and the source failing.
        let src = source(1);
        let factory = speech_factory(&config(1).live, &src);
        let first = factory().unwrap();
        assert!(factory().is_err());
        drop(first);
        assert!(factory().is_ok(), "the model came back to the pool");
    }
}
