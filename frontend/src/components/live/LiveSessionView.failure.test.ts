import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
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

function toLive() {
  dispatchLive({ type: 'start_requested' });
  dispatchLive({ type: 'session_created', session });
  dispatchLive({ type: 'frame', frame: ready });
}

const fatal = (code: string, message: string) =>
  dispatchLive({
    type: 'frame',
    frame: { type: 'error', seq: 3, t: 3, code, message, fatal: true } as never,
  });

beforeEach(() => {
  liveSession.set(idleLiveSession());
  Element.prototype.scrollTo = vi.fn();
});

describe('LiveSessionView after a fatal engine error', () => {
  it('names the engine error in the recovery dialog instead of "Connection lost"', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'backup_ready', backup: new Blob(['x']) });
    fatal('asr_failed', 'decoder stopped');
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent(/live engine reported an error/i);
    expect(dialog).toHaveTextContent('decoder stopped');
    expect(dialog).not.toHaveTextContent(/connection lost/i);
  });

  it('shows a language refusal on the setup card, with no recovery dialog', async () => {
    render(LiveSessionView);
    toLive();
    fatal('engine_language', 'x');
    expect(await screen.findByTestId('live-notice')).toHaveTextContent(
      /cannot transcribe the chosen language/i
    );
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });
});
