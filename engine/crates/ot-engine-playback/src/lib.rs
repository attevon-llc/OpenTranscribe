//! On-demand HLS playback (docs/design/v080_media_playback_plan.md section 3).
//!
//! A file the browser cannot play is transcoded on request, like Jellyfin's dynamic HLS: the VOD
//! playlist lists every segment up front ([`playlist`]), a segment request that is not cached
//! starts (or restarts) one media child at that segment ([`rules`]), the child writes one
//! fragmented-MP4 stream to its stdout (`ot_engine_audio::ffmpeg::args::Recipe::playback`),
//! and the parent cuts it into HLS segments by
//! fragment start time ([`splitter`]) into a bounded, LRU-swept cache ([`cache`]). Throttling is
//! pipe backpressure: the job stops reading stdout when it is far enough ahead of the viewer
//! ([`job`]). [`service::Playback`] holds the sessions.
//!
//! A `hls_copy` rendition copies the source's video instead of encoding it: its segments are cut at
//! the source's keyframes, which [`keyframes`] finds with a demux-only scan of the file.
//!
//! The crate never starts a process itself: [`child::ChildBackend`] runs every probe and job
//! on `ot-engine-audio`'s sandboxed ffmpeg runner, behind the [`backend::MediaBackend`]
//! trait the tests fake.

#![forbid(unsafe_code)]

pub mod backend;
pub mod boxes;
pub mod cache;
pub mod child;
pub mod job;
pub mod keyframes;
pub mod metrics;
pub mod pipeline;
pub mod playlist;
pub mod rendition;
pub mod rules;
pub mod service;
pub mod settings;
pub mod splitter;
