/**
 * `SummaryActions.svelte` picks ONE of several mutually-exclusive action
 * states off `{summary, summaryStatus, llmAvailable, canRetry, canGenerate,
 * summaryEnabledSystem}` (see the `{#if}/{:else if}` chain around lines
 * 49-109): a disabled-badge state, a "generate" state, a "retry" state, an
 * explanatory hint for the two states that used to fall through with no
 * message (pending-but-LLM-unavailable, failed-but-cannot-retry), or nothing
 * (only when a summary already exists and the LLM is unavailable — no action
 * is possible or expected there). This is the same shape as
 * `SettingsModal.svelte`'s `sectionLocked()` — a small pure selector wired
 * through several props — so it's tested the same way: table-driven, one row
 * per combination.
 *
 * `$t` is left unmocked deliberately (as in `RetrievalQualityNotice.test.ts`):
 * i18next is uninitialised in this test environment, so `$t('key')` returns
 * the raw key, which is exactly what lets these tests assert on the label
 * strings without needing real translations loaded.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';

const mockAxios = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockAxios }));

const modal = vi.hoisted(() => ({ open: vi.fn() }));
vi.mock('$stores/settings/settingsModalStore', () => ({ settingsModalStore: modal }));

import SummaryActions from './SummaryActions.svelte';

type Props = {
  summary: unknown;
  summaryStatus: string;
  llmAvailable: boolean;
  llmSettingsUnavailable: boolean;
  canRetry: boolean;
  canGenerate: boolean;
  summaryEnabledSystem: boolean;
};

function baseProps(overrides: Partial<Props> = {}): Props {
  return {
    summary: null,
    summaryStatus: 'pending',
    llmAvailable: false,
    llmSettingsUnavailable: false,
    canRetry: false,
    canGenerate: true,
    summaryEnabledSystem: true,
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.get.mockResolvedValue({ data: { prompts: [] } });
});

describe('SummaryActions action selection', () => {
  it.each([
    {
      name: 'disabled status + can generate: shows the disabled badge AND a "generate anyway" button',
      props: baseProps({ summaryStatus: 'disabled', canGenerate: true }),
      expectShown: ['summary.statusDisabled', 'summary.generateAnyway'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'disabled status + cannot generate: shows the disabled badge and the admin hint, no button',
      props: baseProps({
        summaryStatus: 'disabled',
        canGenerate: false,
        summaryEnabledSystem: false,
      }),
      expectShown: ['summary.statusDisabled', 'summary.adminEnableHint'],
      expectHidden: ['summary.generateAnyway', 'summary.generateSummary'],
    },
    {
      name: 'disabled status + cannot generate + system enabled: shows only the disabled badge',
      props: baseProps({
        summaryStatus: 'disabled',
        canGenerate: false,
        summaryEnabledSystem: true,
      }),
      expectShown: ['summary.statusDisabled'],
      expectHidden: ['summary.generateAnyway', 'summary.adminEnableHint'],
    },
    {
      name: 'no summary, llm available, pending: shows the primary "generate" button',
      props: baseProps({ summaryStatus: 'pending', llmAvailable: true }),
      expectShown: ['summary.generateSummary'],
      expectHidden: ['summary.statusDisabled', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'no summary, can retry, failed: shows the "retry" button',
      props: baseProps({ summaryStatus: 'failed', canRetry: true }),
      expectShown: ['summary.retrySummaryGeneration'],
      expectHidden: ['summary.generateSummary', 'summary.statusDisabled'],
    },
    {
      name: 'no summary, can retry, error status: also shows the "retry" button',
      props: baseProps({ summaryStatus: 'error', canRetry: true }),
      expectShown: ['summary.retrySummaryGeneration'],
      expectHidden: ['summary.generateSummary'],
    },
    {
      name: 'no summary, pending, llm unavailable: shows the LLM-unavailable hint, no button',
      props: baseProps({ summaryStatus: 'pending', llmAvailable: false }),
      expectShown: ['llm.featuresUnavailable'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'no summary, failed, cannot retry: shows the retry-unavailable hint, no button',
      props: baseProps({ summaryStatus: 'failed', canRetry: false }),
      expectShown: ['summary.retryUnavailableHint'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'no summary, error status, cannot retry: also shows the retry-unavailable hint',
      props: baseProps({ summaryStatus: 'error', canRetry: false }),
      expectShown: ['summary.retryUnavailableHint'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'summary present, llm available: shows the prompt picker + regenerate button, no generate/retry',
      props: baseProps({ summary: { text: 'done' }, llmAvailable: true }),
      expectShown: ['summary.regenerateWithPrompt', 'summary.useActivePrompt'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
    {
      name: 'summary present, llm unavailable: the template picker stays, disabled, with the explanation',
      props: baseProps({ summary: { text: 'done' }, llmAvailable: false }),
      expectShown: ['summary.useActivePrompt', 'llm.featuresUnavailable'],
      expectHidden: ['summary.generateSummary', 'summary.retrySummaryGeneration'],
    },
  ])('$name', async ({ props, expectShown, expectHidden }) => {
    const { container } = render(SummaryActions, { props: props as never });
    const text = container.textContent ?? '';

    for (const key of expectShown) {
      expect(text).toContain(key);
    }
    for (const key of expectHidden) {
      expect(text).not.toContain(key);
    }
  });

  /**
   * A prior code-reading review flagged two states that fell through every
   * branch of the `{#if}/{:else if}` chain and rendered an empty
   * `.summary-actions` div with no button and no explanatory text:
   * pending-with-no-LLM, and failed/error-with-no-retry. Both are real,
   * reachable backend states (`llm_available` and `can_retry` are computed
   * server-side in `summary_status.py`, not client invariants), so a blank
   * area gave the user zero information. Fixed with a dedicated hint branch
   * for each; these assert the fix rather than pinning the old gap.
   */
  it('shows an explanatory hint, not a blank area, when pending with no LLM configured', () => {
    const { container } = render(SummaryActions, {
      props: baseProps({ summary: null, summaryStatus: 'pending', llmAvailable: false }) as never,
    });

    const actionsDiv = container.querySelector('.summary-actions');
    expect(actionsDiv?.textContent?.trim()).not.toBe('');
    // No generate action; the only control is the way to AI settings.
    expect(container.querySelectorAll('button')).toHaveLength(1);
    expect(container.querySelector('[data-testid="open-ai-settings"]')).not.toBeNull();
    expect(container.textContent).toContain('llm.featuresUnavailable');
  });

  it('names a settings outage instead of offering to configure a provider', () => {
    const { container } = render(SummaryActions, {
      props: baseProps({ llmSettingsUnavailable: true }) as never,
    });

    expect(container.querySelector('[data-testid="llm-settings-unavailable"]')).not.toBeNull();
    expect(container.textContent).toContain('llm.settingsUnavailable');
    expect(container.textContent).not.toContain('llm.featuresUnavailable');
    expect(container.querySelector('[data-testid="open-ai-settings"]')).toBeNull();
  });

  it('shows an explanatory hint, not a blank area, when failed with no retry available', () => {
    const { container } = render(SummaryActions, {
      props: baseProps({ summary: null, summaryStatus: 'failed', canRetry: false }) as never,
    });

    const actionsDiv = container.querySelector('.summary-actions');
    expect(actionsDiv?.textContent?.trim()).not.toBe('');
    expect(container.querySelector('button')).toBeNull();
    expect(container.textContent).toContain('summary.retryUnavailableHint');
  });
});

