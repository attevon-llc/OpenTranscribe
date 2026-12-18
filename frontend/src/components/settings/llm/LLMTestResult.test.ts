import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import type { ConnectionTestResponse } from '$lib/api/llmSettings';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMTestResult from './LLMTestResult.svelte';

const result = (o: Partial<ConnectionTestResponse>): ConnectionTestResponse => ({
  success: false,
  status: 'failed',
  message: 'Connection test failed with status 401 at https://host.example/v1/models',
  ...o,
});

describe('LLMTestResult', () => {
  it('is a polite live region that exists before any result', () => {
    render(LLMTestResult, { props: {} });
    const region = screen.getByTestId('llm-test-result');
    expect(region).toHaveAttribute('role', 'status');
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region.textContent?.trim()).toBe('');
  });

  it('says what answered and how fast on success', () => {
    render(LLMTestResult, {
      props: {
        result: result({ success: true, status: 'success', response_time_ms: 312 }),
        model: 'gpt-x',
      },
    });
    expect(screen.getByText('Connected. gpt-x answered in 312 ms.')).toBeInTheDocument();
  });

  it('shows the sentence for the failure class, with the server sentence only as technical detail', () => {
    render(LLMTestResult, { props: { result: result({ reason_code: 'auth_failed' }) } });
    expect(screen.getByText(/The provider rejected the API key/)).toBeInTheDocument();
    const details = screen.getByText('Technical details').closest('details');
    expect(details).not.toHaveAttribute('open');
    expect(details?.textContent).toContain('status 401');
  });

  it('never leaves a failure without a sentence, even for a class this build does not know', () => {
    render(LLMTestResult, { props: { result: result({ reason_code: undefined }) } });
    expect(screen.getByText(/not recognized/)).toBeInTheDocument();
  });

  it('tells a server that did not answer apart from a provider that said no', () => {
    render(LLMTestResult, { props: { networkError: true } });
    expect(screen.getByText(/Could not reach the OpenTranscribe server/)).toBeInTheDocument();
  });

  it('withdraws a verdict once the settings changed after it', () => {
    render(LLMTestResult, {
      props: { result: result({ success: true, status: 'success' }), stale: true },
    });
    expect(screen.getByText(/settings changed after the last test/)).toBeInTheDocument();
    expect(screen.queryByText(/^Connected\./)).toBeNull();
  });

  it('shows progress while a test runs', () => {
    render(LLMTestResult, { props: { running: true } });
    expect(screen.getByText('Testing the connection...')).toBeInTheDocument();
  });
});
