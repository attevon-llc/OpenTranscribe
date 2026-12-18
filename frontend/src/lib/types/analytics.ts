import type { components } from '$lib/api/generated/openapi';

/**
 * Conversation analytics computed by the backend for one transcribed file: every key present,
 * `talk_time.by_speaker` ranked most talk time first with each speaker's share.
 */
export type OverallAnalytics = components['schemas']['OverallAnalytics'];
