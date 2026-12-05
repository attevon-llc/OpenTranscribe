import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());
vi.mock('$stores/toast', async () => (await import('$testMocks/serviceMocks')).toastStoreMock());
vi.mock('$stores/locale', () => ({
  t: {
    subscribe: (
      run: (value: (key: string, params?: Record<string, unknown>) => string) => void
    ) => (run((k, params) => (params ? `${k}:${JSON.stringify(params)}` : k)), () => {}),
  },
}));

import axiosInstance from '$lib/axios';
import SearchSynonymsSettings from './SearchSynonymsSettings.svelte';

const get = vi.mocked(axiosInstance.get);
const put = vi.mocked(axiosInstance.put);

const state = (over: Record<string, unknown> = {}) => ({
  enabled: false,
  rules: ['car, auto'],
  supported: true,
  limits: { max_rules: 2000, max_rule_chars: 200, max_terms_per_rule: 10 },
  ...over,
});

describe('SearchSynonymsSettings', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads the saved rules and keeps Save disabled until something changes', async () => {
    get.mockResolvedValue({ data: state() });
    render(SearchSynonymsSettings);

    const box = (await screen.findByRole('textbox')) as HTMLTextAreaElement;
    expect(box.value).toBe('car, auto');
    expect(screen.getByRole('button', { name: 'settings.search.synonymsSave' })).toBeDisabled();
  });

  it('saves the trimmed rule lines and the switch, then adopts the answer', async () => {
    get.mockResolvedValue({ data: state() });
    put.mockResolvedValue({
      data: state({ enabled: true, rules: ['car, auto', 'tv => television'] }),
    });
    render(SearchSynonymsSettings);

    const box = await screen.findByRole('textbox');
    await fireEvent.input(box, { target: { value: 'car, auto\n\n  tv => television  ' } });
    await fireEvent.click(screen.getByRole('switch'));
    await fireEvent.click(screen.getByRole('button', { name: 'settings.search.synonymsSave' }));

    await waitFor(() =>
      expect(put).toHaveBeenCalledWith('/search/synonyms', {
        enabled: true,
        rules: ['car, auto', 'tv => television'],
      })
    );
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'settings.search.synonymsSave' })).toBeDisabled()
    );
  });

  it('names the refused rule instead of a generic failure', async () => {
    get.mockResolvedValue({ data: state() });
    put.mockRejectedValue({
      response: { status: 422, data: { detail: { code: 'search.synonyms.rule_arrow', line: 2 } } },
    });
    render(SearchSynonymsSettings);

    const box = await screen.findByRole('textbox');
    await fireEvent.input(box, { target: { value: 'a => b => c' } });
    await fireEvent.click(screen.getByRole('button', { name: 'settings.search.synonymsSave' }));

    expect(
      await screen.findByText(/settings\.search\.synonymsError\.ruleArrow.*"line":2/)
    ).toBeInTheDocument();
  });

  it('shows no editor on a deployment that cannot apply synonyms', async () => {
    get.mockResolvedValue({ data: state({ supported: false }) });
    render(SearchSynonymsSettings);

    expect(
      await screen.findByText('settings.search.synonymsError.unsupported')
    ).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('says so when the saved list cannot be loaded', async () => {
    get.mockRejectedValue(new Error('down'));
    render(SearchSynonymsSettings);

    expect(await screen.findByText('settings.search.synonymsLoadFailed')).toBeInTheDocument();
  });
});
