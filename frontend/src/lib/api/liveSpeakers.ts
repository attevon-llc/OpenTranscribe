/**
 * The speaker rows of a file a live session saved, and the rename that records who one of them
 * is: `GET /speakers?file_uuid=` and `PUT /speakers/{uuid}`, the calls the file page itself uses
 * (`$lib/fileDetail/speakerLoader`, `speakerRenameWrite`). It implements the `IdentityWriter`
 * the live identity hand-off asks for, so the policy in `$lib/live/applyIdentities` never sees
 * axios.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';
import type { IdentityWriter } from '$lib/live/applyIdentities';

type Schemas = components['schemas'];

export const liveIdentityWriter: IdentityWriter = {
  async listSpeakers(fileUuid) {
    const response = await axiosInstance.get<Pick<Schemas['Speaker'], 'uuid' | 'name'>[]>(
      '/speakers',
      { params: { file_uuid: fileUuid } }
    );
    return response.data.map(({ uuid, name }) => ({ uuid, name }));
  },

  async nameSpeaker(speakerUuid, displayName) {
    const body: Schemas['SpeakerUpdate'] = { display_name: displayName };
    await axiosInstance.put(`/speakers/${speakerUuid}`, body);
  },
};
