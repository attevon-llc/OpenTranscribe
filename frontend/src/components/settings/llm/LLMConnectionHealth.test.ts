import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import { savedConnection } from '$testMocks/llmCatalog';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMConnectionHealth from './LLMConnectionHealth.svelte';

const show = (o: Record<string, unknown>) =>
  render(LLMConnectionHealth, { props: { config: savedConnection(o) } });

describe('LLMConnectionHealth', () => {
  it('names the class of the last failure, never provider text', () => {
    show({
      health: {
        state: 'error',
        last_error_code: 'rate_limited',
        last_error_at: '2026-01-02T03:04:05Z',
      },
    });
    expect(screen.getByText('Failing')).toBeInTheDocument();
    expect(screen.getByText(/Rate limited/)).toBeInTheDocument();
  });

  it('reports a connection a feature used successfully as healthy with when', () => {
    show({ health: { state: 'healthy', last_used_at: '2026-01-02T03:04:05Z' } });
    expect(screen.getByText('Healthy')).toBeInTheDocument();
    expect(screen.getByText(/Last used/)).toBeInTheDocument();
  });

  it('falls back to the explicit test when no feature has used it', () => {
    show({ test_status: 'success' });
    expect(screen.getByText('Test passed')).toBeInTheDocument();
    expect(screen.getByText(/Not used by any feature yet/)).toBeInTheDocument();
  });

  it('shows a failed test and a never-tested connection in words', () => {
    const failed = show({ test_status: 'failed' });
    expect(screen.getByText('Test failed')).toBeInTheDocument();
    failed.unmount();
    show({ test_status: 'untested' });
    expect(screen.getByText('Not tested')).toBeInTheDocument();
    expect(screen.getByText('Run a test to check it.')).toBeInTheDocument();
  });
});
