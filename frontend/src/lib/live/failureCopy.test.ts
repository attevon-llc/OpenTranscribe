import { describe, expect, it } from 'vitest';
import { failureCopy, retryAfterSeconds } from '$lib/live/failureCopy';
import type { LiveFailure } from '$stores/live/liveSession';

const busy = (reason: 'live_slots' | 'vram' | 'model_loading', retryAfterMs = 0): LiveFailure => ({
  kind: 'busy',
  reason,
  retryAfterMs,
});

describe('failureCopy for a refused or busy session', () => {
  it('words each busy reason differently, so the user learns what is actually full', () => {
    const titles = (['live_slots', 'vram', 'model_loading'] as const).map(
      (reason) => failureCopy(busy(reason)).titleKey
    );
    expect(new Set(titles).size).toBe(3);
  });

  it('gives every busy reason its own hint with the next step', () => {
    expect(failureCopy(busy('live_slots')).hintKey).toBe('live.busy.slotsHint');
    expect(failureCopy(busy('vram')).hintKey).toBe('live.busy.vramHint');
    expect(failureCopy(busy('model_loading')).hintKey).toBe('live.busy.modelLoadingHint');
  });

  it('keeps the slot wording for a 503 from the session API', () => {
    expect(failureCopy({ kind: 'no_slot', retryAfterS: 5 })).toMatchObject({
      titleKey: failureCopy(busy('live_slots')).titleKey,
      hintKey: failureCopy(busy('live_slots')).hintKey,
    });
  });

  it('keeps no recording to offer: nothing was captured for a refused session', () => {
    expect(failureCopy(busy('vram')).offersBackup).toBe(false);
  });

  it('counts down from the engine hint, rounded up, and not at all without one', () => {
    expect(retryAfterSeconds(busy('vram', 2500))).toBe(3);
    expect(retryAfterSeconds(busy('vram', 0))).toBeNull();
  });
});

describe('failureCopy for an engine error', () => {
  const engineError = (code: string): LiveFailure => ({
    kind: 'engine_error',
    code,
    message: 'english for logs',
  });

  it('names the language refusal and keeps the recovery dialog away: nothing was recorded', () => {
    const copy = failureCopy(engineError('engine_language'));
    expect(copy.titleKey).toBe('live.error.engineLanguage');
    expect(copy.offersBackup).toBe(false);
  });

  it('keeps the generic wording, and the backup, for an error mid-session', () => {
    expect(failureCopy(engineError('asr_failed'))).toMatchObject({
      titleKey: 'live.error.engine',
      offersBackup: true,
    });
  });
});
