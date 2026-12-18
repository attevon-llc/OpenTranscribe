<script lang="ts">
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import Badge from '$components/ui/Badge.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import { fetchEngineRoles, type EngineRoleStatus } from '$lib/api/engineRoles';
  import { engineRoleLabel } from '$lib/fileStatus/waiting';

  let roles: EngineRoleStatus[] = [];
  let failed = false;

  async function load(): Promise<void> {
    try {
      roles = await fetchEngineRoles();
      failed = false;
    } catch (err: unknown) {
      console.error('Error loading engine role health:', err);
      failed = true;
    }
  }

  onMount(() => {
    void load();
  });

  function stateLabel(role: EngineRoleStatus): string {
    const key = `engineRoles.state.${role.state}`;
    const label = $t(key);
    return label === key ? role.state_display : label;
  }
</script>

<SettingsCard title={$t('engineRoles.title')} description={$t('engineRoles.description')}>
  {#if failed}
    <Banner tone="error">{$t('engineRoles.loadFailed')}</Banner>
  {:else if roles.length > 0}
    <div class="table-container">
      <table class="data-table">
        <thead>
          <tr>
            <th>{$t('engineRoles.colRole')}</th>
            <th>{$t('engineRoles.colState')}</th>
            <th class="num">{$t('engineRoles.colWaiting')}</th>
          </tr>
        </thead>
        <tbody>
          {#each roles as role (role.role)}
            <tr>
              <td>
                <span class="role-name">{engineRoleLabel($t, role.role, role.label)}</span>
                <code class="role-key" dir="ltr">{role.role}</code>
              </td>
              <td>
                <Badge variant={role.ready ? 'success' : role.waiting > 0 ? 'error' : 'warning'}>
                  {stateLabel(role)}
                </Badge>
                {#if role.detail}
                  <span class="role-detail" dir="auto" title={role.detail}>{role.detail}</span>
                {/if}
              </td>
              <td class="num" dir="ltr">{role.waiting}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</SettingsCard>

<style>
  .table-container {
    overflow-x: auto;
  }

  .data-table {
    inline-size: 100%;
    border-collapse: collapse;
    font-size: var(--settings-help-size);
  }

  .data-table th,
  .data-table td {
    padding-block: var(--space-2);
    padding-inline: var(--space-3);
    border-block-end: 1px solid var(--border-color);
    text-align: start;
    vertical-align: top;
  }

  .data-table .num {
    text-align: end;
  }

  .role-name {
    display: block;
    color: var(--text-color);
  }

  .role-key,
  .role-detail {
    display: block;
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }

  .role-detail {
    margin-block-start: var(--space-1);
    max-inline-size: var(--measure-prose);
    overflow-wrap: anywhere;
  }
</style>
