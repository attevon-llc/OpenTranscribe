import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import type { LiveSessionCreated } from '$lib/api/live';
import { dispatchLive, idleLiveSession, liveSession } from '$stores/liveSession';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ plurals: true })
);
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$lib/i18n', () => ({ translateSpeakerLabel: (name: string) => name }));
vi.mock('$app/paths', () => ({ resolve: (p: string) => p }));
vi.mock('$lib/live/sessionController', () => ({
  startLive: vi.fn(),
  stopLive: vi.fn(async () => undefined),
  resetLive: vi.fn(async () => undefined),
  confirmSpeaker: vi.fn(),
  dismissSpeakerSuggestion: vi.fn(),
}));
vi.mock('$lib/api/live', async (orig) => ({
  ...(await orig<typeof import('$lib/api/live')>()),
  LiveApi: { listEngines: vi.fn(async () => []), recoverSession: vi.fn() },
}));
vi.mock('$lib/transcriptCore/announcer', () => ({
  createAnnouncer: () => ({ announce: vi.fn(), alert: vi.fn(), destroy: vi.fn() }),
}));
vi.mock('$lib/api/speakerClusters', () => ({ listProfiles: vi.fn(async () => []) }));
vi.mock('$lib/api/liveSpeakers', () => ({
  liveIdentityWriter: { listSpeakers: vi.fn(async () => []), nameSpeaker: vi.fn() },
}));
vi.mock('$stores/privacyPolicy', () => ({ loadEffectivePrivacy: vi.fn(async () => null) }));

import LiveSessionView from '$components/live/LiveSessionView.svelte';

const session: LiveSessionCreated = {
  session_uuid: 's-1',
  file_uuid: 'f-1',
  ws_url: '/engine/e/v1/live',
  subprotocol: 'ot-live.v1',
  token: 't',
  token_expires_at: '2026-12-06T12:00:00Z',
  engine_id: 'e',
  engines_available: ['parakeet'],
  identity_display: 'name_unconfirmed',
  captions: 'live',
  max_duration_s: 7200,
};

const ready = {
  type: 'ready' as const,
  seq: 1,
  t: 0,
  session_uuid: 's-1',
  engine: 'parakeet' as const,
  engine_reason: 'requested',
  model: 'm',
  tick_ms: 160,
  commit_policy: 'local_agreement2' as const,
  latency_class: 'medium' as const,
  voiceprints: 'ready' as const,
  identity_display: 'name_unconfirmed' as const,
  captions: 'live' as const,
  limits: { max_s: 7200, max_frame_ms: 200, send_buffer_ms: 2000 },
};

const degraded = (seq: number, what: string) => ({ seq, t: seq, type: 'degraded', what }) as never;

beforeEach(() => {
  liveSession.set(idleLiveSession());
  Element.prototype.scrollTo = vi.fn();
});

describe('LiveSessionView archive banners', () => {
  it('warns while the archive is delayed and offers the backup once part of it is lost', async () => {
    render(LiveSessionView);
    dispatchLive({ type: 'start_requested' });
    dispatchLive({ type: 'session_created', session });
    dispatchLive({ type: 'frame', frame: ready });
    dispatchLive({ type: 'frame', frame: degraded(90, 'archive_delayed') });
    expect(await screen.findByTestId('live-archive-delayed')).toHaveTextContent(/delayed/i);
    expect(screen.queryByTestId('live-archive-lost')).toBeNull();
    dispatchLive({ type: 'frame', frame: degraded(91, 'archive_lost') });
    dispatchLive({ type: 'backup_ready', backup: new Blob(['x']) });
    expect(await screen.findByTestId('live-archive-lost')).toHaveTextContent(/could not be saved/i);
    expect(screen.queryByTestId('live-archive-delayed')).toBeNull();
    expect(screen.getByTestId('live-archive-download')).toBeEnabled();
  });

  it('drops the delayed warning once the archive has caught up', async () => {
    render(LiveSessionView);
    dispatchLive({ type: 'start_requested' });
    dispatchLive({ type: 'session_created', session });
    dispatchLive({ type: 'frame', frame: ready });
    dispatchLive({ type: 'frame', frame: degraded(90, 'archive_delayed') });
    expect(await screen.findByTestId('live-archive-delayed')).toBeInTheDocument();
    dispatchLive({
      type: 'frame',
      frame: { seq: 91, t: 91, type: 'recovered', what: 'archive_delayed' } as never,
    });
    await waitFor(() => expect(screen.queryByTestId('live-archive-delayed')).toBeNull());
  });
});
