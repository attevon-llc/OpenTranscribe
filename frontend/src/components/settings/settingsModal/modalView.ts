/**
 * What the Settings modal shows, derived from who is looking: the section the content pane
 * renders (`effectiveSectionFor`) and the sidebar and search-visible section lists
 * (`buildModalSections`). Pure functions of the capability state, roles and badge counts.
 */
import type { CapabilitiesState } from '$stores/capabilities';
import type { SettingsSection } from '$stores/settingsModalStore';
import { buildSidebarSections, capOn } from '$lib/settings/sidebarSections';
import { buildVisibleSections } from '$lib/settings/settingsSearch';
import type { SectionAccess } from '$lib/settings/sectionCapabilities';
import { sidebarRowFor } from '$lib/settings/sectionAliases';

/**
 * The modal's default landing section is 'system-statistics'. The capabilities store is fail-open
 * until its fetch resolves, so where system.hardware_stats is disabled (cloud) that section is
 * briefly selected before the capabilities arrive and hide its nav entry. A local derived
 * fallback, rather than writing the correction back into settingsModalStore, avoids a cross-store
 * update landing in the same reactive flush as the capabilities change. A no-op for self-host.
 * Aliases highlight the row that now holds them.
 */
export function effectiveSectionFor(
  activeSection: SettingsSection,
  capState: CapabilitiesState
): string {
  return activeSection === 'system-statistics' &&
    capState.loaded &&
    !capOn(capState, 'system.hardware_stats')
    ? 'profile'
    : sidebarRowFor(activeSection);
}

interface ModalSectionInputs {
  t: (key: string) => string;
  capState: CapabilitiesState;
  isAdmin: boolean;
  isSuperAdmin: boolean;
  orgRole: string | undefined;
  tenancyMulti: boolean;
  supportRequestCount: number;
  pendingApprovalCount: number;
  hasTakedowns: boolean;
  legalAvailable: boolean;
  access: SectionAccess;
}

export function buildModalSections(input: ModalSectionInputs) {
  const { access, ...rest } = input;
  const sidebarSections = buildSidebarSections({
    ...rest,
    transcriptionAccess: access.transcription,
    speakerIdAccess: access.speakerId,
    dataAccess: access.data,
    privacyAccess: access.privacy,
  });
  const visibleSections = buildVisibleSections(input.t, sidebarSections, {
    isAdmin: input.isAdmin,
    isSuperAdmin: input.isSuperAdmin,
    transcriptionAccess: access.transcription,
    speakerIdAccess: access.speakerId,
    dataAccess: access.data,
    statusAccess: access.status,
    privacyAccess: access.privacy,
  });
  return { sidebarSections, visibleSections };
}
