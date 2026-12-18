/**
 * #1384: the search settings warn when the index was built with other transcript chunking
 * values than the ones in force. A missing record claims nothing.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import SearchChunkingProvenance from './SearchChunkingProvenance.svelte';

const current = {
  splitter: 'speaker_turns_sentence_window',
  target_words: { value: 200 },
  overlap_words: { value: 40 },
};

describe('SearchChunkingProvenance', () => {
  it('warns, naming the values the index was built with, when they differ', () => {
    const built = { ...current, target_words: { value: 300 } };
    render(SearchChunkingProvenance, {
      props: { chunking: { current, built_with: built, differs: ['target_words'] } },
    });

    const warning = screen.getByTestId('chunking-mismatch');
    expect(warning.textContent).toContain('300');
  });

  it('shows no warning when nothing differs or nothing is recorded', () => {
    render(SearchChunkingProvenance, {
      props: { chunking: { current, built_with: null, differs: [] } },
    });

    expect(screen.queryByTestId('chunking-mismatch')).toBeNull();
  });

  it('renders nothing when the server sent no chunking block', () => {
    const { container } = render(SearchChunkingProvenance, { props: { chunking: undefined } });

    expect(container.querySelector('[data-testid="chunking-mismatch"]')).toBeNull();
  });
});
