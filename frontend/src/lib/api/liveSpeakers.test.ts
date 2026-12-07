import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/axios', () => ({ default: { get: vi.fn(), put: vi.fn() } }));

import axiosInstance from '$lib/axios';
import { liveIdentityWriter } from '$lib/api/liveSpeakers';

const get = vi.mocked(axiosInstance.get);
const put = vi.mocked(axiosInstance.put);

beforeEach(() => vi.clearAllMocks());

describe('liveIdentityWriter', () => {
  it('lists the speaker rows of the file, keeping only the uuid and the diarizer label', async () => {
    get.mockResolvedValue({
      data: [{ uuid: 'u-1', name: 'SPEAKER_01', display_name: null, verified: false }],
    } as never);
    expect(await liveIdentityWriter.listSpeakers('f-1')).toEqual([
      { uuid: 'u-1', name: 'SPEAKER_01' },
    ]);
    expect(get).toHaveBeenCalledWith('/speakers', { params: { file_uuid: 'f-1' } });
  });

  it('renames through PUT /speakers/{uuid} with display_name only, never the diarizer label', async () => {
    put.mockResolvedValue({ data: {} } as never);
    await liveIdentityWriter.nameSpeaker('u-1', 'Ada Lovelace');
    expect(put).toHaveBeenCalledWith('/speakers/u-1', { display_name: 'Ada Lovelace' });
  });

  it('lets a refused write reach the caller', async () => {
    put.mockRejectedValue(new Error('403'));
    await expect(liveIdentityWriter.nameSpeaker('u-1', 'Ada')).rejects.toThrow('403');
  });
});
