import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import RestrictedDownloadDialog from './RestrictedDownloadDialog.svelte';

const entry = {
  id: 'nyrahealth/faster_CrisperWhisper',
  display_name: 'CrisperWhisper (English, German)',
  licence_id: 'CC-BY-NC-4.0',
  licence_url: 'https://huggingface.co/nyrahealth/CrisperWhisper',
} as never;

describe('RestrictedDownloadDialog', () => {
  it('shows nothing without an entry', () => {
    render(RestrictedDownloadDialog, { props: { entry: null } });
    expect(screen.queryByTestId('restricted-download')).toBeNull();
  });

  it('names the licence, links it, and keeps Download disabled until it is acknowledged', async () => {
    render(RestrictedDownloadDialog, { props: { entry } });
    expect(screen.getByRole('link').getAttribute('href')).toBe(
      'https://huggingface.co/nyrahealth/CrisperWhisper'
    );
    expect(screen.getByText(/CC-BY-NC-4\.0/)).toBeTruthy();
    const button = screen.getByTestId('restricted-download') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await fireEvent.click(screen.getByTestId('restricted-confirm'));
    expect(button.disabled).toBe(false);
  });

  it('confirms with the model id once acknowledged', async () => {
    const confirm = vi.fn();
    render(RestrictedDownloadDialog, {
      props: { entry },
      events: { confirm: (e: CustomEvent<string>) => confirm(e.detail) },
    });
    await fireEvent.click(screen.getByTestId('restricted-confirm'));
    await fireEvent.click(screen.getByTestId('restricted-download'));
    expect(confirm).toHaveBeenCalledWith('nyrahealth/faster_CrisperWhisper');
  });

  it('closes without confirming on cancel', async () => {
    const confirm = vi.fn();
    const close = vi.fn();
    render(RestrictedDownloadDialog, { props: { entry }, events: { confirm, close } });
    await fireEvent.click(screen.getByTestId('restricted-cancel'));
    expect(close).toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
  });
});
