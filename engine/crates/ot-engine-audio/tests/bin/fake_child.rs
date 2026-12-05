//! A decoder child that speaks the protocol without libav, for the parent-side tests.
//!
//! `fake_child <mode> [arg]`; stdin and stdout are the channel. Modes: `ok` (derives samples from
//! the bytes it reads: sample = byte * 100), `synthetic N` (N one-second blocks, ignores the
//! object), `crash-after K`, `garbage`, `bad-index`, `oversize-read`, `stream-forever`,
//! `silent`, `stall`, `fail <kind>`, `empty-done`.

use std::io::{self, Read, Write};
use std::process::ExitCode;

use ot_engine_audio::decoder::{CodecKind, ContainerKind, MAX_BLOCK_SAMPLES, StreamProbe};
use ot_engine_audio::protocol::{ChildFailure, ChildFrame, ParentFrame, Start};
use ot_engine_audio::sandbox::{SandboxPolicy, apply};
use ot_engine_core::AudioSeconds;

fn read_frame(input: &mut impl Read) -> io::Result<Option<Vec<u8>>> {
    let mut len = [0u8; 4];
    match input.read_exact(&mut len) {
        Ok(()) => {}
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => return Ok(None),
        Err(e) => return Err(e),
    }
    let mut body = vec![0u8; u32::from_be_bytes(len) as usize];
    input.read_exact(&mut body)?;
    Ok(Some(body))
}

fn write_frame(out: &mut impl Write, body: &[u8]) -> io::Result<()> {
    out.write_all(
        &u32::try_from(body.len())
            .map_err(io::Error::other)?
            .to_be_bytes(),
    )?;
    out.write_all(body)?;
    out.flush()
}

fn send(out: &mut impl Write, frame: &ChildFrame) -> io::Result<()> {
    write_frame(out, &frame.encode())
}

fn probe(start: &Start) -> ChildFrame {
    ChildFrame::Probe(StreamProbe {
        container: ContainerKind::Mp4,
        audio_streams: 2,
        selected: start.audio_stream_index,
        duration: Some(AudioSeconds(1.0)),
        opened_decoders: vec![CodecKind::Aac],
    })
}

fn pcm(index: u64, len: usize) -> ChildFrame {
    let samples: Vec<i16> = (0..len)
        .map(|i| i16::try_from(i % 1000).unwrap_or(0))
        .collect();
    ChildFrame::Pcm {
        index,
        samples: samples.into(),
    }
}

fn run(mode: &str, arg: Option<&str>) -> io::Result<()> {
    let mut input = io::stdin().lock();
    let mut out = io::stdout().lock();
    let Some(first) = read_frame(&mut input)? else {
        return Ok(());
    };
    let Ok(ParentFrame::Start(start)) = ParentFrame::decode(&first) else {
        return Err(io::Error::other("no Start"));
    };
    let count: u64 = arg.and_then(|a| a.parse().ok()).unwrap_or(1);
    match mode {
        "ok" => ok(&start, &mut input, &mut out),
        "synthetic" => {
            send(&mut out, &probe(&start))?;
            for i in 0..count {
                send(&mut out, &pcm(i, MAX_BLOCK_SAMPLES))?;
            }
            send(
                &mut out,
                &ChildFrame::Done {
                    total_samples: count * MAX_BLOCK_SAMPLES as u64,
                },
            )
        }
        "crash-after" => {
            send(&mut out, &probe(&start))?;
            for i in 0..count {
                send(&mut out, &pcm(i, 100))?;
            }
            std::process::exit(3)
        }
        "garbage" => {
            send(&mut out, &probe(&start))?;
            write_frame(&mut out, &[0xee, 1, 2, 3])
        }
        "bad-index" => {
            send(&mut out, &probe(&start))?;
            send(&mut out, &pcm(5, 10))
        }
        "oversize-read" => send(
            &mut out,
            &ChildFrame::Read {
                offset: 0,
                len: u32::MAX,
            },
        ),
        "stream-forever" => {
            send(&mut out, &probe(&start))?;
            for i in 0.. {
                send(&mut out, &pcm(i, MAX_BLOCK_SAMPLES))?;
            }
            Ok(())
        }
        "stall" => {
            // Asks for data and never reads the answers: the parent's writes back up.
            loop {
                send(
                    &mut out,
                    &ChildFrame::Read {
                        offset: 0,
                        len: start.max_read,
                    },
                )?;
            }
        }
        "silent" => {
            while read_frame(&mut input)?.is_some() {}
            Ok(())
        }
        "fail" => {
            let kind = match arg {
                Some("no-audio") => ChildFailure::NoAudioStream,
                Some("corrupt") => ChildFailure::Corrupt,
                Some("drm") => ChildFailure::Drm,
                Some("oom") => ChildFailure::OutOfMemory,
                _ => ChildFailure::Internal,
            };
            send(&mut out, &ChildFrame::Failed(kind))
        }
        "empty-done" => {
            send(&mut out, &probe(&start))?;
            send(&mut out, &ChildFrame::Done { total_samples: 0 })
        }
        other => Err(io::Error::other(format!("unknown mode {other}"))),
    }
}

/// Reads the whole object through `Read` frames and turns each byte into a sample.
fn ok(start: &Start, input: &mut impl Read, out: &mut impl Write) -> io::Result<()> {
    if start.audio_stream_index >= 2 {
        return send(out, &ChildFrame::Failed(ChildFailure::TrackOutOfRange));
    }
    send(out, &probe(start))?;
    let (mut offset, mut index, mut total) = (0u64, 0u64, 0u64);
    while offset < start.object_size {
        send(
            out,
            &ChildFrame::Read {
                offset,
                len: start.max_read.min(65_536),
            },
        )?;
        let Some(body) = read_frame(input)? else {
            return Ok(());
        };
        let data = match ParentFrame::decode(&body) {
            Ok(ParentFrame::Data(d)) => d,
            _ => return send(out, &ChildFrame::Failed(ChildFailure::Corrupt)),
        };
        offset += data.len() as u64;
        for piece in data.chunks(MAX_BLOCK_SAMPLES) {
            let samples: Vec<i16> = piece.iter().map(|&b| i16::from(b) * 100).collect();
            total += samples.len() as u64;
            send(
                out,
                &ChildFrame::Pcm {
                    index,
                    samples: samples.into(),
                },
            )?;
            index += 1;
        }
    }
    send(
        out,
        &ChildFrame::Done {
            total_samples: total,
        },
    )
}

fn main() -> ExitCode {
    let mut args: Vec<String> = std::env::args().collect();
    // `sandboxed <mode> ...`: apply the real sandbox before anything else, like the real child.
    if args.get(1).map(String::as_str) == Some("sandboxed") {
        args.remove(1);
        let parent_pid = args
            .windows(2)
            .find(|w| w[0] == "--parent-pid")
            .and_then(|w| w[1].parse().ok());
        let policy = SandboxPolicy {
            cpu_seconds: 30,
            address_space_mib: 4096,
            parent_pid,
            readable_files: Vec::new(),
        };
        if apply(&policy).is_err() {
            return ExitCode::from(2);
        }
    }
    let mode = args.get(1).map_or("ok", String::as_str);
    match run(mode, args.get(2).map(String::as_str)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => ExitCode::from(1),
    }
}
