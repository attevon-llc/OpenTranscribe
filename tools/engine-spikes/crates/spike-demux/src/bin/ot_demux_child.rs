//! `ot-demux` prototype child (S13 design (a)): libav demux and decode of one audio stream, with
//! its bytes served by the parent over the socketpair on stdin; PCM (s16le mono 16 kHz) goes to
//! stdout. The child has no network and opens no file.
//!
//! libav reads through ffmpeg-next's own custom I/O (`StreamIo::from_read_seek`); every stream
//! other than the chosen audio stream is set to `AVDISCARD_ALL`, so interleaved video is skipped
//! at the demuxer and never decoded. Usage: `ot-demux-child <audio-stream-index>`.

use std::io::Write;
use std::os::fd::AsFd;
use std::os::unix::net::UnixStream;
use std::process::ExitCode;

use anyhow::{Context, Result, bail};
use ffmpeg::format::context::StreamIo;
use ffmpeg::format::{Sample, sample::Type};
use ffmpeg::software::resampling;
use ffmpeg::{ChannelLayout, codec, frame, media};
use ffmpeg_next as ffmpeg;
use spike_demux::relay_io::Relay;

const BUFFER: usize = 256 << 10;

#[expect(
    unsafe_code,
    reason = "ffmpeg-next has no safe setter for AVStream::discard"
)]
fn discard_stream(input: &mut ffmpeg::format::context::Input, index: usize) {
    if let Some(mut stream) = input.stream_mut(index) {
        // SAFETY: `stream` borrows the open input, so the AVStream pointer is valid and nothing
        // else touches it while this single field is written.
        unsafe {
            (*stream.as_mut_ptr()).discard = ffmpeg::ffi::AVDiscard::AVDISCARD_ALL;
        }
    }
}

fn run(audio_index: usize) -> Result<()> {
    ffmpeg::init()?;
    let stdin = std::io::stdin();
    let socket = UnixStream::from(stdin.as_fd().try_clone_to_owned()?);
    let relay = Relay::open(socket).context("opening the relay")?;
    let io = StreamIo::from_read_seek_with_capacity(relay, BUFFER)?;
    let mut input =
        ffmpeg::format::input_from_stream(io, None, None).context("opening the container")?;

    let audio_streams: Vec<usize> = input
        .streams()
        .filter(|s| s.parameters().medium() == media::Type::Audio)
        .map(|s| s.index())
        .collect();
    let Some(&chosen) = audio_streams.get(audio_index) else {
        bail!(
            "no audio stream {audio_index} (found {})",
            audio_streams.len()
        );
    };
    let others: Vec<usize> = input
        .streams()
        .map(|s| s.index())
        .filter(|i| *i != chosen)
        .collect();
    for index in others {
        discard_stream(&mut input, index);
    }

    let parameters = input
        .stream(chosen)
        .context("audio stream vanished")?
        .parameters();
    let mut decoder = codec::context::Context::from_parameters(parameters)?
        .decoder()
        .audio()?;
    let layout = if decoder.channel_layout().is_empty() {
        ChannelLayout::default(i32::from(decoder.channels()))
    } else {
        decoder.channel_layout()
    };
    let mut resampler = resampling::Context::get(
        decoder.format(),
        layout,
        decoder.rate(),
        Sample::I16(Type::Packed),
        ChannelLayout::MONO,
        16_000,
    )?;
    let mut out = std::io::stdout().lock();
    let mut decoded = frame::Audio::empty();
    let mut resampled = frame::Audio::empty();
    let mut emit = |resampled: &frame::Audio| -> Result<()> {
        let bytes = resampled.samples() * 2;
        Ok(out.write_all(&resampled.data(0)[..bytes])?)
    };
    for (stream, packet) in input.packets() {
        if stream.index() != chosen {
            continue;
        }
        decoder.send_packet(&packet)?;
        while decoder.receive_frame(&mut decoded).is_ok() {
            if decoded.channel_layout().is_empty() {
                decoded.set_channel_layout(layout);
            }
            resampler.run(&decoded, &mut resampled)?;
            emit(&resampled)?;
        }
    }
    decoder.send_eof()?;
    while decoder.receive_frame(&mut decoded).is_ok() {
        resampler.run(&decoded, &mut resampled)?;
        emit(&resampled)?;
    }
    loop {
        resampler.flush(&mut resampled)?;
        if resampled.samples() == 0 {
            break;
        }
        emit(&resampled)?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let index = std::env::args()
        .nth(1)
        .and_then(|a| a.parse().ok())
        .unwrap_or(0);
    match run(index) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("ot-demux-child: {error:#}");
            ExitCode::FAILURE
        }
    }
}
