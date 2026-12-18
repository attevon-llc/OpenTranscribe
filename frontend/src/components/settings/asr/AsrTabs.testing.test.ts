import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const asrApi = vi.hoisted(() => ({
  getProviders: vi.fn(),
  getSettings: vi.fn(),
  getActiveLocalModel: vi.fn(),
  getStatus: vi.fn(),
  testSavedConfig: vi.fn(),
  getProviderDisplayName: (p: string) => p,
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));
vi.mock('$lib/api/transcriptionSettings', () => ({
  getTranscriptionSettings: vi.fn().mockResolvedValue(null),
}));
vi.mock('$stores/toast');
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyWithVarsLocale());

vi.mock('$lib/api/registrySettings', async () =>
  (await import('$testMocks/authSettingsMocks')).emptyRegistrySettingsMock()
);
import AsrTabsHost from './AsrTabsTestHost.svelte';
import { toastStore } from '$stores/toast';

const toast = vi.mocked(toastStore);

const config = (uuid: string) => ({
  id: 1,
  uuid,
  name: `cfg-${uuid}`,
  provider: 'deepgram',
  model_name: 'nova-3',
  is_active: false,
  has_api_key: true,
  is_shared: false,
  created_at: '',
  updated_at: '',
});

beforeEach(() => {
  vi.clearAllMocks();
  asrApi.getProviders.mockResolvedValue({ providers: [] });
  asrApi.getSettings.mockResolvedValue({
    configurations: [config('a'), config('b')],
    shared_configurations: [],
    active_configuration_id: null,
    total: 2,
  });
  asrApi.getActiveLocalModel.mockResolvedValue(null);
  asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full' });
});

const cardOf = (c: HTMLElement, uuid: string) =>
  Array.from(c.querySelectorAll<HTMLElement>('.config-card')).find(
    (el) => el.querySelector('.config-name')?.textContent?.trim() === `cfg-${uuid}`
  )!;
const spinning = (c: HTMLElement, uuid: string) =>
  cardOf(c, uuid).querySelector('.spinner-wrap') !== null;

async function startTest(c: HTMLElement, uuid: string) {
  await fireEvent.click(cardOf(c, uuid).querySelector('.menu-trigger') as HTMLElement);
  await fireEvent.click(
    await waitFor(() => {
      const item = document.querySelector('[data-testid="asr-row-test"]');
      expect(item).not.toBeNull();
      return item as HTMLElement;
    })
  );
}

function finishTest(done: Array<() => void>, index: number): void {
  const finish = done[index];
  if (!finish) throw new Error(`test ${index} was never started`);
  finish();
}

describe('testing two saved configs at once', () => {
  it('keeps the second spinner when the first test finishes', async () => {
    const done: Array<() => void> = [];
    asrApi.testSavedConfig.mockImplementation(
      () => new Promise((resolve) => done.push(() => resolve({ success: true, message: 'ok' })))
    );
    const { container } = render(AsrTabsHost, { props: { isAdmin: false } });
    await waitFor(() => expect(container.querySelectorAll('.config-card').length).toBe(2));

    await startTest(container, 'a');
    await startTest(container, 'b');
    expect(spinning(container, 'a')).toBe(true);
    expect(spinning(container, 'b')).toBe(true);

    finishTest(done, 0);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('cfg-a: ok', 5000));
    expect(spinning(container, 'a')).toBe(false);
    expect(spinning(container, 'b')).toBe(true);

    finishTest(done, 1);
    await waitFor(() => expect(spinning(container, 'b')).toBe(false));
  });
});
