//! Helpers the two splice-invariant test files share: the pinned test ffmpeg and a reader of the
//! init segment's tracks and of the pieces a splitter returns.

use std::path::PathBuf;

use mp4_atom::{Buf as _, DecodeMaybe as _, FourCC, Header, Moov};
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
