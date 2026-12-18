import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render } from '@testing-library/svelte';

import credits from '$lib/data/credits.json';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

const axiosGet = vi.fn();
vi.mock('$lib/axios', () => ({ default: { get: (...args: unknown[]) => axiosGet(...args) } }));

import AboutModal from './AboutModal.svelte';

beforeEach(() => {
  axiosGet.mockReset();
  axiosGet.mockResolvedValue({ data: { version: 'v0.5.0', git_sha: 'abc1234', build_time: '' } });
});

function creditLinks(): HTMLAnchorElement[] {
  return Array.from(document.querySelectorAll<HTMLAnchorElement>('.credit-link'));
}

describe('AboutModal credits come from credits.json', () => {
  it('renders one link per entry with its licence id, untranslated', () => {
    render(AboutModal, { props: { showModal: true } } as never);

    const links = creditLinks();
    expect(links).toHaveLength(credits.length);
    for (const entry of credits) {
      const link = links.find((a) => a.href === entry.url || a.href === `${entry.url}/`);
      expect(link, entry.id).toBeDefined();
      expect(link?.textContent).toContain(entry.name);
      expect(link?.querySelector('.credit-licence')?.textContent).toBe(entry.licence);
    }
  });

  it('groups the entries under the four translated headings', () => {
    render(AboutModal, { props: { showModal: true } } as never);

    const headings = Array.from(document.querySelectorAll('.credit-category h4')).map(
      (h) => h.textContent
    );
    expect(headings).toEqual([
      'about.aiMachineLearning',
      'about.backendInfrastructure',
      'about.frontend',
      'about.queueTaskProcessing',
    ]);
  });

  it('opens every credit safely in a new tab', () => {
    render(AboutModal, { props: { showModal: true } } as never);

    for (const a of creditLinks()) {
      expect(a.target).toBe('_blank');
      expect(a.rel).toContain('noopener');
    }
  });
});
