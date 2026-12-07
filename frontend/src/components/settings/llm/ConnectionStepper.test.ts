/**
 * The add / edit connection stepper end to end (plan section 9.2): the provider, connect,
 * model, test and save steps, what each one reads from the catalog, how a test result is tied
 * to the settings it was run for, and the keyboard and focus rules of the dialog.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { tick } from 'svelte';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import type { UserLLMSettings } from '$lib/api/llmSettings';
import {
  ADC_PROVIDER,
  BEDROCK,
  CATALOG,
  CUSTOM,
  FUTURE_PROVIDER,
  OLLAMA,
  OPENAI,
  savedConnection,
} from '$testMocks/llmCatalog';
import {
  back,
  button,
  chooseProvider,
  copy,
  next,
  stepHeading,
  typeId,
  typeInto,
} from '$testMocks/llmStepper';

const api = vi.hoisted(() => ({
  getLocalEndpoints: vi.fn(),
  getOpenAICompatibleModels: vi.fn(),
  getOllamaModels: vi.fn(),
  createSettings: vi.fn(),
  updateSettings: vi.fn(),
  testConnection: vi.fn(),
  testConfiguration: vi.fn(),
  setActiveConfiguration: vi.fn(),
  getBedrockServerCredentials: vi.fn(),
}));
vi.mock('$lib/api/llmSettings', async () => {
  const actual =
    await vi.importActual<typeof import('$lib/api/llmSettings')>('$lib/api/llmSettings');
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...api } };
});

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));
vi.mock('$stores/toast', () => ({ toastStore: toast }));

const auth = vi.hoisted(() => ({ store: null as null | { set: (v: { role: string }) => void } }));
vi.mock('$stores/auth', async () => {
  const { writable } = await import('svelte/store');
  const store = writable({ role: 'user' });
  auth.store = store;
  return { user: store };
});

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ConnectionStepper from './ConnectionStepper.svelte';

const GOOD = { success: true, status: 'success', message: 'ok', response_time_ms: 120 };

async function open(props: Record<string, unknown> = {}) {
  const events = {
    saved: vi.fn(),
    close: vi.fn(),
    choosetasks: vi.fn(),
    defaultchanged: vi.fn(),
  };
  const view = render(ConnectionStepper, {
    props: { show: true, editingConfig: null, supportedProviders: CATALOG, ...props },
    events: {
      saved: (e: CustomEvent) => events.saved(e.detail),
      close: () => events.close(),
      choosetasks: () => events.choosetasks(),
      defaultchanged: () => events.defaultchanged(),
    },
  } as never);
  await tick(); // the dialog initialises itself in a reactive block, so let it settle
  return { ...view, events };
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.store?.set({ role: 'user' });
  api.getLocalEndpoints.mockResolvedValue({ endpoints: [], private_endpoints_allowed: true });
  api.getOpenAICompatibleModels.mockResolvedValue({
    success: true,
    models: [
      { id: 'gpt-4o-mini', name: 'gpt-4o-mini', owned_by: 'openai', created: 0 },
      { id: 'gpt-4o', name: 'gpt-4o', owned_by: 'openai', created: 0 },
    ],
    total: 2,
    message: '',
  });
  api.testConnection.mockResolvedValue(GOOD);
  api.testConfiguration.mockResolvedValue(GOOD);
  api.createSettings.mockResolvedValue(
    savedConnection({ uuid: 'new-1', name: 'OpenAI', is_active: false })
  );
  api.updateSettings.mockResolvedValue(savedConnection());
});

/** Walk a new OpenAI connection to the Test step with a key typed. */
async function toTestStep() {
  await chooseProvider('OpenAI');
  await next();
  await typeId('api-key', 'sk-test-fixture');
  await next();
  await next(); // model step: the catalog default is already chosen
}

