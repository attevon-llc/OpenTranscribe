<script lang="ts">
  /**
   * Where a connection sends transcript text: on this network, or to a cloud provider (plan
   * section 9.5). The classification is the SERVER's (`egress` on the connection, from the
   * redaction guard, which resolves host names and fails closed); this only shows it, so the
   * client can never relabel a remote connection as local. The word is always in the badge, so
   * the state never rests on colour alone; the sentence under it says what happens to the text.
   */
  import Badge from '$components/ui/Badge.svelte';
  import { t } from '$stores/app/locale';

  export let egress: 'local' | 'remote' | null | undefined = null;
  /** Print the explanatory sentence under the badge (cards); tooltip only otherwise (task rows). */
  export let showNote = false;

  $: label =
    egress === 'local' ? $t('llm.connections.egress.local') : $t('llm.connections.egress.remote');
  $: note =
    egress === 'local'
      ? $t('llm.connections.egress.localNote')
      : $t('llm.connections.egress.remoteNote');
</script>

{#if egress}
  <span class="egress" data-egress={egress}>
    <Badge variant={egress === 'local' ? 'success' : 'info'} size="md" title={note}>{label}</Badge>
    {#if showNote}
      <span class="note">{note}</span>
    {/if}
  </span>
{/if}

<style>
  .egress {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .note {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
