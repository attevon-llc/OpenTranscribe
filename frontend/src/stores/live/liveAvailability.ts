/**
 * Whether live transcription is offered at all: some engine is installed and its licence is
 * accepted (`GET /api/live/engines`). The navbar and the recorder show their live entry only
 * then; a failed read hides it rather than offering something that cannot start.
 */
import { writable } from 'svelte/store';
import { LiveApi } from '$lib/api/live';

export const liveAvailable = writable(false);

export async function loadLiveAvailability(): Promise<void> {
  try {
    const engines = await LiveApi.listEngines();
    liveAvailable.set(engines.some((e) => e.installed && e.licence_accepted));
  } catch {
    liveAvailable.set(false);
  }
}
