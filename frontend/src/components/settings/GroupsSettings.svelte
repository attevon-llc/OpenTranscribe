<script lang="ts">
  import { t } from '$stores/app/locale';
  import GroupsOverview from '$components/groups/GroupsOverview.svelte';
</script>

<div class="groups-settings">
  <h3 class="section-title">{$t('groups.title')}</h3>
  <p class="section-description">{$t('groups.settingsDescription')}</p>
  <GroupsOverview />
</div>

<style>
  .groups-settings {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .section-title {
    font-size: var(--settings-section-title-size);
    font-weight: var(--font-weight-semibold);
    line-height: var(--line-height-tight);
    color: var(--text-color);
    margin: 0;
  }

  .section-description {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin: 0;
    line-height: var(--line-height-snug);
  }
</style>
