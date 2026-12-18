import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMEgressBadge from './LLMEgressBadge.svelte';

describe('LLMEgressBadge', () => {
  it('says in words that a cloud connection receives masked text', () => {
    render(LLMEgressBadge, { props: { egress: 'remote', showNote: true } });
    expect(screen.getByText('Cloud provider')).toBeInTheDocument();
    expect(
      screen.getByText(/masked for personal information by default before it is sent/)
    ).toBeInTheDocument();
  });

  it('says a local connection stays on the network and is not masked', () => {
    render(LLMEgressBadge, { props: { egress: 'local', showNote: true } });
    expect(screen.getByText('Runs on your network')).toBeInTheDocument();
    expect(screen.getByText(/Transcript text is not masked/)).toBeInTheDocument();
  });

  it('keeps the explanation to the tooltip when the note is not asked for', () => {
    render(LLMEgressBadge, { props: { egress: 'remote' } });
    expect(screen.queryByText(/masked for personal information/)).toBeNull();
    expect(screen.getByText('Cloud provider').closest('[title]')?.getAttribute('title')).toMatch(
      /masked for personal information/
    );
  });

  it('draws nothing for a connection the server has not classified', () => {
    const { container } = render(LLMEgressBadge, { props: { egress: null } });
    expect(container.querySelector('[data-egress]')).toBeNull();
  });
});
