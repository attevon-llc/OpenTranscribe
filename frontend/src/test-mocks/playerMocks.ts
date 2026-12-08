/**
 * Factories for the player module mocks the HLS suites share (`VideoPlayer.hls.test.ts`,
 * `fileDetail/FilePlayer.hls.test.ts`). `vi.mock` is hoisted and must stay in each test file;
 * the factory bodies live here:
 * `vi.mock('$lib/player/videojsPlayer', async () => (await import('$testMocks/playerMocks')).fakeVideojsPlayerModule())`.
 */
import { vi, type Mock } from 'vitest';
import { createFakePlayer } from '$lib/player/fakePlayer';
import type { HlsAttachOptions } from '$lib/player/hlsSource';

/** `$lib/player/videojsPlayer` backed by the fake player (full variant, audio for `<audio>`). */
export const fakeVideojsPlayerModule = () => ({
  createVideojsPlayer: (media: HTMLMediaElement) =>
    createFakePlayer(media, { variant: 'full', audio: media.tagName === 'AUDIO' }),
});

/** One `attachHls` call as the recording mock saw it. */
export interface HlsAttachment {
  media: HTMLMediaElement;
  url: string;
  options: HlsAttachOptions;
  destroy: Mock;
}

/**
 * `$lib/player/hlsSource` whose `attachHls` records every call into `attachments` (a
 * `vi.hoisted` array the test owns and empties in `beforeEach`).
 */
export const recordingHlsSourceModule = (attachments: HlsAttachment[]) => ({
  attachHls: (media: HTMLMediaElement, url: string, options: HlsAttachOptions) => {
    const attachment: HlsAttachment = { media, url, options, destroy: vi.fn() };
    attachments.push(attachment);
    return attachment;
  },
});

/**
 * `$lib/player/hlsRelease` recording the playlist URL of every released session into `released`
 * (a `vi.hoisted` array), so a player test neither reaches the network nor misses the release.
 */
export const recordingHlsReleaseModule = (released: string[]) => ({
  releaseHlsSession: (playlistUrl: string) => {
    released.push(playlistUrl);
  },
});
