//! The user-facing decode errors are the texts the Python path raises.

#![expect(clippy::expect_used, reason = "tests assert by panicking")]

use std::path::Path;

use ot_engine_audio::errors::text;

fn python_source(relative: &str) -> String {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../");
    std::fs::read_to_string(root.join(relative)).expect(relative)
}

#[test]
fn error_table_matches_python_texts() {
    let processor = python_source("backend/app/tasks/transcription/audio_processor.py");
    let track = python_source("backend/app/api/endpoints/files/audio_track.py");
    let pinned = python_source("backend/tests/unit/test_audio_processor_error_messages.py");
    for sentence in [
        text::EMPTY,
        text::NO_AUDIO,
        text::CORRUPT,
        text::UNSUPPORTED,
        text::DRM,
        text::NO_OUTPUT,
        text::GENERIC,
    ] {
        assert!(
            processor.contains(sentence),
            "audio_processor.py does not raise: {sentence}"
        );
    }
    assert!(
        track.contains(&format!("{}{{requested}}", text::NO_TRACK_PREFIX)),
        "audio_track.py message"
    );
    // The sentences the Python unit test pins as classifying to a specific reason.
    for sentence in [
        text::NO_AUDIO,
        text::CORRUPT,
        text::UNSUPPORTED,
        text::DRM,
        text::GENERIC,
    ] {
        assert!(
            pinned.contains(sentence),
            "test_audio_processor_error_messages.py pins: {sentence}"
        );
    }
}
