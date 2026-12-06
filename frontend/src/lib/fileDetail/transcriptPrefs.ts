/** Transcript reading preferences, remembered per device. */
import { createStoredFlag } from '$lib/utils/storedFlag';

/** The "Highlight words" toggle in the transcript header (plan F-a); on by default. */
export const highlightWords = createStoredFlag('opentr:highlightWords', true);
