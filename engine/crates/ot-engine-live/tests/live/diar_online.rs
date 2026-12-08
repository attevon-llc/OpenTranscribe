//! Online diarization on scripted models (no GPU, no corpus audio): who speaks is written into
//! the audio itself (a sample of `VOICE * k` is voice `k`), the stub segmentation marks each
//! frame for the voice most of its samples carry, and the stub embedding of voice `k` is a fixed
//! vector. Time is tokio's paused clock, so a tick is exactly one `sleep(TICK)`.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use ot_diart::ClusterConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::diar::{
    ConsolidationSettings, LiveDiarModels, LocalSegmentation, MaskRequest, OnlineDiarizer,
    OnlineSettings,
};
use ot_engine_live::error::LiveError;
use ot_engine_live::parts::{
    CentroidFeed, CentroidTick, DiarSession, DiarSessionCfg, LiveDiarizer,
};
use ot_engine_live::protocol::{RelabelReason, ServerEvent};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use tokio::sync::watch;

/// The i16 amplitude of voice 1; voice `k` is `k` times it (0.1 · k at f32 scale).
pub(crate) const VOICE: i16 = 3_277;
const RATE: usize = 16_000;
const WINDOW: usize = 10 * RATE;
const FRAMES: usize = 589;
const SPEAKERS: usize = 3;
const TICK: Duration = Duration::from_millis(500);

/// The voice a sample carries, 0 for silence.
fn voice_of(x: f32) -> usize {
    let k = (x * 10.0).round();
    if (1.0..=SPEAKERS as f32).contains(&k) {
        k as usize
    } else {
        0
    }
}

fn frame_voice(window: &[f32], f: usize) -> usize {
    let span = &window[f * window.len() / FRAMES..(f + 1) * window.len() / FRAMES];
    let mut counts = [0_usize; SPEAKERS + 1];
    for &x in span {
        counts[voice_of(x)] += 1;
    }
    (1..=SPEAKERS)
        .filter(|&k| counts[k] > 0)
        .max_by_key(|&k| counts[k])
        .unwrap_or(0)
}

/// Scripted models; counts the calls and the size of each.
pub(crate) struct Voices {
    /// The embedding of voice `k` is `embeddings[k - 1]`.
    embeddings: Vec<Vec<f32>>,
    pub(crate) segment_calls: Mutex<Vec<usize>>,
    pub(crate) embed_calls: Mutex<Vec<usize>>,
    /// How long a segmentation call takes (tokio time).
    delay: Duration,
}

impl Voices {
    pub(crate) fn new(embeddings: Vec<Vec<f32>>) -> Self {
        Self {
            embeddings,
            segment_calls: Mutex::new(Vec::new()),
            embed_calls: Mutex::new(Vec::new()),
            delay: Duration::ZERO,
        }
    }
}

#[async_trait]
impl LiveDiarModels for Voices {
    fn window_samples(&self) -> usize {
        WINDOW
    }

    fn embedding_dim(&self) -> usize {
        self.embeddings[0].len()
    }

    async fn segment(
        &self,
        windows: Vec<Arc<[f32]>>,
    ) -> Result<Vec<Option<LocalSegmentation>>, LiveError> {
        self.segment_calls.lock().unwrap().push(windows.len());
        tokio::time::sleep(self.delay).await;
        Ok(windows
            .iter()
            .map(|w| {
                let mut values = vec![0.0; FRAMES * SPEAKERS];
                for f in 0..FRAMES {
                    let k = frame_voice(w, f);
                    if k > 0 {
                        values[f * SPEAKERS + k - 1] = 1.0;
                    }
                }
                Some(LocalSegmentation {
                    frames: FRAMES,
                    speakers: SPEAKERS,
                    values,
                })
            })
            .collect())
    }

    async fn embed(
        &self,
        windows: Vec<Arc<[f32]>>,
        requests: Vec<MaskRequest>,
    ) -> Result<Vec<Option<Vec<f32>>>, LiveError> {
        self.embed_calls.lock().unwrap().push(requests.len());
        Ok(requests
            .iter()
            .map(|r| {
                let w = &windows[r.window];
                let mut weight = [0.0_f32; SPEAKERS + 1];
                for (f, m) in r.mask.iter().enumerate() {
                    weight[frame_voice(w, f)] += m;
                }
                let k = (1..=SPEAKERS).max_by(|&a, &b| weight[a].total_cmp(&weight[b]))?;
                self.embeddings.get(k - 1).cloned()
            })
            .collect())
    }
}

