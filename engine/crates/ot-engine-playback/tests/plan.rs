//! Playlist math, the argv of each route and the Jellyfin restart rules (plan section 9,
//! "engine unit").

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use ot_engine_playback::argv::{Encoder, Rendition, Route, job_args};
use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::rules::{Action, decide};

fn plan(duration: f64, seg: u32) -> SegmentPlan {
    SegmentPlan::new(duration, seg).unwrap()
}

#[test]
fn the_last_segment_is_the_remainder() {
    let p = plan(20.5, 6);
    assert_eq!(p.count(), 4);
    assert_eq!(p.length_s(0), Some(6.0));
    assert_eq!(p.length_s(3), Some(2.5));
    assert_eq!(p.length_s(4), None);
    let exact = plan(18.0, 6);
    assert_eq!(exact.count(), 3);
    assert_eq!(exact.length_s(2), Some(6.0));
}

#[test]
fn a_duration_that_cannot_be_segmented_is_refused() {
    for d in [0.0, -1.0, f64::NAN, f64::INFINITY] {
        assert!(SegmentPlan::new(d, 6).is_err(), "{d}");
    }
    assert!(SegmentPlan::new(10.0, 0).is_err());
}

#[test]
fn a_fragment_just_before_a_boundary_opens_the_next_segment() {
    let p = plan(60.0, 6);
    assert_eq!(p.bin_of(0.0), 0);
    assert_eq!(p.bin_of(5.9), 0);
    assert_eq!(p.bin_of(5.9999), 1, "timescale rounding below the boundary");
    assert_eq!(p.bin_of(6.0), 1);
    assert_eq!(p.bin_of(-0.02), 0);
    assert_eq!(p.bin_of(99.0), 9, "clamped to the last segment");
}

#[test]
fn the_playlist_is_a_complete_rfc_8216_vod_playlist() {
    let text = plan(14.25, 6).render();
    let expected = "#EXTM3U\n\
#EXT-X-VERSION:7\n\
#EXT-X-INDEPENDENT-SEGMENTS\n\
#EXT-X-TARGETDURATION:6\n\
#EXT-X-PLAYLIST-TYPE:VOD\n\
#EXT-X-MAP:URI=\"init.mp4\"\n\
#EXTINF:6,\n\
seg/0.m4s\n\
#EXTINF:6,\n\
seg/1.m4s\n\
#EXTINF:2.25,\n\
seg/2.m4s\n\
#EXT-X-ENDLIST\n";
    assert_eq!(text, expected);
}

#[test]
fn the_target_duration_covers_every_rounded_extinf() {
    let p = plan(3601.7, 6);
    let text = p.render();
    assert!(text.contains("#EXT-X-TARGETDURATION:6\n"));
    let max = (0..p.count())
        .filter_map(|n| p.length_s(n))
        .map(f64::round)
        .fold(0.0, f64::max);
    assert!(max <= 6.0);
    assert_eq!(text.matches("#EXTINF:").count(), 601);
    assert_eq!(text.matches("#EXT-X-MAP").count(), 1);
}

fn strings(args: &[std::ffi::OsString]) -> Vec<String> {
    args.iter()
        .map(|s| s.to_string_lossy().into_owned())
        .collect()
}

#[test]
fn the_video_argv_is_the_plan_s() {
    let r = Rendition {
        route: Route::Video,
        audio_stream: 1,
        max_height: 720,
        encoder: Encoder::Cpu,
    };
    let a = job_args(&r, &plan(3600.0, 6), 5, 2);
    assert_eq!(strings(&a.input_options), ["-threads", "2", "-ss", "30"]);
    assert_eq!(
        strings(&a.output_options).join(" "),
        "-map 0:v:0 -map 0:a:1? -sn -dn -map_metadata -1 -map_chapters -1 \
-c:v libx264 -preset veryfast -crf 23 -profile:v high -level:v 4.1 -pix_fmt yuv420p \
-vf scale=-2:'min(720,ih)':flags=bicubic -fps_mode cfr \
-force_key_frames expr:gte(t,n_forced*6) -sc_threshold 0 -threads 2 \
-c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 31 \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
    );
}

#[test]
fn the_audio_argv_has_short_fragments_and_no_video() {
    let r = Rendition {
        route: Route::Audio,
        audio_stream: 0,
        max_height: 720,
        encoder: Encoder::Cpu,
    };
    let a = job_args(&r, &plan(3600.0, 6), 0, 1);
    assert_eq!(strings(&a.input_options), ["-threads", "1"], "no seek at 0");
    assert_eq!(
        strings(&a.output_options).join(" "),
        "-vn -map 0:a:0? -sn -dn -map_metadata -1 -map_chapters -1 -threads 1 \
-c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 1 -frag_duration 80000 \
-f mp4 -movflags +empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
    );
}

#[test]
fn the_restart_rules_are_jellyfin_s() {
    let gap = 4;
    let table = [
        (None, 0, Action::Restart),      // no job
        (None, 7, Action::Restart),      // no job
        (Some(10), 3, Action::Restart),  // behind the job
        (Some(10), 9, Action::Restart),  // behind the job by one
        (Some(10), 10, Action::Wait),    // the one it is filling
        (Some(10), 14, Action::Wait),    // within the gap
        (Some(10), 15, Action::Restart), // past the gap
    ];
    for (next, n, want) in table {
        assert_eq!(decide(next, n, gap), want, "next {next:?}, n {n}");
    }
}

#[test]
fn routes_round_trip_their_wire_names() {
    for r in [Route::Video, Route::Audio] {
        assert_eq!(Route::parse(r.as_str()), Some(r));
    }
    assert_eq!(Route::parse("direct"), None);
}