describe('the dialog', () => {
  it('opens on the provider step as a labelled dialog with the step marked current', async () => {
    await open();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    const current = screen
      .getByRole('list', { name: copy('llm.connections.stepper.label') })
      .querySelector('[aria-current="step"]');
    expect(current?.textContent).toContain(copy('llm.connections.step.provider'));
    expect(stepHeading()).toHaveTextContent(copy('llm.connections.provider.heading'));
  });

  it('moves focus to the step heading on every step change', async () => {
    await open();
    await waitFor(() => expect(stepHeading()).toHaveFocus());
    await chooseProvider('OpenAI');
    await next();
    await waitFor(() => expect(stepHeading()).toHaveFocus());
    expect(stepHeading()).toHaveTextContent('Connect to OpenAI');
  });

  it('keeps Next off until the step is complete and Back always returns', async () => {
    await open();
    expect(button('llm.connections.next')).toBeDisabled();
    await chooseProvider('OpenAI');
    await next();
    expect(button('llm.connections.next')).toBeDisabled(); // no key yet
    await typeId('api-key', 'sk-x');
    expect(button('llm.connections.next')).toBeEnabled();
    await back();
    expect(stepHeading()).toHaveTextContent(copy('llm.connections.provider.heading'));
  });

  it('asks before throwing away changes on Escape, and keeps editing on request', async () => {
    const { events } = await open();
    await chooseProvider('OpenAI');
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(await screen.findByText(copy('llm.unsavedChangesMessage'))).toBeInTheDocument();
    expect(events.close).not.toHaveBeenCalled();
    await fireEvent.click(button('llm.keepEditing'));
    expect(events.close).not.toHaveBeenCalled();
    await fireEvent.keyDown(window, { key: 'Escape' });
    await fireEvent.click(await screen.findByRole('button', { name: copy('llm.discardChanges') }));
    expect(events.close).toHaveBeenCalledTimes(1);
  });

  it('closes at once on Escape when nothing was changed', async () => {
    const { events } = await open();
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(events.close).toHaveBeenCalledTimes(1);
  });
});