/// Axis `i` of a 16-dimensional space, scaled (the diarizer normalises).
fn axis(i: usize) -> Vec<f32> {
    let mut v = vec![0.0; 16];
    v[i] = 3.0;
    v
}

/// The plan's defaults with a `delta_new` that keeps orthogonal voices apart (the AMI value,
/// 1.057, is tuned on real embeddings, where two voices are never orthogonal).
pub(crate) fn settings(tick: Duration) -> OnlineSettings {
    OnlineSettings {
        tick,
        cluster: ClusterConfig {
            delta_new: 0.7,
            ..OnlineSettings::new().cluster
        },
        ..OnlineSettings::new()
    }
}

struct Session {
    ring: Arc<PcmRing>,
    sink: EventSink,
    ticks: watch::Receiver<CentroidTick>,
    diar: Box<dyn DiarSession>,
    written: u64,
}

impl Session {
    fn open(diarizer: &OnlineDiarizer) -> Self {
        let ring = Arc::new(PcmRing::new(30 * RATE));
        let sink = EventSink::new();
        let (feed, ticks) = CentroidFeed::channel();
        let diar = diarizer.open(&DiarSessionCfg {
            session_uuid: "s".to_owned(),
            sink: sink.clone(),
            ring: Arc::clone(&ring),
            centroids: feed,
        });
        Self {
            ring,
            sink,
            ticks,
            diar,
            written: 0,
        }
    }

    /// Half a second of voice `k` (0: silence).
    fn speak(&mut self, k: i16) {
        let samples = vec![VOICE * k; RATE / 2];
        self.ring
            .write(self.written, &samples, std::time::Instant::now())
            .unwrap();
        self.written += samples.len() as u64;
        self.diar
            .on_audio(&self.ring, SessionTime::from_sample(self.written));
    }

    fn events(&self) -> Vec<ServerEvent> {
        self.sink.drain().into_iter().map(|f| f.event).collect()
    }
}

/// Starts a diarizer and waits half a tick, so the test's own wake-ups fall between ticks.
async fn start(models: Arc<Voices>) -> OnlineDiarizer {
    start_with(models, settings(TICK)).await
}

async fn start_with(models: Arc<Voices>, settings: OnlineSettings) -> OnlineDiarizer {
    let d = OnlineDiarizer::start(
        models,
        settings,
        Arc::new(EngineMetrics::default()),
        &tokio::runtime::Handle::current(),
    )
    .unwrap();
    tokio::time::sleep(TICK / 2).await;
    d
}

/// Voice 1 for 3 s, voice 2 for 3 s, 1 s of silence, voice 1 for 3 s, voice 2 for 2 s.
const SCRIPT: [(i16, usize); 5] = [(1, 6), (2, 6), (0, 2), (1, 6), (2, 4)];

/// Speaks the script, one half-second per tick, and closes the session.
async fn replay(diarizer: &OnlineDiarizer) -> (Vec<ServerEvent>, Vec<CentroidTick>) {
    replay_script(diarizer, &SCRIPT).await
}

/// Speaks `script` (voice, half-seconds), one half-second per tick, and closes the session.
async fn replay_script(
    diarizer: &OnlineDiarizer,
    script: &[(i16, usize)],
) -> (Vec<ServerEvent>, Vec<CentroidTick>) {
    let mut s = Session::open(diarizer);
    let mut events = Vec::new();
    let mut ticks = Vec::new();
    for &(k, halves) in script {
        for _ in 0..halves {
            s.speak(k);
            tokio::time::sleep(TICK).await;
            events.extend(s.events());
            if s.ticks.has_changed().unwrap() {
                ticks.push(s.ticks.borrow_and_update().clone());
            }
        }
    }
    s.diar.on_stop();
    events.extend(s.events());
    (events, ticks)
}

fn speakers(events: &[ServerEvent]) -> Vec<(u32, f64)> {
    events
        .iter()
        .filter_map(|e| match e {
            ServerEvent::Speaker {
                speaker,
                first_heard,
            } => Some((*speaker, *first_heard)),
            _ => None,
        })
        .collect()
}

/// Confirmed turns as (speaker, start, end).
fn turns(events: &[ServerEvent]) -> Vec<(u32, f64, f64)> {
    events
        .iter()
        .filter_map(|e| match e {
            ServerEvent::Turn {
                start,
                end,
                speaker,
                provisional: false,
            } => Some((*speaker, *start, *end)),
            _ => None,
        })
        .collect()
}

