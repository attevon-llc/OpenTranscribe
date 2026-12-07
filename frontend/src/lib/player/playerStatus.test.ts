import { describe, it, expect } from 'vitest';
import { playerStatus } from '$lib/player/playerStatus';

describe('playerStatus', () => {
  it('is null when playing the original', () => {
    expect(playerStatus({ transport: 'ready', playbackMode: 'original' })).toBeNull();
    expect(playerStatus({ transport: 'ready', playbackMode: null })).toBeNull();
  });

  it('maps each transport state', () => {
    expect(playerStatus({ transport: 'preparing', playbackMode: 'original' })).toBe('preparing');
    expect(playerStatus({ transport: 'busy', playbackMode: 'original' })).toBe('busy');
    expect(playerStatus({ transport: 'unavailable', playbackMode: null })).toBe('unavailable');
  });

  it('maps the playback modes that need a notice', () => {
    expect(playerStatus({ transport: 'ready', playbackMode: 'audio_only' })).toBe('audioOnly');
    expect(playerStatus({ transport: 'ready', playbackMode: 'transcoded' })).toBe('transcoded');
    expect(playerStatus({ transport: 'ready', playbackMode: 'unavailable' })).toBe('unavailable');
  });

  it('shows no notice for an audio rendition of an audio file', () => {
    expect(playerStatus({ transport: 'ready', playbackMode: 'converted' })).toBeNull();
  });

  it('lets a transport problem win over a mode notice', () => {
    expect(playerStatus({ transport: 'preparing', playbackMode: 'audio_only' })).toBe('preparing');
    expect(playerStatus({ transport: 'busy', playbackMode: 'transcoded' })).toBe('busy');
  });
});
