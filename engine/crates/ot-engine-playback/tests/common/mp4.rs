//! Helpers the two splice-invariant test files share: the pinned test ffmpeg, the sandboxed
//! backend over it, and a reader of the init segment's tracks, the fragments and the pieces a
//! splitter returns.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;
use std::time::Duration;

use mp4_atom::{Buf as _, DecodeMaybe as _, FourCC, Header, Moov, Traf};
use ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S as TIMELINE_ORIGIN_S;
use ot_engine_audio::ffmpeg::runner::{Runner, RunnerSettings};
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_playback::child::ChildBackend;
use ot_engine_playback::splitter::{Init, Piece};

pub(crate) fn ffmpeg() -> PathBuf {
    let path = PathBuf::from(
        std::env::var("OT_ENGINE_TEST_FFMPEG").unwrap_or_else(|_| "/opt/ffmpeg/bin/ffmpeg".into()),
    );
    assert!(
        path.is_file(),
        "the pinned test ffmpeg is required at {}: set OT_ENGINE_TEST_FFMPEG to `scripts/engine/engine-test-ffmpeg.sh`'s output",
        path.display()
    );
    path
}

pub(crate) struct Track {
    pub(crate) id: u32,
    pub(crate) timescale: u32,
    pub(crate) video: bool,
}

pub(crate) fn tracks(init: &[u8]) -> Vec<Track> {
    let mut view = init;
    while view.has_remaining() {
        let mut peek = view;
        let h = Header::decode_maybe(&mut peek).unwrap().unwrap();
        let len = (view.remaining() - peek.remaining()) + h.size.unwrap();
        if h.kind == FourCC::new(b"moov") {
            let moov = Moov::decode_maybe(&mut &view[..len]).unwrap().unwrap();
            return moov
                .trak
                .iter()
                .map(|t| Track {
                    id: t.tkhd.track_id,
                    timescale: t.mdia.mdhd.timescale,
                    video: t.mdia.hdlr.handler == FourCC::new(b"vide"),
                })
                .collect();
        }
        view = &view[len..];
    }
    panic!("no moov")
}

pub(crate) fn segments(pieces: &[Piece]) -> Vec<(u32, &[u8])> {
    pieces
        .iter()
        .filter_map(|p| match p {
            Piece::Segment { n, bytes } => Some((*n, bytes.as_slice())),
            Piece::Init(_) => None,
        })
        .collect()
}

pub(crate) fn init_of(pieces: &[Piece]) -> &Init {
    match pieces.first() {
        Some(Piece::Init(i)) => i,
        other => panic!("no init first: {other:?}"),
    }
}

/// A command for `program` with the library directory of its build on `LD_LIBRARY_PATH`.
pub(crate) fn command(program: &Path) -> Command {
    let mut c = Command::new(program);
    if let Some(lib) = program
        .parent()
        .and_then(Path::parent)
        .map(|p| p.join("lib"))
    {
        c.env("LD_LIBRARY_PATH", lib);
    }
    c
}

pub(crate) fn runner(dir: &Path, binary: PathBuf) -> Runner {
    Runner::new(RunnerSettings {
        ffmpeg: binary,
        input_spool_dir: dir.join("input"),
        input_spool_max_bytes: 1 << 30,
        output_dir: dir.join("output"),
        read_chunk_bytes: 1 << 20,
        reap_grace: Duration::from_secs(2),
        max_concurrent: 2,
    })
}

/// The backend the engine serves with: `binary` in the sandbox.
pub(crate) fn backend(dir: &Path, binary: PathBuf) -> ChildBackend {
    let runner = runner(dir, binary);
    let http = HttpTimeouts {
        connect: Duration::from_secs(1),
        read: Duration::from_secs(1),
        total: Duration::from_secs(1),
        max_retries: 0,
    };
    ChildBackend::new(
        Arc::new(runner),
        Arc::new(SsrfPolicy::new(Vec::<String>::new(), false)),
        http,
    )
}

/// The start of a fragment's first sample in seconds, the timeline origin removed.
pub(crate) fn fragment_start(traf: &Traf, tracks: &[Track]) -> f64 {
    let t = tracks.iter().find(|t| t.id == traf.tfhd.track_id).unwrap();
    traf.tfdt.as_ref().unwrap().base_media_decode_time as f64 / f64::from(t.timescale)
        - TIMELINE_ORIGIN_S as f64
}

/// The flags of a fragment's first sample.
pub(crate) fn first_sample_flags(traf: &Traf) -> Option<u32> {
    traf.trun
        .first()
        .and_then(|r| r.samples.iter().next())
        .and_then(|e| e.flags)
        .or(traf.tfhd.default_sample_flags)
}
