import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import { dispatchLive, idleLiveSession, liveSession } from '$stores/live/liveSession';
import { toLive } from '$testMocks/liveSessionView';

vi.mock('$stores/app/locale', async () =>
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
vi.mock('$stores/privacy/privacyPolicy', () => ({ loadEffectivePrivacy: vi.fn(async () => null) }));

import LiveSessionView from '$components/live/LiveSessionView.svelte';

const degraded = (seq: number, what: string) => ({ seq, t: seq, type: 'degraded', what }) as never;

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

describe('LiveSessionView archive banners', () => {
  it('warns while the archive is delayed and offers the backup once part of it is lost', async () => {
    render(LiveSessionView);
    toLive();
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
    toLive();
    dispatchLive({ type: 'frame', frame: degraded(90, 'archive_delayed') });
    expect(await screen.findByTestId('live-archive-delayed')).toBeInTheDocument();
    dispatchLive({
      type: 'frame',
      frame: { seq: 91, t: 91, type: 'recovered', what: 'archive_delayed' } as never,
    });
    await waitFor(() => expect(screen.queryByTestId('live-archive-delayed')).toBeNull());
  });
});
