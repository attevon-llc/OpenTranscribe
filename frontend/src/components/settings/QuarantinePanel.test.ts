import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());

vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import axiosInstance from '$lib/axios';
import { toastStore } from '$stores/app/toast';
import { get as readStore } from 'svelte/store';
import { settingsModalStore } from '$stores/settings/settingsModalStore';
import QuarantinePanel from './QuarantinePanel.svelte';
import { toRows } from './quarantineRows';

const get = vi.mocked(axiosInstance.get);
const post = vi.mocked(axiosInstance.post);

const orgRow = (over: Record<string, unknown> = {}) => ({
  uuid: 'file-own',
  filename: 'own.wav',
  title: null,
  owner_uuid: 'o1',
  owner_display: 'Olga Owner',
  quarantined_at: '2026-10-21T10:00:00Z',
  legal_hold: false,
  is_quarantined: true,
  takedown_origin: 'organization',
  can_release: true,
  quarantine_reason: 'policy 4.2',
  quarantined_by_display: 'Ada Admin',
  ...over,
});

// A takedown the operator placed: the server omits the reason and actor entirely.
const operatorRow = () => {
  const row = orgRow({
    uuid: 'file-op',
    filename: 'op.wav',
    takedown_origin: 'platform',
    can_release: false,
  });
  delete (row as Record<string, unknown>).quarantine_reason;
  delete (row as Record<string, unknown>).quarantined_by_display;
  return row;
};

const cursorOfCall = (index: number) =>
  (get.mock.calls[index]?.[1] as { params?: { cursor?: string } } | undefined)?.params?.cursor;

