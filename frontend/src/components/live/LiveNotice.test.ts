import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveNotice from '$components/live/LiveNotice.svelte';
import type { LiveFailure } from '$stores/live/liveSession';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

type Reason = 'live_slots' | 'vram' | 'model_loading';

const refused = (reason: Reason, retryAfterMs = 0): LiveFailure => ({
  kind: 'busy',
  reason,
  retryAfterMs,
});

const TITLE: Record<Reason, RegExp> = {
  live_slots: /all live transcription slots are busy/i,
  vram: /no free capacity for another live session/i,
  model_loading: /model is still loading/i,
};
const NEXT_STEP: Record<Reason, RegExp> = {
  live_slots: /every live slot.*try again shortly.*record now/i,
  vram: /graphics memory is full.*try again later.*upload the recording/i,
  model_loading: /under a minute.*try again shortly/i,
};

describe.each(['live_slots', 'vram', 'model_loading'] as const)(
  'LiveNotice, busy for %s',
  (reason) => {
    it('says in plain words what is full and what to do next', () => {
      render(LiveNotice, { props: { failure: refused(reason) } });
      const notice = screen.getByTestId('live-notice');
      expect(notice).toHaveTextContent(TITLE[reason]);
      expect(notice).toHaveTextContent(NEXT_STEP[reason]);
      for (const other of Object.keys(TITLE) as Reason[]) {
        if (other !== reason) expect(notice).not.toHaveTextContent(TITLE[other]);
      }
    });

    it('offers to try again, and to record now and transcribe after', async () => {
      const retry = vi.fn();
      const recordonly = vi.fn();
      render(LiveNotice, { props: { failure: refused(reason) }, events: { retry, recordonly } });
      await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
      await fireEvent.click(screen.getByRole('button', { name: 'Record now, transcribe after' }));
      expect(retry).toHaveBeenCalledTimes(1);
      expect(recordonly).toHaveBeenCalledTimes(1);
    });

    it('holds Try again back for the retry hint the engine sent', () => {
      render(LiveNotice, { props: { failure: refused(reason, 8000) } });
      expect(screen.getByRole('button', { name: 'Try again in 8 s' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Record now, transcribe after' })).toBeEnabled();
    });
  }
);
