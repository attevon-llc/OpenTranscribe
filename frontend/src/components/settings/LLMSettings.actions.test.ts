/**
 * What the controls on a saved AI connection do: share it, test it, run the two probes (from
 * the actions menu), make another the default. The panel tracks which check is in flight (every
 * probe item is disabled meanwhile) and a connection someone else shares offers only Set as
 * default and Test now.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor, screen } from '@testing-library/svelte';
import type { UserLLMSettings } from '$lib/api/llmSettings';
import { OPENAI } from '$testMocks/llmCatalog';
import { copy } from '$testMocks/llmStepper';

const api = vi.hoisted(() => ({
  getSupportedProviders: vi.fn(),
  getUserConfigurations: vi.fn(),
  testConfiguration: vi.fn(),
  probeReasoningCapability: vi.fn(),
  probeContextWindow: vi.fn(),
  toggleShare: vi.fn(),
  setActiveConfiguration: vi.fn(),
  updateSettings: vi.fn(),
  testCurrentSettings: vi.fn(),
}));
vi.mock('$lib/api/llmSettings', async () => {
  const actual =
    await vi.importActual<typeof import('$lib/api/llmSettings')>('$lib/api/llmSettings');
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...api } };
});

vi.mock('$lib/axios', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: { ai_summary_enabled: true } }),
    put: vi.fn().mockResolvedValue({ data: { ai_summary_enabled: true } }),
  },
}));

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

vi.mock('$lib/services/llmService', () => ({
  llmService: { getStatus: vi.fn().mockResolvedValue({ available: true }) },
}));

vi.mock('$lib/api/llmTaskAssignments', () => ({
  LLMTaskAssignmentsApi: { list: vi.fn().mockResolvedValue({ assignments: [] }), assign: vi.fn() },
}));

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMSettings from './LLMSettings.svelte';

const MINE = {
  uuid: 'mine',
  name: 'Mine',
  provider: 'openai',
  model_name: 'm',
  is_shared: false,
  test_status: 'success',
  test_message: 'fine',
  last_tested: '2026-01-01T00:00:00Z',
  tasks: [],
  egress: 'remote',
  health: { state: 'never_used' },
} as unknown as UserLLMSettings;
const OTHER = { ...MINE, uuid: 'other', name: 'Other', test_status: 'untested' } as UserLLMSettings;
const THEIRS = {
  ...MINE,
  uuid: 'theirs',
  name: 'Theirs',
  owner_name: 'Dana',
  owner_role: 'admin',
  is_own: false,
} as UserLLMSettings;

beforeEach(() => {
  vi.clearAllMocks();
  api.getSupportedProviders.mockResolvedValue({ providers: [OPENAI] });
  api.getUserConfigurations.mockResolvedValue({
    configurations: [MINE, OTHER],
    shared_configurations: [THEIRS],
    active_configuration_id: 'mine',
    total: 2,
  });
  api.toggleShare.mockResolvedValue(undefined);
  api.setActiveConfiguration.mockResolvedValue(undefined);
  api.updateSettings.mockResolvedValue(undefined);
  api.testCurrentSettings.mockResolvedValue({ success: true, message: 'ok' });
});

async function mount() {
  const view = render(LLMSettings, { props: { isAdmin: false } });
  await waitFor(() => expect(view.container.querySelector('.config-item')).not.toBeNull());
  return view;
}

const item = (c: HTMLElement, i: number) =>
  c.querySelectorAll<HTMLElement>('.config-item')[i] as HTMLElement;

/** Open a card's actions menu and return the item with this test id. */
async function menuItem(card: HTMLElement, testId: string) {
  const trigger = card.querySelector('.menu-trigger') as HTMLElement;
  await fireEvent.click(trigger);
  return document.querySelector(`[data-testid="${testId}"]`) as HTMLButtonElement;
}

const testNow = (c: HTMLElement, i: number) =>
  item(c, i).querySelector('.test-connection-button') as HTMLButtonElement;

