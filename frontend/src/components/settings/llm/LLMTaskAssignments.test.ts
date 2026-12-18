import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { savedConnection } from '$testMocks/llmCatalog';
import { copy } from '$testMocks/llmStepper';

const api = vi.hoisted(() => ({ list: vi.fn(), assign: vi.fn() }));
vi.mock('$lib/api/llmTaskAssignments', () => ({ LLMTaskAssignmentsApi: api }));
const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMTaskAssignments from './LLMTaskAssignments.svelte';

const CLOUD = savedConnection({ uuid: 'cloud', name: 'Cloud GPT', egress: 'remote' });
const HOME = savedConnection({
  uuid: 'home',
  name: 'Home vLLM',
  provider: 'vllm',
  model_name: 'qwen',
  egress: 'local',
  is_active: false,
});

const row = (task: string, over: Record<string, unknown> = {}) => ({
  task,
  llm_config_uuid: null,
  effective_config_uuid: 'cloud',
  effective_egress: 'remote',
  effective_status: 'ok',
  ...over,
});
const ALL = (over: Record<string, Record<string, unknown>> = {}) => ({
  assignments: ['summary', 'chat', 'speaker_suggestions', 'topics', 'redaction_detection'].map(
    (t) => row(t, over[t])
  ),
});

function mount(props: Record<string, unknown> = {}) {
  const changed = vi.fn();
  const view = render(LLMTaskAssignments, {
    props: { connections: [CLOUD, HOME], defaultId: 'cloud', ...props },
    events: { changed: () => changed() },
  } as never);
  return { ...view, changed };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.list.mockResolvedValue(ALL());
});

const selectOf = (task: string) => document.getElementById(`llm-task-${task}`) as HTMLSelectElement;

