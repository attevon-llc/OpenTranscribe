/**
 * Consent notices (issue #1132): shown with their version and source, edited only under a NEW
 * version (409 `version_exists` is the server saying so), and a built-in text can be restored.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({ listNotices: vi.fn(), setNotice: vi.fn(), clearNotice: vi.fn() }));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));

import NoticeEditor from './NoticeEditor.svelte';

const notice = (over: Record<string, unknown> = {}) => ({
  key: 'us-biometric-release',
  version: '1',
  sha256: 'ab'.repeat(32),
  title: 'US release',
  purpose: 'p',
  markdown: 'Original text',
  source: 'built_in',
  locale: 'en',
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('NoticeEditor', () => {
  it('lists each notice with its version and shows the text as plain text', async () => {
    api.listNotices.mockResolvedValue([notice()]);
    render(NoticeEditor);
    expect(await screen.findByTestId('notice-us-biometric-release')).toHaveTextContent(
      'US release'
    );
    expect(screen.getByText('Original text').tagName).toBe('PRE');
  });

  it('saves the operator text under a new version', async () => {
    api.listNotices.mockResolvedValue([notice()]);
    api.setNotice.mockResolvedValue(notice({ version: '2', source: 'operator', markdown: 'Mine' }));
    render(NoticeEditor);
    await fireEvent.click(await screen.findByText('privacyData.notices.edit'));
    const [version] = screen.getAllByRole('textbox') as HTMLInputElement[];
    await fireEvent.input(version!, { target: { value: '2' } });
    await fireEvent.click(screen.getByText('common.save'));
    await waitFor(() =>
      expect(api.setNotice).toHaveBeenCalledWith('us-biometric-release', '2', 'Original text')
    );
    expect(await screen.findByText('privacyData.notices.sourceOperator')).toBeInTheDocument();
  });

  it('says so when the version number was already used with other text', async () => {
    api.listNotices.mockResolvedValue([notice()]);
    api.setNotice.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'version_exists' } } },
    });
    render(NoticeEditor);
    await fireEvent.click(await screen.findByText('privacyData.notices.edit'));
    const [version] = screen.getAllByRole('textbox') as HTMLInputElement[];
    await fireEvent.input(version!, { target: { value: '1' } });
    await fireEvent.click(screen.getByText('common.save'));
    expect(await screen.findByText('privacyData.error.versionExists')).toBeInTheDocument();
  });

  it('restores the built-in text of an operator notice and reloads the list', async () => {
    api.listNotices
      .mockResolvedValueOnce([notice({ source: 'operator' })])
      .mockResolvedValueOnce([notice()]);
    api.clearNotice.mockResolvedValue(undefined);
    render(NoticeEditor);
    await fireEvent.click(await screen.findByText('privacyData.notices.useBuiltIn'));
    await waitFor(() => expect(api.clearNotice).toHaveBeenCalledWith('us-biometric-release'));
    await waitFor(() => expect(screen.queryByText('privacyData.notices.useBuiltIn')).toBeNull());
  });
});
