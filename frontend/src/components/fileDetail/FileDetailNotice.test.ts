import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import FileDetailNotice from './FileDetailNotice.svelte';

describe('FileDetailNotice', () => {
  it('offers a retry for a load failure', async () => {
    const onRetry = vi.fn();
    const { getByText } = render(FileDetailNotice, { message: 'Could not load', onRetry });
    expect(getByText('Could not load')).toBeTruthy();
    await fireEvent.click(getByText('fileDetail.tryAgain'));
    expect(onRetry).toHaveBeenCalled();
  });

  it('links back to the gallery instead of retrying when the file is not visible', () => {
    const { getByText, queryByText } = render(FileDetailNotice, {
      message: 'Gone',
      notFound: true,
    });
    expect(getByText('nav.backToGallery')).toBeTruthy();
    expect(queryByText('fileDetail.tryAgain')).toBeNull();
  });

  it('renders the plain missing-file message', () => {
    const { container } = render(FileDetailNotice, { kind: 'missing', message: 'No file' });
    expect(container.querySelector('.no-file-container p')?.textContent).toBe('No file');
    expect(container.querySelector('button')).toBeNull();
  });
});
