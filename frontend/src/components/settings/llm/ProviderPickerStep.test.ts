/**
 * Step 1 on its own: the picker is drawn from the catalog and offers the local servers found on
 * this network (issue #644) as a disclosure, expanded only when one is reachable.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import type { LocalEndpointStatus } from '$lib/api/llmSettings';
import { CATALOG } from '$testMocks/llmCatalog';
import { copy } from '$testMocks/llmStepper';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ProviderPickerStep from './ProviderPickerStep.svelte';

const endpoint = (o: Partial<LocalEndpointStatus> = {}): LocalEndpointStatus => ({
  id: 'ollama',
  label: 'Ollama',
  base_url: 'http://llm-test-ollama:11434',
  provider: 'ollama',
  reachable: true,
  models: ['qwen3:8b'],
  start_command: 'docker compose up ollama',
  ...o,
});

const show = (
  props: Record<string, unknown> = {},
  events: Record<string, (e: CustomEvent) => void> = {}
) => render(ProviderPickerStep, { props: { providers: CATALOG, ...props }, events } as never);

describe('the provider groups', () => {
  it('draws a radio per catalog entry in a named fieldset per group', () => {
    show();
    expect(screen.getAllByRole('radio')).toHaveLength(CATALOG.length);
    expect(
      screen.getByRole('group', { name: copy('llm.connections.provider.group.cloud') })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('group', { name: copy('llm.connections.provider.group.selfHosted') })
    ).toBeInTheDocument();
  });

  it('says in words where each provider runs and what credential it takes', () => {
    show();
    const ollama = screen.getByRole('radio', { name: /Ollama/ });
    expect(ollama).toHaveAccessibleName(/Runs on your network/);
    expect(ollama).toHaveAccessibleName(/No credentials needed/);
    const openai = screen.getByRole('radio', { name: /OpenAI/ });
    expect(openai).toHaveAccessibleName(/Cloud provider/);
    expect(openai).toHaveAccessibleName(/API key/);
  });

  it('raises the chosen provider and keeps the radio in sync with the binding', async () => {
    const chosen = vi.fn();
    show({}, { choose: (e) => chosen(e.detail) });
    await fireEvent.click(screen.getByRole('radio', { name: /Ollama/ }));
    expect(chosen).toHaveBeenCalledWith('ollama');
    expect(screen.getByRole('radio', { name: /Ollama/ })).toBeChecked();
  });
});

describe('detected local servers', () => {
  it('is expanded when a server is reachable, and Use this raises it', async () => {
    const used = vi.fn();
    show({ endpoints: [endpoint()] }, { use: (e) => used(e.detail.id) });
    const button = screen.getByRole('button', { name: copy('llm.discovery.useThis') });
    await fireEvent.click(button);
    expect(used).toHaveBeenCalledWith('ollama');
  });

  it('is collapsed, and says nothing was detected, when no server is reachable', () => {
    show({ endpoints: [endpoint({ reachable: false })] });
    expect(screen.getByText(copy('llm.discovery.summaryNone'))).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: copy('llm.discovery.useThis') })).toBeNull();
  });

  it('shows an unreachable row with its start command and no Use this once opened', async () => {
    show({ endpoints: [endpoint({ reachable: false })] });
    await fireEvent.click(
      screen.getByRole('button', { name: new RegExp(copy('llm.discovery.title')) })
    );
    expect(screen.getByText('docker compose up ollama')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: copy('llm.discovery.useThis') })).toBeNull();
  });

  it('shows the private-endpoints warning only for a reachable server on a deployment that refuses them', () => {
    const warning = copy('llm.discovery.privateEndpointsDisabledWarning');
    const refusing = show({ endpoints: [endpoint()], privateAllowed: false });
    expect(screen.getByText(warning)).toBeInTheDocument();
    refusing.unmount();
    show({ endpoints: [endpoint()], privateAllowed: true });
    expect(screen.queryByText(warning)).toBeNull();
  });

  it('renders no section at all when nothing was found', () => {
    show({ endpoints: [] });
    expect(screen.queryByText(copy('llm.discovery.title'))).toBeNull();
  });
});
