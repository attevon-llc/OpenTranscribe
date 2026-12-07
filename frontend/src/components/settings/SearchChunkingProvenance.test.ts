/**
 * #1384: the search settings show the transcript chunking in force and where each value came
 * from, and warn when the index was built with other values. A missing record claims nothing.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import SearchChunkingProvenance from './SearchChunkingProvenance.svelte';

const current = {
  splitter: 'speaker_turns_sentence_window',
  target_words: { value: 200, source: 'default' },
  overlap_words: { value: 40, source: 'environment' },
};

describe('SearchChunkingProvenance', () => {
  it('shows each value with its source', () => {
    render(SearchChunkingProvenance, {
      props: { chunking: { current, built_with: null, differs: [] } },
    });

    expect(screen.getByTestId('chunking-line').textContent).toContain('200');
    expect(screen.getByTestId('chunking-line').textContent).toContain('40');
    expect(screen.getByTestId('chunking-line').textContent).toContain('default');
    expect(screen.getByTestId('chunking-line').textContent).toContain('environment');
  });

  it('warns, naming the values the index was built with, when they differ', () => {
    const built = { ...current, target_words: { value: 300, source: 'environment' } };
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

    expect(container.querySelector('[data-testid="chunking-line"]')).toBeNull();
  });
});
