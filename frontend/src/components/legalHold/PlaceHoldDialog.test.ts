/**
 * The one "Place legal hold" dialog (legal-hold design notes): validation the server would
 * apply, the organization or operator API by who is placing it, the 500-file cap, and the
 * server's answer.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => {
  const mocks = await import('$testMocks/galleryToolbarMocks');
  const svelteStore = await import('svelte/store');
  return { ...mocks.englishLocale(), locale: svelteStore.readable('en') };
});
const orgApi = vi.hoisted(() => ({ placeHold: vi.fn() }));
vi.mock('$lib/api/orgAdmin', () => ({ OrgAdminApi: orgApi }));
const adminApi = vi.hoisted(() => ({ placeHold: vi.fn() }));
vi.mock('$lib/api/adminHolds', () => ({ AdminHoldsApi: adminApi }));
const collectionsApi = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock('$lib/api/collections', () => ({ CollectionsApi: collectionsApi }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));
const fileSearch = vi.hoisted(() => ({ searchAdminFiles: vi.fn() }));
vi.mock('$lib/api/fileSearch', () => fileSearch);

import PlaceHoldDialog from './PlaceHoldDialog.svelte';

const F1 = '11111111-1111-1111-1111-111111111111';
const F2 = '22222222-2222-2222-2222-222222222222';
const REASON = 'Preservation notice, matter 7';

beforeEach(() => {
  vi.clearAllMocks();
  collectionsApi.list.mockResolvedValue([]);
  orgApi.placeHold.mockResolvedValue({ uuid: 'h', file_count: 2 });
  adminApi.placeHold.mockResolvedValue({ uuid: 'h', file_count: 2 });
});

function open(
  props: Record<string, unknown>,
  events: Record<string, (e: CustomEvent) => void> = {}
) {
  return render(PlaceHoldDialog, {
    props: { isOpen: true, fileUuids: [F1, F2], ...props },
    events,
  } as never);
}

const reasonBox = () => screen.getByTestId('place-hold-reason');
const submit = () => screen.getByRole('button', { name: 'Place hold' });

describe('PlaceHoldDialog', () => {
  it('keeps Place disabled until the reason is 10 to 2,000 characters, with a live count', async () => {
    open({ placer: 'platform' });
    expect(screen.getByText('Files to hold: 2')).toBeInTheDocument();
    expect(submit()).toBeDisabled();

    await fireEvent.input(reasonBox(), { target: { value: 'too short' } });
    expect(screen.getByText('9 / 2000')).toBeInTheDocument();
    expect(submit()).toBeDisabled();

    await fireEvent.input(reasonBox(), { target: { value: `  ${REASON}  ` } });
    expect(screen.getByText(`${REASON.length} / 2000`)).toBeInTheDocument();
    expect(submit()).toBeEnabled();
  });

  it('keeps the reason count "used / max" left to right in right-to-left languages', async () => {
    // Inheriting RTL showed "2000 / 55" in Arabic; the count is a technical value.
    open({ placer: 'platform' });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    expect(screen.getByText(`${REASON.length} / 2000`).getAttribute('dir')).toBe('ltr');
  });

  it('places an operator hold through /admin/holds for an instance admin', async () => {
    const placed = vi.fn();
    open({ placer: 'platform' }, { placed: (e) => placed(e.detail) });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    await fireEvent.click(submit());

    await waitFor(() =>
      expect(adminApi.placeHold).toHaveBeenCalledWith({
        scope: 'file',
        file_uuids: [F1, F2],
        reason: REASON,
        matter_ref: undefined,
      })
    );
    expect(orgApi.placeHold).not.toHaveBeenCalled();
    expect(toast.success).toHaveBeenCalledWith('Legal hold placed on 2 files.');
    expect(placed).toHaveBeenCalledWith(expect.objectContaining({ fileUuids: [F1, F2] }));
  });

  it('places an organization hold through /org-admin/holds for an org admin, with the matter', async () => {
    open({ placer: 'organization' });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    await fireEvent.input(screen.getByLabelText('Matter reference (optional)'), {
      target: { value: ' CASE-9 ' },
    });
    await fireEvent.click(submit());

    await waitFor(() =>
      expect(orgApi.placeHold).toHaveBeenCalledWith(
        expect.objectContaining({ file_uuids: [F1, F2], matter_ref: 'CASE-9' })
      )
    );
    expect(adminApi.placeHold).not.toHaveBeenCalled();
    expect(screen.getByText(/your organization's administrators/)).toBeInTheDocument();
  });

  it('refuses more than 500 files with its own message and never calls the server', async () => {
    const many = Array.from(
      { length: 501 },
      (_, i) => `00000000-0000-0000-0000-${String(i).padStart(12, '0')}`
    );
    open({ placer: 'platform', fileUuids: many });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    expect(screen.getByRole('alert')).toHaveTextContent('at most 500 files');
    expect(submit()).toBeDisabled();
    await fireEvent.click(submit());
    expect(adminApi.placeHold).not.toHaveBeenCalled();
  });

  it('shows the server refusal and stays open when placing fails', async () => {
    adminApi.placeHold.mockRejectedValue({
      response: { status: 404, data: { detail: 'File not found' } },
    });
    open({ placer: 'platform' });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    await fireEvent.click(submit());
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('File not found'));
    expect(screen.getByTestId('place-hold-dialog')).toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('names a single file instead of counting it', () => {
    open({ placer: 'platform', fileUuids: [F1], fileLabel: 'Board meeting' });
    expect(screen.getByTestId('place-hold-target')).toHaveTextContent('Board meeting');
  });

  it('includes the explainer', () => {
    open({ placer: 'platform' });
    expect(screen.getByRole('button', { name: 'What does a legal hold do?' })).toBeInTheDocument();
  });
});

describe('PlaceHoldDialog from Settings: search and select, never file IDs', () => {
  const board = { uuid: F1, title: 'Board meeting', filename: 'board.mp4' };
  const budget = { uuid: F2, title: 'Budget review', filename: 'budget.mp4' };

  async function pick(query: string, name: RegExp) {
    await fireEvent.input(screen.getByRole('combobox', { name: 'Files to hold' }), {
      target: { value: query },
    });
    await fireEvent.click(await screen.findByRole('option', { name }));
  }

  it('opens on Specific files with a search field and no box for pasting IDs', async () => {
    open({ placer: 'platform', fileUuids: null });
    await waitFor(() => expect(collectionsApi.list).toHaveBeenCalled());
    expect(screen.getByRole('radio', { name: 'Specific files' })).toBeChecked();
    expect(screen.getByRole('combobox', { name: 'Files to hold' })).toBeInTheDocument();
    expect(screen.queryByText(/file id/i)).toBeNull();
  });

  it('places a hold on the files picked by name, sending their uuids', async () => {
    fileSearch.searchAdminFiles.mockResolvedValueOnce([board]).mockResolvedValueOnce([budget]);
    open({ placer: 'platform', fileUuids: null });

    await pick('board', /Board meeting/);
    await pick('budget', /Budget review/);
    expect(fileSearch.searchAdminFiles).toHaveBeenCalledWith('platform', 'board');
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    expect(submit()).toBeEnabled();
    await fireEvent.click(submit());

    await waitFor(() =>
      expect(adminApi.placeHold).toHaveBeenCalledWith({
        scope: 'file',
        file_uuids: [F1, F2],
        reason: REASON,
        matter_ref: undefined,
      })
    );
  });

  it('keeps Place disabled until at least one file is picked', async () => {
    open({ placer: 'platform', fileUuids: null });
    await fireEvent.input(reasonBox(), { target: { value: REASON } });
    expect(screen.getByRole('radio', { name: 'Specific files' })).toBeChecked();
    expect(submit()).toBeDisabled();
  });

  it("an organization administrator's dialog searches the organization's files", async () => {
    fileSearch.searchAdminFiles.mockResolvedValue([board]);
    open({ placer: 'organization', fileUuids: null });
    await pick('board', /Board meeting/);
    expect(fileSearch.searchAdminFiles).toHaveBeenCalledWith('organization', 'board');
  });
});