describe('LLMTaskAssignments', () => {
  it('draws one row per task with the default first and every usable connection', async () => {
    mount();
    await screen.findByLabelText('Summaries');
    const options = Array.from(selectOf('chat').options).map((o) => o.textContent?.trim());
    expect(options).toEqual([
      'Default (Cloud GPT)',
      'Cloud GPT (OpenAI · gpt-4o-mini)',
      'Home vLLM (vLLM · qwen)',
    ]);
    expect(document.querySelectorAll('[data-testid^="llm-task-row-"]')).toHaveLength(5);
  });

  it('offers detection of personal data only connections on the own network, and says why', async () => {
    mount();
    await screen.findByLabelText('Summaries');
    const names = Array.from(selectOf('redaction_detection').options).map(
      (o) => o.textContent ?? ''
    );
    expect(names.some((n) => n.includes('Home vLLM'))).toBe(true);
    expect(names.some((n) => n.includes('Cloud GPT ('))).toBe(false);
    expect(screen.getByText(copy('llm.connections.tasks.localOnly'))).toBeInTheDocument();
  });

  it('says suggestions are never applied automatically', async () => {
    mount();
    await screen.findByLabelText('Summaries');
    expect(screen.getByText(copy('llm.connections.tasks.speakerNote'))).toBeInTheDocument();
  });

  it('saves a choice through the API and tells the panel that owns the list', async () => {
    api.assign.mockResolvedValue(
      row('chat', {
        llm_config_uuid: 'home',
        effective_config_uuid: 'home',
        effective_egress: 'local',
      })
    );
    const { changed } = mount();
    await screen.findByLabelText('Summaries');
    await fireEvent.change(selectOf('chat'), { target: { value: 'home' } });
    await waitFor(() => expect(api.assign).toHaveBeenCalledWith('chat', 'home'));
    expect(changed).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('llm-task-row-chat')).toHaveTextContent('Using: Home vLLM');
  });

  it('clears an assignment by choosing the default again', async () => {
    api.list.mockResolvedValue(
      ALL({
        chat: { llm_config_uuid: 'home', effective_config_uuid: 'home', effective_egress: 'local' },
      })
    );
    api.assign.mockResolvedValue(row('chat'));
    mount();
    await screen.findByLabelText('Summaries');
    expect(selectOf('chat').value).toBe('home');
    await fireEvent.change(selectOf('chat'), { target: { value: '' } });
    await waitFor(() => expect(api.assign).toHaveBeenCalledWith('chat', null));
  });

  it('shows the server refusing a choice, reloads and keeps what the server holds', async () => {
    api.assign.mockRejectedValue({ response: { status: 422, data: { detail: 'refused' } } });
    mount();
    await screen.findByLabelText('Summaries');
    await fireEvent.change(selectOf('redaction_detection'), { target: { value: 'cloud' } });
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
  });

  it('warns on a row whose connection cannot be used and on a task with none', async () => {
    api.list.mockResolvedValue(
      ALL({
        topics: {
          effective_status: 'unusable',
          effective_config_uuid: null,
          effective_egress: null,
        },
        summary: { effective_status: 'none', effective_config_uuid: null, effective_egress: null },
      })
    );
    mount();
    await screen.findByLabelText('Summaries');
    expect(screen.getByTestId('llm-task-row-topics')).toHaveTextContent(
      copy('llm.connections.tasks.unusable')
    );
    expect(screen.getByTestId('llm-task-row-summary')).toHaveTextContent(
      copy('llm.connections.tasks.none')
    );
  });

  it('shows the health of a failing connection on its task row', async () => {
    const failing = savedConnection({
      uuid: 'cloud',
      name: 'Cloud GPT',
      health: {
        state: 'error',
        last_error_code: 'auth_failed',
        last_error_at: '2026-01-02T03:04:05Z',
      },
    });
    mount({ connections: [failing, HOME] });
    await screen.findByLabelText('Summaries');
    expect(screen.getByTestId('llm-task-row-chat')).toHaveTextContent('Failing');
  });

  it('warns when detection resolves to a cloud default and so is skipped', async () => {
    mount();
    await screen.findByLabelText('Summaries');
    expect(screen.getByTestId('llm-task-row-redaction_detection')).toHaveTextContent(
      copy('llm.connections.tasks.redactionRemote')
    );
  });

  it('shows a retry when the assignments cannot be loaded', async () => {
    api.list.mockRejectedValueOnce(new Error('down'));
    mount();
    await fireEvent.click(
      await screen.findByRole('button', { name: copy('llm.connections.retry') })
    );
    await screen.findByLabelText('Summaries');
  });

  it("keeps a task's stored choice visible when that connection is disabled, and says the default is used", async () => {
    const off = savedConnection({
      uuid: 'off',
      name: 'Paused',
      is_active: false,
      is_enabled: false,
    });
    api.list.mockResolvedValue(ALL({ chat: { llm_config_uuid: 'off' } }));
    mount({ connections: [CLOUD, HOME, off] });
    await screen.findByLabelText('Summaries');
    const chat = Array.from(selectOf('chat').options).map((o) => o.textContent?.trim());
    expect(chat.some((n) => n?.startsWith('Paused'))).toBe(true);
    expect(selectOf('chat').value).toBe('off');
    expect(screen.getByTestId('llm-task-chat-assigned-off')).toHaveTextContent(
      copy('llm.connections.tasks.assignedOff')
    );
  });

  it('does not offer a disabled connection to a task that has not chosen it', async () => {
    const off = savedConnection({
      uuid: 'off',
      name: 'Paused',
      is_active: false,
      is_enabled: false,
    });
    mount({ connections: [CLOUD, HOME, off] });
    await screen.findByLabelText('Summaries');
    const topics = Array.from(selectOf('topics').options).map((o) => o.textContent?.trim());
    expect(topics.some((n) => n?.startsWith('Paused'))).toBe(false);
    expect(screen.queryByTestId('llm-task-topics-assigned-off')).toBeNull();
  });
});
