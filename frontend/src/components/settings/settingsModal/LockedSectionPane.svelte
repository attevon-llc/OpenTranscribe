<script lang="ts">
  import SettingsSectionShell from '$components/settings/modal/SettingsSectionShell.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { t } from '$stores/locale';

  /** The tier the section needs. */
  export let requires: 'admin' | 'super_admin' | undefined;
</script>

<!-- A deep link (or a demotion mid-session) can land on a section this
     user may not open. Say so explicitly — the old behaviour was to
     render nothing, which looked like a broken blank pane. -->
<SettingsSectionShell>
  <EmptyState
    icon="lock"
    title={requires === 'super_admin'
      ? $t('settings.permission.superAdminTitle')
      : $t('settings.permission.adminTitle')}
    description={requires === 'super_admin'
      ? $t('settings.permission.superAdminMessage')
      : $t('settings.permission.adminMessage')}
  />
</SettingsSectionShell>