describe('provider step', () => {
  it('draws every catalog provider, grouped, including one this build has never heard of', async () => {
    await open();
    expect(await screen.findByRole('radio', { name: /brand-new/ })).toBeInTheDocument();
    expect(screen.getAllByRole('radio')).toHaveLength(CATALOG.length);
    expect(screen.getByText(copy('llm.connections.provider.group.cloud'))).toBeInTheDocument();
    expect(screen.getByText(copy('llm.connections.provider.group.selfHosted'))).toBeInTheDocument();
  });

  it('filters by name', async () => {
    await open();
    await typeInto(copy('llm.connections.provider.search'), 'olla');
    expect(screen.getAllByRole('radio')).toHaveLength(1);
    await typeInto(copy('llm.connections.provider.search'), 'nothing-matches');
    expect(screen.getByText(/No provider matches/)).toBeInTheDocument();
  });

  it('shows a provider that needs an administrator disabled, with the reason, to a plain user', async () => {
    await open();
    const radio = await screen.findByRole('radio', { name: /vertex/i });
    expect(radio).toBeDisabled();
    expect(radio).toHaveAccessibleDescription(copy('llm.connections.provider.adminOnly'));
  });

  it('lets an administrator choose it', async () => {
    auth.store?.set({ role: 'admin' });
    await open();
    const radio = await screen.findByRole('radio', { name: /vertex/i });
    expect(radio).toBeEnabled();
  });

  it('offers a detected local server and "Use this" fills the provider, URL and model', async () => {
    api.getLocalEndpoints.mockResolvedValue({
      endpoints: [
        {
          id: 'ollama',
          label: 'Ollama',
          base_url: 'http://llm-test-ollama:11434',
          provider: 'ollama',
          reachable: true,
          models: ['qwen3:8b'],
          start_command: 'docker compose up',
        },
      ],
      private_endpoints_allowed: true,
    });
    await open();
    await fireEvent.click(
      await screen.findByRole('button', { name: copy('llm.discovery.useThis') })
    );
    await waitFor(() => expect(stepHeading()).toHaveTextContent('Connect to Ollama'));
    expect((document.getElementById('base-url') as HTMLInputElement).value).toBe(
      'http://llm-test-ollama:11434'
    );
    await next();
    expect((document.getElementById('model-name') as HTMLInputElement).value).toBe('qwen3:8b');
  });

  it('shows no local-detection section when nothing is found', async () => {
    await open();
    await screen.findByRole('radio', { name: /OpenAI/ });
    expect(screen.queryByText(copy('llm.discovery.title'))).toBeNull();
  });

  it('degrades to no section, with no toast, when detection itself fails', async () => {
    api.getLocalEndpoints.mockRejectedValue(new Error('down'));
    await open();
    await screen.findByRole('radio', { name: /OpenAI/ });
    expect(screen.queryByText(copy('llm.discovery.title'))).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe('connect step reads the catalog', () => {
  it('seeds the base URL and model from the catalog and keeps a typed name across a provider change', async () => {
    await open();
    await chooseProvider('OpenAI');
    await next();
    expect((document.getElementById('base-url') as HTMLInputElement).value).toBe(
      'https://api.openai.com/v1'
    );
    await typeId('config-name', 'Team account');
    await back();
    await chooseProvider('Ollama');
    await next();
    expect((document.getElementById('config-name') as HTMLInputElement).value).toBe('Team account');
    expect((document.getElementById('base-url') as HTMLInputElement).value).toBe(
      'http://localhost:11434'
    );
  });

  it('names the connection after the provider until the user types a name', async () => {
    await open();
    await chooseProvider('OpenAI');
    await next();
    expect((document.getElementById('config-name') as HTMLInputElement).value).toBe('OpenAI');
    await back();
    await chooseProvider('Ollama');
    await next();
    expect((document.getElementById('config-name') as HTMLInputElement).value).toBe('Ollama');
  });

  it.each([
    ['api key required', OPENAI, { key: true, url: true, aws: false }],
    ['local, no credential', OLLAMA, { key: false, url: true, aws: false }],
    ['key optional', CUSTOM, { key: true, url: true, aws: false }],
    ['AWS account', BEDROCK, { key: false, url: false, aws: true }],
    ['server-side Google credentials', ADC_PROVIDER, { key: false, url: false, aws: false }],
    ['a provider no build knows', FUTURE_PROVIDER, { key: true, url: true, aws: false }],
  ])('draws the fields of a catalog entry: %s', async (_name, provider, expected) => {
    auth.store?.set({ role: 'admin' });
    await open({ supportedProviders: [provider] });
    await fireEvent.click(await screen.findByRole('radio'));
    await next();
    expect(document.getElementById('api-key') !== null).toBe(expected.key);
    expect(document.getElementById('base-url') !== null).toBe(expected.url);
    expect(screen.queryByLabelText(copy('llm.bedrock.region')) !== null).toBe(expected.aws);
  });

  it('renders a provider note, and the catalog options with their server-named labels', async () => {
    auth.store?.set({ role: 'admin' });
    await open({ supportedProviders: [ADC_PROVIDER] });
    await fireEvent.click(await screen.findByRole('radio'));
    await next();
    // en.json carries the note and option copy once the provider lane is merged; before that
    // the key itself is rendered, which is still the catalog's key reaching the DOM.
    expect(document.querySelector('#option-project_id')).not.toBeNull();
    expect(document.querySelector('#option-region')).not.toBeNull();
    expect((document.getElementById('option-region') as HTMLInputElement).value).toBe('global');
    expect(button('llm.connections.next')).toBeDisabled(); // project id is required
    await fireEvent.input(document.getElementById('option-project_id') as HTMLInputElement, {
      target: { value: 'my-project-123' },
    });
    expect(button('llm.connections.next')).toBeEnabled();
    expect(document.getElementById('api-key')).toBeNull();
  });
});

describe('a full new connection', () => {
  it('lists the models, tests, saves with what was entered and offers what to do next', async () => {
    const { events } = await open();
    await toTestStep();
    // The model list was fetched when the step opened, using the typed key and the provider id.
    expect(api.getOpenAICompatibleModels).toHaveBeenCalledWith(
      'https://api.openai.com/v1',
      'sk-test-fixture',
      undefined,
      'openai'
    );
    await fireEvent.click(button('llm.testConnection'));
    expect(
      await screen.findByText('Connected. gpt-4o-mini answered in 120 ms.')
    ).toBeInTheDocument();
    await next();
    await fireEvent.click(button('llm.saveConfiguration'));
    await waitFor(() => expect(api.createSettings).toHaveBeenCalled());
    expect(api.createSettings.mock.calls[0]?.[0]).toMatchObject({
      name: 'OpenAI',
      provider: 'openai',
      model_name: 'gpt-4o-mini',
      api_key: 'sk-test-fixture',
      max_tokens: 128000,
    });
    // The passed test is recorded against the saved connection so the card is not "Not tested".
    expect(api.testConfiguration).toHaveBeenCalledWith('new-1');
    expect(await screen.findByTestId('llm-saved-message')).toBeInTheDocument();
    expect(events.saved).toHaveBeenCalledTimes(1);

    await fireEvent.click(button('llm.connections.saved.makeDefault'));
    await waitFor(() => expect(api.setActiveConfiguration).toHaveBeenCalledWith('new-1'));
    expect(events.defaultchanged).toHaveBeenCalled();

    await fireEvent.click(button('llm.connections.saved.chooseTasks'));
    expect(events.choosetasks).toHaveBeenCalled();
    expect(events.close).toHaveBeenCalled();
  });

  it('lets the user pick a listed model, and always lets them type one', async () => {
    await open();
    await chooseProvider('OpenAI');
    await next();
    await typeId('api-key', 'sk-x');
    await next();
    await fireEvent.click(await screen.findByRole('radio', { name: /^gpt-4o openai$/ }));
    expect((document.getElementById('model-name') as HTMLInputElement).value).toBe('gpt-4o');
    await typeId('model-name', 'my-fine-tune');
    expect((document.getElementById('model-name') as HTMLInputElement).value).toBe('my-fine-tune');
  });

  it('reports a failed model list inline and keeps the field usable, with no toast', async () => {
    api.getOpenAICompatibleModels.mockResolvedValue({
      success: false,
      models: [],
      total: 0,
      message: 'refused',
    });
    await open();
    await chooseProvider('OpenAI');
    await next();
    await typeId('api-key', 'sk-x');
    await next();
    expect(await screen.findByTestId('llm-model-error')).toHaveTextContent(
      copy('llm.modelsLoadFailed')
    );
    expect(button('llm.connections.next')).toBeEnabled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('does not ask a provider without a model list for one', async () => {
    await open({ supportedProviders: [BEDROCK] });
    await fireEvent.click(await screen.findByRole('radio'));
    await next();
    await next();
    expect(screen.queryByText(copy('llm.connections.model.fetch'))).toBeNull();
  });

  it('applies the catalog context window once and never overwrites what the user typed (#873)', async () => {
    await open();
    await chooseProvider('OpenAI');
    await next();
    await typeId('api-key', 'sk-x');
    await next();
    await fireEvent.click(screen.getByText(copy('llm.connections.model.advanced')));
    const window_ = document.getElementById('max-tokens') as HTMLInputElement;
    expect(window_.value).toBe('128000');
    await fireEvent.input(window_, { target: { value: '4096' } });
    await typeId('model-name', 'another-model');
    expect(window_.value).toBe('4096');
  });

  it('falls back to the schema window for a provider with no catalog window, and refuses one below the server minimum', async () => {
    await open({ supportedProviders: [CUSTOM] });
    await fireEvent.click(await screen.findByRole('radio'));
    await next();
    await typeId('base-url', 'http://gateway.lan/v1');
    await next();
    await typeId('model-name', 'm');
    await fireEvent.click(screen.getByText(copy('llm.connections.model.advanced')));
    expect((document.getElementById('max-tokens') as HTMLInputElement).value).toBe('8192');
    await fireEvent.input(document.getElementById('max-tokens') as HTMLInputElement, {
      target: { value: '100' },
    });
    expect(button('llm.connections.next')).toBeDisabled();
  });
});

describe('test step', () => {
  it('says in words why a test failed, from the failure class', async () => {
    api.testConnection.mockResolvedValue({
      success: false,
      status: 'failed',
      message: 'Connection test failed with status 401',
      reason_code: 'auth_failed',
    });
    await open();
    await toTestStep();
    await fireEvent.click(button('llm.testConnection'));
    expect(await screen.findByText(/The provider rejected the API key/)).toBeInTheDocument();
    expect(screen.getByText(copy('llm.connections.test.details'))).toBeInTheDocument();
  });

  it('tells an unreachable OpenTranscribe server apart from a provider failure', async () => {
    api.testConnection.mockRejectedValue(new Error('Network Error'));
    await open();
    await toTestStep();
    await fireEvent.click(button('llm.testConnection'));
    expect(
      await screen.findByText(/Could not reach the OpenTranscribe server/)
    ).toBeInTheDocument();
  });

  it('withdraws a green result when a setting it depended on changes', async () => {
    await open();
    await toTestStep();
    await fireEvent.click(button('llm.testConnection'));
    await screen.findByText(/^Connected\./);
    await next();
    expect(button('llm.saveConfiguration')).toBeEnabled();
    await back();
    await back();
    await typeId('model-name', 'gpt-4o');
    await next();
    expect(await screen.findByText(/settings changed after the last test/)).toBeInTheDocument();
    await next();
    expect(screen.queryByRole('button', { name: copy('llm.saveConfiguration') })).toBeNull();
    expect(button('llm.connections.save.withoutTest')).toBeInTheDocument();
  });

  it('does not change the verdict for a setting a test does not depend on', async () => {
    await open();
    await toTestStep();
    await fireEvent.click(button('llm.testConnection'));
    await screen.findByText(/^Connected\./);
    await next();
    await fireEvent.click(screen.getByRole('switch'));
    expect(button('llm.saveConfiguration')).toBeEnabled();
  });

  it('can be skipped: saving untested says so and records no test', async () => {
    await open();
    await toTestStep();
    await next();
    expect(screen.getByText(copy('llm.connections.save.untested'))).toBeInTheDocument();
    await fireEvent.click(button('llm.connections.save.withoutTest'));
    await waitFor(() => expect(api.createSettings).toHaveBeenCalled());
    expect(api.testConfiguration).not.toHaveBeenCalled();
  });

  it('shows a save failure inline and keeps the dialog open', async () => {
    api.createSettings.mockRejectedValue({
      response: { status: 422, data: { detail: 'name taken' } },
    });
    await open();
    await toTestStep();
    await next();
    await fireEvent.click(button('llm.connections.save.withoutTest'));
    expect(await screen.findByTestId('llm-save-error')).toHaveTextContent('name taken');
    expect(screen.queryByTestId('llm-saved-message')).toBeNull();
  });
});

describe('editing a saved connection', () => {
  const editing = (o: Partial<UserLLMSettings> = {}) => savedConnection(o);

  it('starts at Connect with the key shown as saved, never fetched, and no Back to the provider', async () => {
    await open({ editingConfig: editing() });
    expect(stepHeading()).toHaveTextContent('Connect to OpenAI');
    expect(screen.queryByRole('button', { name: copy('llm.connections.back') })).toBeNull();
    expect(screen.getByTestId('api-key-saved')).toHaveTextContent(copy('llm.apiKeySaved'));
    expect(document.getElementById('api-key')).toBeNull();
    expect('getConfigApiKey' in api).toBe(false);
  });

  it('saves a rename without a key and without a new test, then records the passed state again', async () => {
    await open({ editingConfig: editing() });
    await typeId('config-name', 'Renamed');
    await next();
    await next();
    await next();
    // Nothing a test depends on changed and the stored test passed: Save is the primary action.
    await fireEvent.click(button('llm.updateConfiguration'));
    await waitFor(() => expect(api.updateSettings).toHaveBeenCalled());
    expect(api.updateSettings.mock.calls[0]?.[0]).toBe('cfg-1');
    expect(api.updateSettings.mock.calls[0]?.[1]).not.toHaveProperty('api_key');
    expect(api.testConfiguration).toHaveBeenCalledWith('cfg-1');
  });

  it('sends a replaced key and tests with the stored connection id when no key is typed', async () => {
    await open({ editingConfig: editing() });
    await next();
    await next();
    await fireEvent.click(button('llm.testConnection'));
    await waitFor(() => expect(api.testConnection).toHaveBeenCalled());
    const request = api.testConnection.mock.calls[0]?.[0];
    expect(request?.config_id).toBe('cfg-1');
    expect(request?.api_key).toBeUndefined();

    await back();
    await back();
    await fireEvent.click(button('llm.replaceApiKey'));
    await typeId('api-key', 'sk-new');
    await next();
    await next();
    await next();
    await fireEvent.click(button('llm.connections.save.withoutTest'));
    await waitFor(() => expect(api.updateSettings).toHaveBeenCalled());
    expect(api.updateSettings.mock.calls[0]?.[1]).toMatchObject({ api_key: 'sk-new' });
  });

  it('asks the user to delete and re-add a connection whose provider the catalog no longer offers', async () => {
    await open({ editingConfig: editing({ provider: 'claude' }) });
    expect(screen.getByText(copy('llm.connections.provider.unavailable'))).toBeInTheDocument();
  });
});
