//! Shared helpers of the child-supervision tests.

#![expect(
    clippy::unwrap_used,
    reason = "shared test helpers assert by panicking"
)]

use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_audio::child::{ChildCommand, ReapOutcome, Supervisor};
use ot_engine_audio::session::{ChildDecoder, ChildSettings};

pub(crate) const FAKE_CHILD: &str = env!("CARGO_BIN_EXE_fake-child");

/// Records every signal and every reaped child.
#[derive(Default)]
pub(crate) struct Recorder {
    pub terminated: Mutex<Vec<u32>>,
    pub reaped: Mutex<Vec<ReapOutcome>>,
}

impl Supervisor for Recorder {
    fn terminate(&self, pid: u32) {
        self.terminated.lock().unwrap().push(pid);
        // Real termination, so a test that sends it leaves no child behind.
        ot_engine_audio::child::OsSupervisor.terminate(pid);
    }

    fn reaped(&self, outcome: &ReapOutcome) {
        self.reaped.lock().unwrap().push(*outcome);
    }
}

pub(crate) fn settings() -> ChildSettings {
    ChildSettings {
        read_ahead_bytes: 1 << 20,
        read_chunk_bytes: 64 * 1024,
        reap_grace: Duration::from_millis(300),
        first_audio_timeout: Duration::from_secs(10),
        max_concurrent: 8,
        require_sandbox: false,
    }
}

pub(crate) fn command(args: &[&str]) -> ChildCommand {
    ChildCommand {
        program: FAKE_CHILD.into(),
        args: args.iter().map(Into::into).collect(),
    }
}

pub(crate) fn decoder(args: &[&str], recorder: &Arc<Recorder>) -> ChildDecoder {
    ChildDecoder::with(
        command(args),
        settings(),
        recorder.clone(),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    )
}
