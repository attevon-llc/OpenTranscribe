/**
 * Shared steps for the connection-stepper tests: the English copy by key, and the few moves
 * every flow makes (choose a provider, press Next, read the focused heading). The module mocks
 * (`$stores/app/locale`, `$stores/auth/auth`, `$lib/api/llmSettings`) stay in each test file: `vi.mock`
 * is hoisted and must be written there.
 */
import { expect, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { writable } from 'svelte/store';
import en from '$lib/i18n/locales/en.json';

const english = en as Record<string, string>;

/** The English string for `key`, with `{{var}}` filled in. */
export function copy(key: string, vars: Record<string, string | number> = {}): string {
  const text = english[key];
  if (text === undefined) throw new Error(`no English copy for ${key}`);
  return Object.entries(vars).reduce(
    (s, [name, value]) => s.replace(`{{${name}}}`, String(value)),
    text
  );
}

export const button = (key: string, vars?: Record<string, string | number>) =>
  screen.getByRole('button', { name: copy(key, vars) });

export async function next() {
  const go = button('llm.connections.next');
  await waitFor(() => expect(go).toBeEnabled());
  await fireEvent.click(go);
}

export async function back() {
  await fireEvent.click(button('llm.connections.back'));
}

/** Choose a provider card in step 1 (a radio named for the provider). */
export async function chooseProvider(displayName: string) {
  await fireEvent.click(await screen.findByRole('radio', { name: new RegExp(displayName) }));
}

export const stepHeading = () => screen.getByTestId('llm-step-heading');

export async function typeInto(label: string, value: string) {
  await fireEvent.input(screen.getByLabelText(new RegExp(label)), { target: { value } });
}

/** Type into the control with this id (labels repeat in aria-labels and hints). */
export async function typeId(id: string, value: string) {
  const el = document.getElementById(id);
  if (!el) throw new Error(`no control #${id}`);
  await fireEvent.input(el, { target: { value } });
}

/** Spies for the `LLMSettingsApi` methods the stepper and the probe helpers call. */
export const llmApi = {
  getLocalEndpoints: vi.fn(),
  getOpenAICompatibleModels: vi.fn(),
  getOllamaModels: vi.fn(),
  createSettings: vi.fn(),
  updateSettings: vi.fn(),
  testConnection: vi.fn(),
  testConfiguration: vi.fn(),
  setActiveConfiguration: vi.fn(),
  getBedrockServerCredentials: vi.fn(),
  probeReasoningCapability: vi.fn(),
  probeContextWindow: vi.fn(),
};

/**
 * Factory body for `vi.mock('$lib/api/llmSettings', ...)`: the real module with the listed
 * `LLMSettingsApi` methods replaced. `vi.mock` stays hoisted in the test file:
 * `vi.mock('$lib/api/llmSettings', async () => (await import('$testMocks/llmStepper')).llmSettingsApiMock())`;
 * the spies are `llmApi`.
 */
export async function llmSettingsApiMock() {
  const actual =
    await vi.importActual<typeof import('$lib/api/llmSettings')>('$lib/api/llmSettings');
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...llmApi } };
}

/**
 * The toast spies and the signed-in user shared with the mocked `$stores/app/toast` and
 * `$stores/auth/auth` modules (`vi.mock('$stores/app/toast', async () => (await import('$testMocks/llmStepper')).toastModule())`,
 * likewise `authModule()`). Set the role
 * with `authUser.set({ role: 'admin' })`.
 */
export const toastModule = () => ({ toastStore: toast });
export const authModule = () => ({ user: authUser });
export const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
export const authUser = writable({ role: 'user' });
