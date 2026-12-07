/**
 * The one place the playback plan's transport and mode names (`v080_media_playback_plan.md`
 * section 8) become the overlay's states (`v080_live_and_media_ux_plan.md` section 5.7).
 * The playback plan owns the names; if they change, change them here only.
 */

/** Where the stream is: the session is being prepared, ready, refused (busy) or gone. */
export type PlayerTransport = 'preparing' | 'ready' | 'busy' | 'unavailable';

/** `PlaybackMode` of the playback plan. */
export type PlayerPlaybackMode =
  | 'original'
  | 'transcoded'
  | 'converted'
  | 'audio_only'
  | 'unavailable';

export type PlayerStatus = 'preparing' | 'busy' | 'unavailable' | 'audioOnly' | 'transcoded';

export interface PlayerStatusInput {
  transport: PlayerTransport;
  playbackMode: PlayerPlaybackMode | null;
}

const BY_TRANSPORT: Partial<Record<PlayerTransport, PlayerStatus>> = {
  unavailable: 'unavailable',
  busy: 'busy',
  preparing: 'preparing',
};

// `converted` is an audio file's audio rendition: the user hears what they asked for.
const BY_MODE: Partial<Record<PlayerPlaybackMode, PlayerStatus>> = {
  unavailable: 'unavailable',
  audio_only: 'audioOnly',
  transcoded: 'transcoded',
};

/** What the overlay shows; null leaves the media area clear. A transport problem outranks a mode notice. */
export function playerStatus({ transport, playbackMode }: PlayerStatusInput): PlayerStatus | null {
  return BY_TRANSPORT[transport] ?? (playbackMode ? BY_MODE[playbackMode] : undefined) ?? null;
}
