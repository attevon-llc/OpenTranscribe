/** Shared data and card lookup for the `AsrTabs.*.test.ts` suites: one Deepgram provider and its saved configurations. */

export const ASR_PROVIDERS = [
  {
    id: 'deepgram',
    provider: 'deepgram',
    display_name: 'Deepgram',
    supports_diarization: true,
    timestamp_granularity: 'word',
    status: 'tested',
    models: [{ id: 'nova-3', display_name: 'nova-3' }],
  },
];

export const asrConfig = (uuid: string, isActive = true) => ({
  id: 1,
  uuid,
  user_id: 1,
  name: `cfg-${uuid}`,
  provider: 'deepgram',
  model_name: 'nova-3',
  is_active: isActive,
  has_api_key: true,
  is_shared: false,
  created_at: '',
  updated_at: '',
});

/** The `.config-card` whose name is `cfg-<uuid>`. */
export const cardOf = (c: HTMLElement, uuid: string) =>
  Array.from(c.querySelectorAll<HTMLElement>('.config-card')).find(
    (el) => el.querySelector('.config-name')?.textContent?.trim() === `cfg-${uuid}`
  )!;
