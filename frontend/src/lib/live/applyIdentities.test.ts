import { describe, expect, it, vi } from 'vitest';
import {
  applyPendingIdentities,
  draftSpeakerLabel,
  type IdentityWriter,
} from '$lib/live/applyIdentities';
import { PROFILE, OTHER_PROFILE } from '$testMocks/liveFrames';

const names = new Map([
  [PROFILE, 'Ada Lovelace'],
  [OTHER_PROFILE, 'Grace Hopper'],
]);

function writer(speakers: { uuid: string; name: string }[]): IdentityWriter & {
  nameSpeaker: ReturnType<typeof vi.fn>;
} {
  return {
    listSpeakers: vi.fn(async () => speakers),
    nameSpeaker: vi.fn(async () => undefined),
  };
}

describe('draftSpeakerLabel', () => {
  it('names a live speaker number the way the draft does', () => {
    expect(draftSpeakerLabel(0)).toBe('SPEAKER_00');
    expect(draftSpeakerLabel(3)).toBe('SPEAKER_03');
    expect(draftSpeakerLabel(12)).toBe('SPEAKER_12');
  });
});

describe('applyPendingIdentities', () => {
  it('writes the confirmed profile name to the speaker row with the matching draft label', async () => {
    const api = writer([
      { uuid: 'u-1', name: 'SPEAKER_01' },
      { uuid: 'u-2', name: 'SPEAKER_02' },
    ]);
    const result = await applyPendingIdentities(
      api,
      'f-1',
      [
        { speaker: 2, profileUuid: PROFILE },
        { speaker: 1, profileUuid: OTHER_PROFILE },
      ],
      names
    );
    expect(api.listSpeakers).toHaveBeenCalledWith('f-1');
    expect(api.nameSpeaker).toHaveBeenCalledWith('u-2', 'Ada Lovelace');
    expect(api.nameSpeaker).toHaveBeenCalledWith('u-1', 'Grace Hopper');
    expect(result.applied).toHaveLength(2);
    expect(result.pending).toEqual([]);
  });

  it('keeps a choice pending while the draft has no row for that speaker yet', async () => {
    const api = writer([{ uuid: 'u-1', name: 'SPEAKER_01' }]);
    const result = await applyPendingIdentities(
      api,
      'f-1',
      [{ speaker: 5, profileUuid: PROFILE }],
      names
    );
    expect(api.nameSpeaker).not.toHaveBeenCalled();
    expect(result.applied).toEqual([]);
    expect(result.pending).toEqual([{ speaker: 5, profileUuid: PROFILE }]);
  });

  it('keeps a choice pending, and reports it, when the write fails', async () => {
    const api = writer([{ uuid: 'u-1', name: 'SPEAKER_01' }]);
    api.nameSpeaker.mockRejectedValueOnce(new Error('boom'));
    const result = await applyPendingIdentities(
      api,
      'f-1',
      [{ speaker: 1, profileUuid: PROFILE }],
      names
    );
    expect(result.failed).toEqual([{ speaker: 1, profileUuid: PROFILE }]);
    expect(result.pending).toEqual([{ speaker: 1, profileUuid: PROFILE }]);
  });

  it('writes nothing for a profile whose name is not known', async () => {
    const api = writer([{ uuid: 'u-1', name: 'SPEAKER_01' }]);
    const result = await applyPendingIdentities(
      api,
      'f-1',
      [{ speaker: 1, profileUuid: 'unknown' }],
      names
    );
    expect(api.nameSpeaker).not.toHaveBeenCalled();
    expect(result.failed).toEqual([{ speaker: 1, profileUuid: 'unknown' }]);
  });

  it('does not list the file speakers when nothing is pending', async () => {
    const api = writer([]);
    const result = await applyPendingIdentities(api, 'f-1', [], names);
    expect(api.listSpeakers).not.toHaveBeenCalled();
    expect(result).toEqual({ applied: [], pending: [], failed: [] });
  });
});
