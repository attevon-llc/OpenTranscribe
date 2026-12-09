/**
 * Which tabs the "Transcription" settings section offers.
 *
 * Transcription means turning speech into words: language, the model that transcribes,
 * the local model library, cloud providers and who may use them, vocabulary, and
 * accuracy tuning. Who spoke when lives in the separate Speaker Identification section
 * (`speakerIdentificationTabs`).
 *
 * The old single "Provider & Model" tab is four focused tabs:
 * - `tx-model`: what transcribes your uploads (a select over this server's model and the
 *   saved providers), the engine family, and this server's model. Everyone.
 * - `tx-library`: install, remove and switch this server's local models. Admins; locked
 *   for an admin who is not a super admin (every library route is super_admin).
 * - `tx-cloud`: saved cloud provider configurations and the add flow. Everyone, with
 *   `asr.user_providers`.
 * - `tx-policy`: which cloud providers users may choose, shared credentials. Admins;
 *   locked for an admin who is not a super admin (`/admin/asr-providers` is super_admin).
 *
 * A tab the user's tier cannot open is returned `locked` rather than dropped (the Settings
 * convention for a privilege the user merely lacks); a plain user never gets the two admin
 * tabs. A tab is absent when the deployment lacks its capability.
 */

export type TranscriptionTabId =
  | 'tx-language'
  | 'tx-model'
  | 'tx-library'
  | 'tx-cloud'
  | 'tx-policy'
  | 'tx-vocabulary'
  | 'tx-accuracy';

export interface TranscriptionTab {
  id: TranscriptionTabId;
  locked: boolean;
}

export interface TranscriptionAccess {
  isAdmin: boolean;
  isSuperAdmin: boolean;
  /** `transcription.prefs` capability. */
  prefsCap: boolean;
  /** `asr.user_providers` capability: bring-your-own cloud ASR providers. */
  asrCap: boolean;
  /** `asr.model_selection` capability: this server's local models. */
  modelSelectionCap: boolean;
  /** `vocab.user` capability. */
  vocabCap: boolean;
  /** A lite deployment has no local models (known once the ASR status is read). */
  lite?: boolean;
}

export function transcriptionTabs(access: TranscriptionAccess): TranscriptionTab[] {
  const tabs: TranscriptionTab[] = [];
  const locked = !access.isSuperAdmin;
  if (access.prefsCap) tabs.push({ id: 'tx-language', locked: false });
  if (access.asrCap || access.modelSelectionCap) tabs.push({ id: 'tx-model', locked: false });
  if (access.isAdmin && access.modelSelectionCap && !access.lite) {
    tabs.push({ id: 'tx-library', locked });
  }
  if (access.asrCap) tabs.push({ id: 'tx-cloud', locked: false });
  if (access.isAdmin && access.asrCap) tabs.push({ id: 'tx-policy', locked });
  if (access.vocabCap) tabs.push({ id: 'tx-vocabulary', locked: false });
  if (access.prefsCap) tabs.push({ id: 'tx-accuracy', locked: false });
  return tabs;
}

/** Whether the sidebar should list the section at all. */
export function transcriptionVisible(access: TranscriptionAccess): boolean {
  return transcriptionTabs(access).length > 0;
}

/**
 * The tab to show for a requested one: the request when it is openable, otherwise
 * the first openable tab, otherwise (every tab locked) the first tab so the pane
 * can explain the lock instead of rendering blank.
 */
export function resolveTranscriptionTab(
  requested: TranscriptionTabId,
  tabs: TranscriptionTab[]
): TranscriptionTabId | null {
  const wanted = tabs.find((tab) => tab.id === requested && !tab.locked);
  if (wanted) return wanted.id;
  return (tabs.find((tab) => !tab.locked) ?? tabs[0])?.id ?? null;
}
