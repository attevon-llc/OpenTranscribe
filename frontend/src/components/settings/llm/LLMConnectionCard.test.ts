import { describe, it, expect, vi, type Mock } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { savedConnection } from '$testMocks/llmCatalog';
import { copy } from '$testMocks/llmStepper';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMConnectionCard from './LLMConnectionCard.svelte';

function show(config: Record<string, unknown> = {}, props: Record<string, unknown> = {}) {
  const seen: Record<string, Mock<(uuid: string) => void>> = {};
  const events: Record<string, (e: CustomEvent) => void> = {};
  for (const name of [
    'setdefault',
    'test',
    'edit',
    'replacekey',
    'share',
    'reasoning',
    'contextwindow',
    'toggleenabled',
    'delete',
  ]) {
    const spy = vi.fn<(uuid: string) => void>();
    seen[name] = spy;
    events[name] = (e) => spy(e.detail.uuid);
  }
  const view = render(LLMConnectionCard, {
    props: { config: savedConnection(config), ...props },
    events,
  } as never);
  return { ...view, seen };
}

describe('LLMConnectionCard', () => {
  it('shows the provider, model, where text goes, health and what it is used for', () => {
    show({ tasks: ['chat', 'summary'], egress: 'remote' });
    expect(screen.getByText('gpt-4o-mini').parentElement).toHaveTextContent('OpenAI • gpt-4o-mini');
    expect(screen.getByText('gpt-4o-mini')).toBeInTheDocument();
    expect(screen.getByText('Cloud provider')).toBeInTheDocument();
    expect(screen.getByText('Test passed')).toBeInTheDocument();
    const chips = screen.getByTestId('llm-card-tasks');
    expect(chips).toHaveTextContent('Chat');
    expect(chips).toHaveTextContent('Summaries');
  });

  it('says a connection with no task of its own is the default for all, or is unused', () => {
    const asDefault = show({}, { isDefault: true });
    expect(screen.getByTestId('llm-card-tasks')).toHaveTextContent(
      copy('llm.connections.card.allTasks')
    );
    asDefault.unmount();
    show();
    expect(screen.getByTestId('llm-card-tasks')).toHaveTextContent(
      copy('llm.connections.card.noTasks')
    );
  });

  it('marks the default and offers Set as default on the others', async () => {
    const asDefault = show({}, { isDefault: true });
    expect(screen.getByText(copy('llm.connections.card.default'))).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: copy('llm.connections.card.setDefault') })
    ).toBeNull();
    asDefault.unmount();
    const other = show();
    await fireEvent.click(
      screen.getByRole('button', { name: copy('llm.connections.card.setDefault') })
    );
    expect(other.seen.setdefault).toHaveBeenCalledWith('cfg-1');
  });

  it('reports tokens and cost, or "not priced" when no rate is known', () => {
    const priced = show({ usage_30d: { tokens: 12345, estimated_cost_usd: 0.42 } });
    expect(screen.getByText(/12,345 tokens in the last 30 days/)).toBeInTheDocument();
    expect(screen.getByText(/about \$0\.42/)).toBeInTheDocument();
    priced.unmount();
    show({ usage_30d: { tokens: 99, estimated_cost_usd: null } });
    expect(screen.getByText(new RegExp(copy('settings.llmUsage.unpriced')))).toBeInTheDocument();
  });

  it('draws no usage line for a connection nothing used', () => {
    show({ usage_30d: { tokens: 0, estimated_cost_usd: null } });
    expect(screen.queryByText(/tokens in the last 30 days/)).toBeNull();
  });

  it('keeps Test now on the card and everything else in the actions menu', async () => {
    const { seen } = show();
    await fireEvent.click(screen.getByRole('button', { name: /Test connection for/ }));
    expect(seen.test).toHaveBeenCalledWith('cfg-1');
    await fireEvent.click(
      screen.getByRole('button', {
        name: copy('llm.connections.card.actionsFor', { name: 'My OpenAI' }),
      })
    );
    const items = screen.getAllByRole('menuitem').map((i) => i.textContent?.trim());
    expect(items).toEqual([
      'Edit',
      'Replace API key',
      'Measure reasoning off-switch',
      'Discover context window',
      'Disable',
      'Delete',
    ]);
    await fireEvent.click(screen.getByRole('menuitem', { name: 'Delete' }));
    expect(seen.delete).toHaveBeenCalledWith('cfg-1');
  });

  it('offers Replace key only to a connection that stores one', async () => {
    show({ has_api_key: false });
    await fireEvent.click(screen.getByRole('button', { name: /Actions for/ }));
    expect(screen.queryByRole('menuitem', { name: 'Replace API key' })).toBeNull();
  });

  it('offers a connection someone else shares only Set as default and Test now', () => {
    show({ is_own: false, owner_name: 'Dana', owner_role: 'admin' });
    expect(screen.queryByRole('button', { name: /Actions for/ })).toBeNull();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.getByText(/Shared by Dana/)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: copy('llm.connections.card.setDefault') })
    ).toBeInTheDocument();
  });

  it('disables a probe item while another probe runs and shows the pending note on its own card', async () => {
    show({}, { probing: true, probingReasoning: true });
    expect(screen.getByTestId('llm-probe-reasoning-status')).toHaveAttribute('role', 'status');
    await fireEvent.click(screen.getByRole('button', { name: /Actions for/ }));
    expect(screen.getByTestId('llm-probe-reasoning')).toBeDisabled();
    expect(screen.getByTestId('llm-probe-context-window')).toBeDisabled();
  });

  it('puts the share switch in the sharing state', async () => {
    const { seen } = show({ is_shared: false });
    await fireEvent.click(screen.getByRole('switch'));
    expect(seen.share).toHaveBeenCalledWith('cfg-1');
  });

  describe('disabling', () => {
    it('offers Disable on a connection that is on and reports the choice', async () => {
      const { seen } = show();
      await fireEvent.click(screen.getByRole('button', { name: /Actions for/ }));
      await fireEvent.click(
        screen.getByRole('menuitem', { name: copy('llm.connections.card.disable') })
      );
      expect(seen.toggleenabled).toHaveBeenCalledWith('cfg-1');
    });

    it('will not offer to disable the default, and says why', async () => {
      show({}, { isDefault: true });
      await fireEvent.click(screen.getByRole('button', { name: /Actions for/ }));
      const item = screen.getByRole('menuitem', { name: copy('llm.connections.card.disable') });
      expect(item).toBeDisabled();
      expect(item).toHaveAttribute('title', copy('llm.connections.card.disableIsDefault'));
    });

    it('marks a disabled connection, says its tasks use the default and offers Enable', async () => {
      const { seen } = show({ is_enabled: false, tasks: ['chat'] });
      expect(screen.getByText(copy('llm.connections.card.disabled'))).toBeInTheDocument();
      const tasks = screen.getByTestId('llm-card-tasks');
      expect(tasks).toHaveTextContent(copy('llm.connections.card.disabledNote'));
      expect(tasks).not.toHaveTextContent('Chat');
      await fireEvent.click(screen.getByRole('button', { name: /Actions for/ }));
      await fireEvent.click(
        screen.getByRole('menuitem', { name: copy('llm.connections.card.enable') })
      );
      expect(seen.toggleenabled).toHaveBeenCalledWith('cfg-1');
    });

    it('cannot be made the default while it is disabled', () => {
      show({ is_enabled: false });
      const button = screen.getByRole('button', {
        name: copy('llm.connections.card.setDefault'),
      });
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute('title', copy('llm.connections.card.setDefaultDisabled'));
    });
  });
});