describe('listing', () => {
  it('marks the default connection and lists shared ones with their owner and badge', async () => {
    const { container } = await mount();
    expect(container.querySelectorAll('.config-item')).toHaveLength(3);
    expect(item(container, 0).classList.contains('active')).toBe(true);
    expect(item(container, 0)).toHaveTextContent(copy('llm.connections.card.default'));
    expect(item(container, 2).classList.contains('shared')).toBe(true);
    expect(item(container, 2).querySelector('.admin-badge')).not.toBeNull();
    expect(item(container, 2)).toHaveTextContent('Shared by Dana');
    expect(item(container, 2).querySelector('.menu-trigger')).toBeNull();
  });
});

describe('sharing', () => {
  it('flips optimistically and keeps the new state on success', async () => {
    const { container } = await mount();
    await fireEvent.click(item(container, 1).querySelector('[role="switch"]') as HTMLElement);
    await waitFor(() => expect(api.toggleShare).toHaveBeenCalledWith('other', true));
    await waitFor(() => expect(item(container, 1).querySelector('.share-badge')).not.toBeNull());
    expect(toast.success).toHaveBeenCalledWith(copy('settings.llmProvider.shareEnabled'), 3000);
  });

  it('puts the previous state back when the server refuses', async () => {
    api.toggleShare.mockRejectedValueOnce(new Error('nope'));
    const { container } = await mount();
    await fireEvent.click(item(container, 1).querySelector('[role="switch"]') as HTMLElement);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('nope', 5000));
    expect(item(container, 1).querySelector('.share-badge')).toBeNull();
  });
});

describe('probes and tests', () => {
  it('runs the reasoning probe, disabling every probe item while it runs', async () => {
    let finish!: (v: unknown) => void;
    api.probeReasoningCapability.mockReturnValueOnce(new Promise((r) => (finish = r)));
    const { container } = await mount();
    await fireEvent.click(await menuItem(item(container, 0), 'llm-probe-reasoning'));
    // Another card's menu now shows both probe items disabled: one probe at a time.
    const other = await menuItem(item(container, 1), 'llm-probe-reasoning');
    await waitFor(() => expect(other.disabled).toBe(true));
    expect(
      (document.querySelector('[data-testid="llm-probe-context-window"]') as HTMLButtonElement)
        .disabled
    ).toBe(true);
    expect(toast.info).toHaveBeenCalledWith(
      copy('settings.llmProvider.probeReasoningRunning', { name: 'Mine' }),
      6000
    );
    finish({ off_switch: 'works' });
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(expect.stringContaining('Mine: '), 8000)
    );
  });

  it('shows the probe as pending on its own card until the verdict arrives', async () => {
    let finish!: (v: unknown) => void;
    api.probeReasoningCapability.mockReturnValueOnce(new Promise((r) => (finish = r)));
    const { container } = await mount();
    const status = (i: number) =>
      item(container, i).querySelector('[data-testid="llm-probe-reasoning-status"]');
    expect(status(0)).toBeNull();

    await fireEvent.click(await menuItem(item(container, 0), 'llm-probe-reasoning'));
    await waitFor(() => expect(status(0)).not.toBeNull());
    expect(status(0)?.getAttribute('role')).toBe('status');
    expect(status(0)?.textContent).toContain(copy('settings.llmProvider.probeReasoningPending'));
    expect(status(1)).toBeNull();

    finish({ off_switch: 'works' });
    await waitFor(() => expect(status(0)).toBeNull());
    expect(toast.success).toHaveBeenCalledWith(expect.stringContaining('Mine: '), 8000);
  });

  it('runs the context-window probe and warns on a mismatch', async () => {
    api.probeContextWindow.mockResolvedValueOnce({
      status: 'measured',
      relation: 'below',
      context_window: 100,
      configured_max_tokens: 8192,
    });
    const { container } = await mount();
    await fireEvent.click(await menuItem(item(container, 1), 'llm-probe-context-window'));
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining('Other: '), 10000)
    );
    expect(api.probeContextWindow).toHaveBeenCalledWith('other');
  });

  it('tests a saved connection and disables the test buttons while it runs', async () => {
    let finish!: (v: unknown) => void;
    api.testConfiguration.mockReturnValueOnce(new Promise((r) => (finish = r)));
    const { container } = await mount();
    await fireEvent.click(testNow(container, 2));
    await waitFor(() => expect(testNow(container, 0).disabled).toBe(true));
    finish({ success: false, status: 'failed', message: 'refused', reason_code: 'unreachable' });
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        `Theirs: ${copy('llm.connections.reason.unreachable')}`,
        8000
      )
    );
    await waitFor(() => expect(testNow(container, 0).disabled).toBe(false));
  });
});

