<!--
  LegalSettings.svelte — read-only list of the versioned legal documents, the
  operator's own acknowledgment state, (admin+) the acknowledgment record and (super_admin)
  the requirement to accept documents before processing (LegalProcessingGateCard).
-->
<script lang="ts">
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import { formatDateTime } from '$lib/utils/formatting';
  import { onMount } from 'svelte';
  import { t, locale } from '$stores/locale';
  import LegalDocumentViewer from '$components/legal/LegalDocumentViewer.svelte';
  import RegistryFields from '$components/settings/RegistryFields.svelte';
  import LegalProcessingGateCard from '$components/settings/LegalProcessingGateCard.svelte';
  import LegalOrgAcceptance from '$components/settings/LegalOrgAcceptance.svelte';
  import CursorPager from '$components/ui/CursorPager.svelte';
  import {
    currentCursor,
    firstPage,
    hasPrevious,
    nextPage,
    pageNumber,
    previousPage,
    type CursorPages,
  } from '$lib/paging/cursorPages';
  import {
    OPERATOR_ACK_KEY,
    listLegalDocuments,
    listLegalAcknowledgments,
    type LegalDocumentSummary,
    type LegalAcknowledgment,
  } from '$lib/api/legal';

  export let isAdmin = false;
  export let isSuperAdmin = false;
  /** The request acts in an organization as its admin (managed edition only). */
  export let isOrgAdmin = false;

  let docs: LegalDocumentSummary[] = [];
  let acks: LegalAcknowledgment[] = [];
  let ackPages: CursorPages = firstPage();
  let ackNextCursor: string | null = null;
  let ackLoading = false;
  let viewerKey = '';
  let viewerOpen = false;

  $: operatorDoc = docs.find((d) => d.key === OPERATOR_ACK_KEY);

  async function loadDocs() {
    try {
      docs = await listLegalDocuments();
    } catch (err) {
      console.error('Error loading legal documents:', err);
    }
  }

  const ACK_PAGE_SIZE = 50;

  async function loadAcks(target: CursorPages = ackPages) {
    ackLoading = true;
    try {
      const page = await listLegalAcknowledgments({
        limit: ACK_PAGE_SIZE,
        cursor: currentCursor(target),
      });
      acks = page.items;
      ackNextCursor = page.next_cursor;
      ackPages = target;
    } catch (err) {
      console.error('Error loading legal acknowledgments:', err);
    } finally {
      ackLoading = false;
    }
  }

  onMount(() => {
    void (async () => {
      await loadDocs();
      if (isAdmin) await loadAcks();
    })();
  });

  function open(key: string) {
    viewerKey = key;
    viewerOpen = true;
  }

  const fmt = (iso: string | null) => formatDateTime(iso, '', $locale);
  const REGISTRY_NAMES = ['ABUSE_CONTACT_EMAIL'];
</script>

<p class="legal-note">{$t('legal.settings.officialText')}</p>

<RegistryFields names={REGISTRY_NAMES} />

<ul class="legal-list" data-testid="legal-doc-list">
  {#each docs as doc (doc.key)}
    <li class="legal-row">
      <div class="legal-row-main">
        <strong>{doc.title}</strong>
        <span class="legal-row-meta">{$t('legal.viewer.version', { version: doc.version })}</span>
        <span class="legal-badge" class:draft={doc.status === 'draft'} data-testid="legal-status">
          {doc.status === 'draft' ? $t('legal.draftBadge') : doc.status}
        </span>
      </div>
      <button class="btn btn-secondary" on:click={() => open(doc.key)}>
        {$t('legal.settings.read')}
      </button>
    </li>
  {/each}
</ul>

{#if isSuperAdmin && operatorDoc}
  <div class="legal-callout" data-testid="legal-own-ack">
    {#if operatorDoc.acknowledged}
      {$t('legal.settings.ownAcknowledged', { date: fmt(operatorDoc.acknowledged_at) })}
    {:else}
      {$t('legal.settings.ownNotAcknowledged')}
    {/if}
  </div>
{/if}

{#if isSuperAdmin}
  <LegalProcessingGateCard />
{/if}

{#if isOrgAdmin}
  <LegalOrgAcceptance {docs} on:accepted={loadDocs} />
{/if}

{#if isAdmin}
  <SettingsCard title={$t('legal.settings.ackTitle')}>
    {#if acks.length}
      <div class="legal-table-wrap">
        <table class="legal-table" data-testid="legal-ack-table">
          <thead>
            <tr>
              <th>{$t('legal.settings.colUser')}</th>
              <th>{$t('legal.settings.colDocument')}</th>
              <th>{$t('legal.settings.colVersion')}</th>
              <th>{$t('legal.settings.colFingerprint')}</th>
              <th>{$t('legal.settings.colDate')}</th>
            </tr>
          </thead>
          <tbody>
            {#each acks as ack, i (`${i}|${ack.key}|${ack.version}|${ack.accepted_at}`)}
              <tr>
                <td>
                  {#if ack.user_email}
                    {ack.user_email}
                  {:else}
                    <span class="legal-erased" data-testid="legal-erased">
                      {$t('legal.retention.erasedRecord')}
                    </span>
                  {/if}
                </td>
                <td>{ack.key}</td>
                <td>{ack.version}</td>
                <td title={ack.sha256}>{ack.sha256.slice(0, 12)}</td>
                <td>{fmt(ack.accepted_at)}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {:else}
      <p class="legal-note">{$t('legal.settings.noAcks')}</p>
    {/if}
    <CursorPager
      page={pageNumber(ackPages)}
      hasPrevious={hasPrevious(ackPages)}
      hasNext={ackNextCursor !== null}
      loading={ackLoading}
      onprevious={() => loadAcks(previousPage(ackPages))}
      onnext={() => ackNextCursor && loadAcks(nextPage(ackPages, ackNextCursor))}
    />
  </SettingsCard>
{/if}

<LegalDocumentViewer isOpen={viewerOpen} docKey={viewerKey} onClose={() => (viewerOpen = false)} />

<style>
  .legal-note {
    margin: 0 0 var(--space-3);
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }

  .legal-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin: 0 0 var(--space-4);
    padding: 0;
    list-style: none;
  }

  .legal-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-3-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--bg-secondary);
  }

  .legal-row-main {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5) var(--space-3);
  }

  .legal-row-meta {
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }

  .legal-badge {
    padding: var(--space-0-5) var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-pill);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-medium);
  }

  .legal-badge.draft {
    border-color: var(--warning-color);
    background-color: rgba(var(--warning-color-rgb), 0.12);
  }

  .legal-callout {
    margin-block-end: var(--space-4);
    padding: var(--space-2-5) var(--space-3-5);
    border: 1px solid var(--border-color);
    border-inline-start-width: 4px;
    border-radius: var(--radius-lg);
    background-color: var(--bg-secondary);
  }

  .legal-erased {
    color: var(--text-secondary);
    font-style: italic;
  }

  .legal-table-wrap {
    overflow-x: auto;
  }

  .legal-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--settings-help-size);
  }

  .legal-table th,
  .legal-table td {
    padding: var(--space-1-5) var(--space-2-5);
    border-block-end: 1px solid var(--border-color);
    text-align: start;
  }
</style>