#[tokio::test(start_paused = true)]
async fn two_voices_are_numbered_by_first_speech_and_a_returning_voice_keeps_its_number() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1)]));
    let diarizer = start(Arc::clone(&models)).await;
    let (events, _) = replay(&diarizer).await;

    let heard = speakers(&events);
    assert_eq!(
        heard.iter().map(|h| h.0).collect::<Vec<_>>(),
        vec![1, 2],
        "two voices, two numbers, none reused or added: {heard:?}"
    );
    assert!(heard[0].1 < 0.1, "voice 1 opens the session: {heard:?}");
    assert!(
        (heard[1].1 - 3.0).abs() < 0.1,
        "voice 2 starts at 3 s: {heard:?}"
    );

    let turns = turns(&events);
    let near = |a: f64, b: f64| (a - b).abs() < 0.1;
    // The newest window answers for the half-second that ends 0.5 s before its end (diart's
    // region at a 1 s latency), so the last turn is confirmed at 11.5 s when the session stops.
    let expect = [
        (1, 0.0, 3.0),
        (2, 3.0, 6.0),
        (1, 7.0, 10.0),
        (2, 10.0, 11.5),
    ];
    assert_eq!(turns.len(), expect.len(), "{turns:?}");
    for (got, want) in turns.iter().zip(expect) {
        assert!(
            got.0 == want.0 && near(got.1, want.1) && near(got.2, want.2),
            "turn {got:?}, expected about {want:?}; all: {turns:?}"
        );
    }
}

#[tokio::test(start_paused = true)]
async fn replaying_the_same_audio_gives_the_same_numbers_and_turns() {
    let a = replay(&start(Arc::new(Voices::new(vec![axis(0), axis(1)]))).await).await;
    let b = replay(&start(Arc::new(Voices::new(vec![axis(0), axis(1)]))).await).await;
    assert!(speakers(&a.0).len() == 2, "{:?}", a.0);
    assert_eq!(a.0, b.0);
}

#[tokio::test(start_paused = true)]
async fn every_tick_publishes_the_numbered_speakers_centroids() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1)]));
    let diarizer = start(Arc::clone(&models)).await;
    let (_, ticks) = replay(&diarizer).await;
    let halves: usize = SCRIPT.iter().map(|s| s.1).sum();
    assert!(
        ticks.len() >= halves - 1,
        "a centroid tick for every window: {} of {halves}",
        ticks.len()
    );
    let last = ticks.last().unwrap();
    let numbers: Vec<u32> = last.speakers.iter().map(|c| c.speaker).collect();
    assert_eq!(numbers, vec![1, 2]);
    for c in &last.speakers {
        let axis = c.speaker as usize - 1;
        let off: f32 = c
            .sum
            .iter()
            .enumerate()
            .filter(|(i, _)| *i != axis)
            .map(|(_, v)| v.abs())
            .sum();
        assert!(c.sum[axis] > 1.0 && off == 0.0, "{c:?}");
        assert!(c.evidence_s > 2.0, "seconds of clean speech: {c:?}");
    }
    let evidence: Vec<f32> = ticks
        .iter()
        .filter_map(|t| t.speakers.first().map(|c| c.evidence_s))
        .collect();
    assert!(evidence.windows(2).all(|w| w[1] >= w[0]), "{evidence:?}");
}

#[tokio::test(start_paused = true)]
async fn two_sessions_share_one_segmentation_call_and_one_embedding_call_per_tick() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1)]));
    let diarizer = start(Arc::clone(&models)).await;
    let mut a = Session::open(&diarizer);
    let mut b = Session::open(&diarizer);
    for _ in 0..6 {
        a.speak(1);
        b.speak(2);
        tokio::time::sleep(TICK).await;
    }
    let segments = models.segment_calls.lock().unwrap().clone();
    let embeds = models.embed_calls.lock().unwrap().clone();
    assert_eq!(
        segments,
        vec![2; 6],
        "one call per tick, both windows in it"
    );
    assert_eq!(
        embeds,
        vec![2; 6],
        "one call per tick, one voice per window"
    );
    assert_eq!(speakers(&a.events()).len(), 1);
    assert_eq!(speakers(&b.events()).len(), 1);
}

#[tokio::test(start_paused = true)]
async fn a_session_that_falls_behind_catches_up_in_order_without_skipping_windows() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1)]));
    let diarizer = start(Arc::clone(&models)).await;
    let mut s = Session::open(&diarizer);
    // Three seconds arrive at once: six windows are due, four run on the first tick.
    for _ in 0..6 {
        s.speak(1);
    }
    tokio::time::sleep(TICK).await;
    tokio::time::sleep(TICK).await;
    assert_eq!(*models.segment_calls.lock().unwrap(), vec![4, 2]);
    let turns: Vec<(f64, f64)> = s
        .events()
        .iter()
        .filter_map(|e| match e {
            ServerEvent::Turn { start, end, .. } => Some((*start, *end)),
            _ => None,
        })
        .collect();
    // Six windows in order: the turn runs from the start to the sixth window's region (2.5 s).
    let last = turns.last().unwrap();
    assert!(last.0 < 0.1 && (last.1 - 2.5).abs() < 0.1, "{turns:?}");
}