describe('making another connection the default', () => {
  it('sets it, re-checks the connection and tells the parent', async () => {
    const onSettingsChange = vi.fn();
    const view = render(LLMSettings, { props: { isAdmin: false, onSettingsChange } });
    await waitFor(() => expect(view.container.querySelector('.config-item')).not.toBeNull());
    await fireEvent.click(item(view.container, 1).querySelector('.activate-button') as HTMLElement);
    await waitFor(() => expect(api.setActiveConfiguration).toHaveBeenCalledWith('other'));
    await waitFor(() => expect(api.testCurrentSettings).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalledWith(copy('settings.llmProvider.configActivated'), 5000);
    expect(onSettingsChange).toHaveBeenCalledTimes(1);
  });
});

describe('disabling and enabling a connection', () => {
  it('disables it, says so and re-reads the list', async () => {
    const onSettingsChange = vi.fn();
    const view = render(LLMSettings, { props: { isAdmin: false, onSettingsChange } });
    await waitFor(() => expect(view.container.querySelector('.config-item')).not.toBeNull());
    api.getUserConfigurations.mockClear();
    await fireEvent.click((await menuItem(item(view.container, 1), 'llm-disable')) as HTMLElement);
    await waitFor(() =>
      expect(api.updateSettings).toHaveBeenCalledWith('other', { is_enabled: false })
    );
    await waitFor(() => expect(api.getUserConfigurations).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalledWith(copy('llm.connections.card.disabledToast'), 3000);
    expect(onSettingsChange).toHaveBeenCalledTimes(1);
  });

  it('enables a disabled one', async () => {
    api.getUserConfigurations.mockResolvedValue({
      configurations: [MINE, { ...OTHER, is_enabled: false }],
      shared_configurations: [],
      active_configuration_id: 'mine',
      total: 2,
    });
    const { container } = await mount();
    await fireEvent.click((await menuItem(item(container, 1), 'llm-enable')) as HTMLElement);
    await waitFor(() =>
      expect(api.updateSettings).toHaveBeenCalledWith('other', { is_enabled: true })
    );
    expect(toast.success).toHaveBeenCalledWith(copy('llm.connections.card.enabledToast'), 3000);
  });

  it('shows the translated reason when the server refuses to disable the default', async () => {
    api.updateSettings.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: { code: 'llm_default_connection_cannot_be_disabled', message: 'English text' },
        },
      },
    });
    const { container } = await mount();
    await fireEvent.click((await menuItem(item(container, 1), 'llm-disable')) as HTMLElement);
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        copy('llm.connections.error.defaultCannotBeDisabled'),
        5000
      )
    );
  });
});

describe('loading the list', () => {
  it('shows a failure inline with a retry instead of an empty list', async () => {
    api.getUserConfigurations.mockRejectedValueOnce({
      response: { status: 500, data: { detail: 'database down' } },
    });
    render(LLMSettings, { props: { isAdmin: false } });
    expect(await screen.findByTestId('llm-load-error')).toHaveTextContent('database down');
    expect(screen.queryByText(copy('llm.connections.empty.title'))).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: copy('llm.connections.retry') }));
    await waitFor(() => expect(document.querySelector('.config-item')).not.toBeNull());
    expect(screen.queryByTestId('llm-load-error')).toBeNull();
  });

  it('treats "no configuration yet" as an empty state, not an error', async () => {
    api.getUserConfigurations.mockRejectedValueOnce({ response: { status: 404, data: {} } });
    render(LLMSettings, { props: { isAdmin: false } });
    expect(await screen.findByText(copy('llm.connections.empty.title'))).toBeInTheDocument();
    expect(screen.queryByTestId('llm-load-error')).toBeNull();
  });
});