describe('SummaryActions: AI features unavailable', () => {
  it('offers a link to AI settings when AI features are unavailable', async () => {
    render(SummaryActions, {
      props: baseProps({ llmAvailable: false, summaryStatus: 'pending' }) as never,
    });

    await fireEvent.click(screen.getByTestId('open-ai-settings'));

    expect(modal.open).toHaveBeenCalledWith('llm-provider');
  });

  it('shows the template picker disabled, with the reason, when a summary exists and no AI provider is configured', async () => {
    const { container } = render(SummaryActions, {
      props: baseProps({ summary: { text: 'done' }, llmAvailable: false }) as never,
    });

    expect((container.querySelector('.prompt-select') as HTMLSelectElement).disabled).toBe(true);
    expect(
      (container.querySelector('.action-button.regenerate') as HTMLButtonElement).disabled
    ).toBe(true);
    const hint = screen.getByTestId('template-picker-needs-llm');
    expect(hint.textContent).toContain('llm.featuresUnavailable');
    // The select names the explanation, so a screen reader hears why it is disabled.
    expect(container.querySelector('.prompt-select')?.getAttribute('aria-describedby')).toBe(
      hint.id
    );

    await fireEvent.click(screen.getByTestId('open-ai-settings-from-picker'));
    expect(modal.open).toHaveBeenCalledWith('llm-provider');
  });

  it('enables the template picker and shows no explanation when AI features are available', async () => {
    const { container } = render(SummaryActions, {
      props: baseProps({ summary: { text: 'done' }, llmAvailable: true }) as never,
    });

    // The select is disabled while the prompt list loads.
    await waitFor(() =>
      expect((container.querySelector('.prompt-select') as HTMLSelectElement).disabled).toBe(false)
    );
    expect(screen.queryByTestId('template-picker-needs-llm')).toBeNull();
  });

  it('does not offer it when AI features are available', () => {
    render(SummaryActions, {
      props: baseProps({ llmAvailable: true, summaryStatus: 'pending' }) as never,
    });

    expect(screen.queryByTestId('open-ai-settings')).toBeNull();
  });
});
