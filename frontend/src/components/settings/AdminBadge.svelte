<script lang="ts">
  import { t } from '$stores/app/locale';
</script>

<span class="admin-badge">{$t('settings.sharing.adminBadge')}</span>

<style>
  .admin-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px var(--space-1-5);
    border-radius: var(--radius-xl);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.5px;
    background: rgba(var(--warning-color-rgb), 0.12);
    color: var(--warning-text);
  }

  :global([data-theme='dark']) .admin-badge {
    background: rgba(var(--warning-color-rgb), 0.2);
  }
</style>
