import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

const notify = vi.hoisted(() => ({
  show: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
  dismiss: vi.fn(),
  clear: vi.fn(),
}));
vi.mock('$stores/app/toast', () => ({ toastStore: notify }));

const tagsApi = vi.hoisted(() => ({
  listTags: vi.fn(),
  findSimilarTag: vi.fn(),
  addTagToFile: vi.fn(),
  removeTagFromFile: vi.fn(),
}));
vi.mock('$lib/api/tags', () => tagsApi);

const hold = vi.hoisted(() => ({ reportHoldRefusal: vi.fn(() => false) }));
vi.mock('$lib/legalHold/refusal', () => hold);

import TagsEditor from './TagsEditor.svelte';

const FILE = 'file-77';

function tag(uuid: string, name: string, extra: Record<string, unknown> = {}) {
  return { uuid, name, source: 'manual', usage_count: 1, can_write: true, ...extra };
}

let quiet: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.clearAllMocks();
  hold.reportHoldRefusal.mockReturnValue(false);
  quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  tagsApi.listTags.mockResolvedValue([tag('lib-1', 'roadmap', { usage_count: 6 })]);
  tagsApi.addTagToFile.mockImplementation(async (_file: string, name: string) =>
    tag(`made-${name}`, name)
  );
  tagsApi.removeTagFromFile.mockResolvedValue(undefined);
  tagsApi.findSimilarTag.mockResolvedValue(null);
});

afterEach(() => {
  quiet.mockRestore();
});

async function editor(props: Record<string, unknown> = {}) {
  const view = render(TagsEditor, {
    props: { fileId: FILE, tags: [], aiSuggestions: [], ...props },
  });
  await waitFor(() => expect(tagsApi.listTags).toHaveBeenCalledTimes(1));
  await Promise.resolve();
  return view;
}

const field = () => document.querySelector('.tag-input') as HTMLInputElement;
const suggestedNames = () =>
  Array.from(document.querySelectorAll('.suggested-tag')).map((chip) => chip.textContent?.trim());

async function typeAndEnter(value: string) {
  await fireEvent.input(field(), { target: { value } });
  await fireEvent.keyDown(field(), { key: 'Enter' });
}

describe('a legal-hold refusal', () => {
  const refusal = {
    response: { status: 409, data: { detail: { error: 'FILE_UNDER_LEGAL_HOLD' } } },
  };

  it('replaces the add failure toast', async () => {
    hold.reportHoldRefusal.mockReturnValue(true);
    tagsApi.addTagToFile.mockRejectedValue(refusal);
    await editor();
    await typeAndEnter('newtag');
    await waitFor(() => expect(hold.reportHoldRefusal).toHaveBeenCalled());
    expect(notify.error).not.toHaveBeenCalled();
    expect(field().value).toBe('newtag');
  });

  it('replaces the remove failure toast and keeps the tag', async () => {
    hold.reportHoldRefusal.mockReturnValue(true);
    tagsApi.removeTagFromFile.mockRejectedValue(refusal);
    await editor({ tags: [tag('t1', 'Budget')] });
    await fireEvent.click(document.querySelector('.tag-remove') as HTMLElement);
    await waitFor(() => expect(hold.reportHoldRefusal).toHaveBeenCalled());
    expect(notify.error).not.toHaveBeenCalled();
    expect(document.querySelectorAll('.tags-list .tag')).toHaveLength(1);
  });

  it('replaces the failure toast when adding an existing tag', async () => {
    hold.reportHoldRefusal.mockReturnValue(true);
    tagsApi.addTagToFile.mockRejectedValue(refusal);
    await editor();
    await fireEvent.click(document.querySelector('.suggested-tag') as HTMLElement);
    await waitFor(() => expect(hold.reportHoldRefusal).toHaveBeenCalled());
    expect(notify.error).not.toHaveBeenCalled();
  });
});

describe('network failures', () => {
  it('are not special-cased when adding: the generic create failure shows', async () => {
    tagsApi.addTagToFile.mockRejectedValue({ code: 'ERR_NETWORK', message: 'Network Error' });
    await editor();
    await typeAndEnter('newtag');
    await waitFor(() => expect(notify.error).toHaveBeenCalledWith('tags.failedToCreate'));
  });
});

describe('the library after an add', () => {
  it('does not gain a tag added from the existing-tag shortcuts', async () => {
    tagsApi.addTagToFile.mockResolvedValue(tag('other', 'roadmap'));
    await editor({ tags: [] });
    await fireEvent.click(document.querySelector('.suggested-tag') as HTMLElement);
    await waitFor(() => expect(document.querySelectorAll('.tags-list .tag')).toHaveLength(1));
    await fireEvent.click(document.querySelector('.tag-remove') as HTMLElement);
    await waitFor(() => expect(tagsApi.removeTagFromFile).toHaveBeenCalled());
    await waitFor(() => expect(document.querySelectorAll('.tags-list .tag')).toHaveLength(0));
    // lib-1 returns to the suggestions once; the returned tag 'other' never became a library row.
    expect(suggestedNames()).toEqual(['roadmap']);
  });

  it('gains a brand-new tag created by typing', async () => {
    await editor({ tags: [] });
    await typeAndEnter('zebra');
    await waitFor(() => expect(document.querySelectorAll('.tags-list .tag')).toHaveLength(1));
    await fireEvent.click(document.querySelector('.tag-remove') as HTMLElement);
    await waitFor(() => expect(suggestedNames()).toContain('zebra'));
  });
});