#[tokio::test(start_paused = true)]
async fn a_slow_tick_coalesces_the_windows_that_arrive_meanwhile_instead_of_queueing_calls() {
    let mut voices = Voices::new(vec![axis(0), axis(1)]);
    voices.delay = TICK * 3;
    let models = Arc::new(voices);
    let diarizer = start(Arc::clone(&models)).await;
    let mut s = Session::open(&diarizer);
    for _ in 0..8 {
        s.speak(1);
        tokio::time::sleep(TICK).await;
    }
    let calls = models.segment_calls.lock().unwrap().clone();
    assert!(
        (2..=3).contains(&calls.len()),
        "a 1.5 s call on a 0.5 s tick runs about every 2 s, not every tick: {calls:?}"
    );
    assert!(
        calls.iter().skip(1).all(|&n| n > 1),
        "the windows catch up: {calls:?}"
    );
}

/// Voice 3 sits 0.75 in cosine distance from voice 1 (past the tests' `delta_new` of 0.7, so the
/// online clustering gives it a centre of its own) and is orthogonal to voice 2.
fn near_voice_one() -> Vec<f32> {
    let mut v = vec![0.0; 16];
    v[0] = 0.75;
    v[2] = 3.0 * (1.0_f32 - 0.0625).sqrt();
    v
}

/// Voice 1 for 6 s, voice 2 for 6 s, then the voice the online clustering split off voice 1
/// for 12 s.
const SPLIT: [(i16, usize); 3] = [(1, 12), (2, 12), (3, 24)];

/// Consolidation every 5 s, clustering at a raw cosine of 0.2 (voices 1 and 3 are at 0.25).
fn consolidating() -> OnlineSettings {
    OnlineSettings {
        consolidation: Some(ConsolidationSettings {
            every_s: 5.0,
            span_s: 600.0,
            min_cosine: 0.2,
            margin: 0.1,
        }),
        ..settings(TICK)
    }
}

fn relabels(events: &[ServerEvent]) -> Vec<(usize, u32, u32, RelabelReason)> {
    events
        .iter()
        .enumerate()
        .filter_map(|(i, e)| match e {
            ServerEvent::SpeakerRelabel { from, to, reason } => Some((i, *from, *to, *reason)),
            _ => None,
        })
        .collect()
}

#[tokio::test(start_paused = true)]
async fn consolidation_joins_a_split_speaker_once_and_its_number_is_never_sent_again() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1), near_voice_one()]));
    let diarizer = start_with(models, consolidating()).await;
    let (events, ticks) = replay_script(&diarizer, &SPLIT).await;

    let numbers: Vec<u32> = speakers(&events).iter().map(|h| h.0).collect();
    assert_eq!(numbers, vec![1, 2, 3], "voice 3 first gets its own number");
    let joined = relabels(&events);
    assert_eq!(joined.len(), 1, "{joined:?}");
    let (at, from, to, reason) = joined[0];
    assert_eq!((from, to, reason), (3, 1, RelabelReason::Consolidation));
    let later_three = events[at..].iter().any(|e| {
        matches!(
            e,
            ServerEvent::Turn { speaker: 3, .. } | ServerEvent::Speaker { speaker: 3, .. }
        )
    });
    assert!(
        !later_three,
        "nothing names speaker 3 after the relabel: {:?}",
        &events[at..]
    );
    let last = ticks.last().unwrap();
    let published: Vec<u32> = last.speakers.iter().map(|c| c.speaker).collect();
    assert_eq!(published, vec![1, 2], "one centroid for the joined speaker");
}

#[tokio::test(start_paused = true)]
async fn without_consolidation_a_split_speaker_keeps_its_number_and_nothing_is_relabelled() {
    let models = Arc::new(Voices::new(vec![axis(0), axis(1), near_voice_one()]));
    let diarizer = start(models).await;
    let (events, _) = replay_script(&diarizer, &SPLIT).await;
    let numbers: Vec<u32> = speakers(&events).iter().map(|h| h.0).collect();
    assert_eq!(numbers, vec![1, 2, 3]);
    assert!(relabels(&events).is_empty(), "{events:?}");
}
