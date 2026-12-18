import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';

function badge(container: HTMLElement): HTMLElement {
  const el = container.querySelector<HTMLElement>('.speaker-badge');
  if (!el) throw new Error('no badge rendered');
  return el;
}

describe('SpeakerBadge', () => {
  it('shows the label as text, so colour is never the only cue', () => {
    render(SpeakerBadge, { props: { ordinal: 2, label: 'Speaker 2' } });
    expect(screen.getByText('Speaker 2')).toBeInTheDocument();
  });

  it('takes its colours from the ordinal tokens', () => {
    const { container } = render(SpeakerBadge, { props: { ordinal: 3, label: 'Speaker 3' } });
    const el = badge(container);
    expect(el.style.getPropertyValue('--sp-fill')).toBe('var(--speaker-3-fill)');
    expect(el.style.getPropertyValue('--sp-mark')).toBe('var(--speaker-3-mark)');
    expect(el.style.getPropertyValue('--sp-text')).toBe('var(--speaker-3-text)');
  });

  it('keeps the colour when the label changes (a rename never recolours)', async () => {
    const { container, rerender } = render(SpeakerBadge, {
      props: { ordinal: 4, label: 'Speaker 4' },
    });
    await rerender({ ordinal: 4, label: 'Ada Lovelace' });
    expect(badge(container).style.getPropertyValue('--sp-mark')).toBe('var(--speaker-4-mark)');
    expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
  });

  it('marks an unconfirmed name with a visible text tag, never an icon alone', () => {
    const { container } = render(SpeakerBadge, {
      props: { ordinal: 1, label: 'Ada Lovelace', state: 'unconfirmed' },
    });
    expect(screen.getByText('unconfirmed')).toBeInTheDocument();
    expect(container.querySelector('.label')).toHaveClass('unconfirmed');
  });

  it('shows no unconfirmed tag for a confirmed or generic speaker', async () => {
    const { rerender } = render(SpeakerBadge, {
      props: { ordinal: 1, label: 'Ada', state: 'confirmed' },
    });
    expect(screen.queryByText('unconfirmed')).toBeNull();
    await rerender({ ordinal: 1, label: 'Speaker 1', state: 'generic' });
    expect(screen.queryByText('unconfirmed')).toBeNull();
  });

  it('replaces the label with "Identifying…" while pending', () => {
    render(SpeakerBadge, { props: { ordinal: 1, label: 'Speaker 1', state: 'pending' } });
    expect(screen.getByText('Identifying…')).toBeInTheDocument();
    expect(screen.queryByText('Speaker 1')).toBeNull();
  });

  it('draws the speaking glyph only while speaking, hidden from assistive technology', async () => {
    const { container, rerender } = render(SpeakerBadge, {
      props: { ordinal: 1, label: 'Speaker 1' },
    });
    expect(container.querySelector('.voice')).toBeNull();
    await rerender({ ordinal: 1, label: 'Speaker 1', speaking: true });
    expect(container.querySelector('.voice')).toHaveAttribute('aria-hidden', 'true');
  });

  it('reflects size, state and the relabel ring as classes', () => {
    const { container } = render(SpeakerBadge, {
      props: { ordinal: 1, label: 'Speaker 1', size: 'sm', state: 'confirmed', ring: true },
    });
    const el = badge(container);
    expect(el).toHaveClass('size-sm', 'state-confirmed', 'ring');
  });

  it('carries no interaction: it is not a button or a link', () => {
    const { container } = render(SpeakerBadge, { props: { ordinal: 1, label: 'Speaker 1' } });
    expect(container.querySelector('button, a, [tabindex]')).toBeNull();
  });
});