describe('QuarantinePanel, organization scope (issue #1253)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('reads only the organization endpoint, never the platform queue', async () => {
    get.mockResolvedValue({ data: { files: [orgRow()], limit: 50, next_cursor: null } } as never);

    render(QuarantinePanel, { scope: 'organization' });

    await waitFor(() => expect(screen.getByText('own.wav')).toBeInTheDocument());
    expect(get).toHaveBeenCalledTimes(1);
    expect(get.mock.calls[0][0]).toBe('/org-admin/files/quarantined');
    expect(screen.getByText('settings.quarantine.orgTitle')).toBeInTheDocument();
  });

  it('pages by cursor: Next sends the cursor it was given, Previous goes back to page one', async () => {
    get.mockImplementation(((_url: string, config?: { params?: { cursor?: string } }) =>
      Promise.resolve({
        data: config?.params?.cursor
          ? { files: [orgRow({ uuid: 'f-2', filename: 'two.wav' })], limit: 50, next_cursor: null }
          : {
              files: [orgRow({ uuid: 'f-1', filename: 'one.wav' })],
              limit: 50,
              next_cursor: 'cur-2',
            },
      })) as never);

    render(QuarantinePanel, { scope: 'organization' });
    await waitFor(() => expect(screen.getByText('one.wav')).toBeInTheDocument());
    expect(cursorOfCall(0)).toBeUndefined();

    await fireEvent.click(screen.getByTestId('cursor-pager-next'));
    await waitFor(() => expect(screen.getByText('two.wav')).toBeInTheDocument());
    expect(cursorOfCall(1)).toBe('cur-2');
    expect(screen.getByTestId('cursor-pager-next')).toBeDisabled();

    await fireEvent.click(screen.getByTestId('cursor-pager-previous'));
    await waitFor(() => expect(screen.getByText('one.wav')).toBeInTheDocument());
  });

  it('offers Release for the files the organization placed and shows who and why', async () => {
    get.mockResolvedValue({ data: { files: [orgRow()], limit: 50, next_cursor: null } } as never);

    render(QuarantinePanel, { scope: 'organization' });

    await waitFor(() => expect(screen.getByText('policy 4.2')).toBeInTheDocument());
    expect(screen.getByText('Ada Admin')).toBeInTheDocument();
    expect(screen.getByText('settings.quarantine.heldByOrganization')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'settings.quarantine.release' })).toBeEnabled();
  });

  it('shows an operator takedown without a Release button, a reason or an actor', async () => {
    get.mockResolvedValue({
      data: { files: [operatorRow()], limit: 50, next_cursor: null },
    } as never);

    render(QuarantinePanel, { scope: 'organization' });

    await waitFor(() => expect(screen.getByText('op.wav')).toBeInTheDocument());
    expect(screen.getByText('settings.quarantine.heldByOperator')).toBeInTheDocument();
    expect(screen.getByText('settings.quarantine.operatorHeldReason')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'settings.quarantine.release' })
    ).not.toBeInTheDocument();
    expect(screen.getByText('settings.quarantine.operatorOnlyRelease')).toBeInTheDocument();
  });

  it('releases through the organization endpoint and refetches', async () => {
    get.mockResolvedValue({ data: { files: [orgRow()], limit: 50, next_cursor: null } } as never);
    post.mockResolvedValue({ data: { uuid: 'file-own', is_quarantined: false } } as never);

    render(QuarantinePanel, { scope: 'organization' });
    const button = await screen.findByRole('button', { name: 'settings.quarantine.release' });
    await fireEvent.click(button);

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][0]).toBe('/org-admin/files/file-own/release');
    await waitFor(() => expect(toastStore.success).toHaveBeenCalled());
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('warns instead of reporting success when storage kept the media blocked', async () => {
    get.mockResolvedValue({ data: { files: [orgRow()], limit: 50, next_cursor: null } } as never);
    post.mockResolvedValue({
      data: {
        uuid: 'file-own',
        is_quarantined: false,
        presign_tag_cleared: false,
        media_revocation: {
          action: 'restore',
          complete: false,
          reason: 'tag_clear_failed',
          enforcement: null,
          missing_permissions: ['s3:PutObjectTagging'],
          exposure_seconds: null,
          objects: [],
        },
      },
    } as never);

    render(QuarantinePanel, { scope: 'organization' });
    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.quarantine.release' })
    );

    await waitFor(() =>
      expect(toastStore.warning).toHaveBeenCalledWith(
        'settings.quarantine.releaseRestoreIncomplete'
      )
    );
    expect(toastStore.success).not.toHaveBeenCalled();
  });

  it('refetches, and does not retry, when the release is refused', async () => {
    get.mockResolvedValue({ data: { files: [orgRow()], limit: 50, next_cursor: null } } as never);
    post.mockRejectedValue({
      response: { status: 403, data: { detail: { code: 'takedown_platform_origin' } } },
    });

    render(QuarantinePanel, { scope: 'organization' });
    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.quarantine.release' })
    );

    await waitFor(() => expect(toastStore.error).toHaveBeenCalled());
    expect(post).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledTimes(2);
  });
});

describe('QuarantinePanel, platform scope is unchanged', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('reads the platform endpoint and always offers Release', async () => {
    get.mockResolvedValue({
      data: {
        files: [
          {
            uuid: 'f1',
            filename: 'a.wav',
            title: null,
            owner_uuid: 'o',
            owner_email: 'owner@example.com',
            organization_uuid: null,
            quarantine_reason: 'dmca',
            quarantined_at: null,
            quarantined_by_email: 'op@example.com',
            legal_hold: true,
            is_quarantined: true,
            takedown_origin: 'platform',
          },
        ],
        limit: 50,
        next_cursor: null,
      },
    } as never);

    render(QuarantinePanel);

    await waitFor(() => expect(screen.getByText('owner@example.com')).toBeInTheDocument());
    expect(get.mock.calls[0][0]).toBe('/admin/files/quarantined');
    expect(screen.getByText('dmca')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'settings.quarantine.release' })).toBeEnabled();
  });
});

