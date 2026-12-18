/**
 * Cancel-processing action on the file detail header (owner ruling 2026-12-18: wire
 * `POST /files/{uuid}/cancel` into the UI). The backend accepts it only while the file's
 * status is `processing`, so the button must not appear in any other state.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';
import type { MediaFileDetail } from '$lib/types/media';

const api = vi.hoisted(() => ({ cancelFileProcessing: vi.fn() }));
vi.mock('$lib/api/fileProcessing', () => api);

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/toast', () => ({ toastStore: toast }));

vi.mock('$lib/axios', () => ({ default: { put: vi.fn() }, isRequestCancelled: () => false }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import FileHeader from './FileHeaderCancelTestHost.svelte';

const CANCEL = 'fileDetail.cancelProcessing';

function fileIn(status: string, extra: Partial<MediaFileDetail> = {}): MediaFileDetail {
  return { uuid: 'file-uuid-1', filename: 'a.mp4', status, ...extra } as MediaFileDetail;
}

beforeEach(() => vi.clearAllMocks());

describe('FileHeader cancel processing', () => {
  it.each(['pending', 'completed', 'error', 'cancelled', 'cancelling'])(
    'is not offered while the file is %s',
    (status) => {
      const { queryByRole } = render(FileHeader, { props: { file: fileIn(status) } });
      expect(queryByRole('button', { name: CANCEL })).toBeNull();
    }
  );

  it('is not offered to a viewer of a shared file', () => {
    const { queryByRole } = render(FileHeader, {
      props: { file: fileIn('processing'), sharedPermission: 'viewer' },
    });
    expect(queryByRole('button', { name: CANCEL })).toBeNull();
  });

  it('asks for confirmation, then cancels, toasts and tells the page to refresh', async () => {
    api.cancelFileProcessing.mockResolvedValue(undefined);
    const cancelled = vi.fn();
    const { getByRole, getByTestId } = render(FileHeader, {
      props: { file: fileIn('processing'), oncancelled: cancelled },
    });

    await fireEvent.click(getByRole('button', { name: CANCEL }));
    expect(api.cancelFileProcessing).not.toHaveBeenCalled();
    await fireEvent.click(getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.cancelFileProcessing).toHaveBeenCalledWith('file-uuid-1'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(cancelled).toHaveBeenCalledTimes(1);
  });

  it('backing out of the dialog calls nothing', async () => {
    const { getByRole, getByTestId } = render(FileHeader, {
      props: { file: fileIn('processing') },
    });
    await fireEvent.click(getByRole('button', { name: CANCEL }));
    await fireEvent.click(getByTestId('confirm-dialog-cancel'));
    expect(api.cancelFileProcessing).not.toHaveBeenCalled();
  });

  it('shows an error toast and does not refresh when the route refuses', async () => {
    api.cancelFileProcessing.mockRejectedValue({
      response: { status: 400, data: { detail: 'File is not currently processing' } },
    });
    const cancelled = vi.fn();
    const { getByRole, getByTestId } = render(FileHeader, {
      props: { file: fileIn('processing'), oncancelled: cancelled },
    });

    await fireEvent.click(getByRole('button', { name: CANCEL }));
    await fireEvent.click(getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(toast.success).not.toHaveBeenCalled();
    expect(cancelled).not.toHaveBeenCalled();
  });
});