describe('QuarantinePanel notice records (issue #1254)', () => {
  const platformFile = (notices: unknown[]) => ({
    uuid: 'f1',
    filename: 'a.wav',
    title: null,
    owner_uuid: 'o',
    owner_email: 'owner@example.com',
    organization_uuid: null,
    quarantine_reason: 'dmca',
    quarantined_at: null,
    quarantined_by_email: 'op@example.com',
    legal_hold: true,
    is_quarantined: true,
    takedown_origin: 'platform',
    notices,
  });

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows one chip per notice covering the file, so a second notice is not hidden', async () => {
    get.mockResolvedValue({
      data: {
        files: [
          platformFile([
            { notice_uuid: 'n1', link_uuid: 'l1', notice_type: 'dmca', status: 'open' },
            { notice_uuid: 'n2', link_uuid: 'l2', notice_type: 'court_order', status: 'upheld' },
          ]),
        ],
        limit: 50,
        next_cursor: null,
      },
    } as never);

    render(QuarantinePanel);

    await waitFor(() => expect(screen.getByText('takedown.type.dmca')).toBeInTheDocument());
    expect(screen.getByText('takedown.type.court_order')).toBeInTheDocument();
    expect(screen.getByText('takedown.status.open')).toBeInTheDocument();
    expect(screen.getByText('takedown.status.upheld')).toBeInTheDocument();
  });

  it('the organization queue never shows notice records', async () => {
    get.mockResolvedValue({
      data: {
        files: [
          {
            ...orgRow(),
            notices: [{ notice_uuid: 'n1', link_uuid: 'l1', notice_type: 'dmca', status: 'open' }],
          },
        ],
        limit: 50,
        next_cursor: null,
      },
    } as never);
    render(QuarantinePanel, { scope: 'organization' });
    await waitFor(() => expect(screen.getByText('own.wav')).toBeInTheDocument());
    expect(screen.queryByText('takedown.type.dmca')).toBeNull();
    expect(screen.queryByText('takedown.status.open')).toBeNull();
  });
});

describe('toRows', () => {
  it('withholds the reason only for an operator takedown in the organization queue', () => {
    const [own, op] = toRows('organization', [orgRow(), operatorRow()] as never);
    expect(own.reasonWithheld).toBe(false);
    expect(own.canRelease).toBe(true);
    expect(op.reasonWithheld).toBe(true);
    expect(op.canRelease).toBe(false);
    expect(op.reason).toBeNull();
    expect(op.by).toBeNull();
  });

  it('never withholds anything from the operator itself', () => {
    const [row] = toRows('platform', [
      {
        uuid: 'f',
        filename: 'f.wav',
        title: 'Title',
        owner_uuid: 'o',
        owner_email: 'o@example.com',
        organization_uuid: 'org',
        quarantine_reason: 'why',
        quarantined_at: null,
        quarantined_by_email: 'a@example.com',
        legal_hold: false,
        is_quarantined: true,
        takedown_origin: 'organization',
      },
    ] as never);
    expect(row).toMatchObject({ reasonWithheld: false, canRelease: true, reason: 'why' });
    expect(row.label).toBe('Title');
  });

  describe('quarantine versus legal hold wording', () => {
    it('explains that a takedown legal hold is not the Settings legal holds feature', async () => {
      get.mockResolvedValue({ data: { files: [], limit: 50, next_cursor: null } } as never);
      render(QuarantinePanel);

      expect(screen.getByTestId('quarantine-hold-help')).toHaveTextContent(
        'settings.quarantine.holdHelp'
      );
    });

    it('links the platform queue to Settings > Legal holds', async () => {
      get.mockResolvedValue({ data: { files: [], limit: 50, next_cursor: null } } as never);
      render(QuarantinePanel);

      await fireEvent.click(screen.getByTestId('quarantine-open-holds'));

      expect(readStore(settingsModalStore).activeSection).toBe('platform-holds');
    });

    it('offers no link from the organization queue, whose admins may lack that section', async () => {
      get.mockResolvedValue({ data: { files: [], limit: 50, next_cursor: null } } as never);
      render(QuarantinePanel, { scope: 'organization' });

      expect(screen.getByTestId('quarantine-hold-help')).toBeInTheDocument();
      expect(screen.queryByTestId('quarantine-open-holds')).toBeNull();
    });
  });
});
