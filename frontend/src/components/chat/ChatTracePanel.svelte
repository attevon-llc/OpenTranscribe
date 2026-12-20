<!--
  ChatTracePanel.svelte — the collapsible query-execution trace (GH #514).

  ⚠️ `position: fixed`, NOT a third grid column. `.chat-page` is a two-column
  grid whose message column is independently centred at 52rem, so any grid track
  added here shrinks the answer — and "does not reflow the answer when it opens"
  is a requirement, not a preference. Escaping the grid box is the only
  mechanism that satisfies it, and it is what `NotificationsPanel` already does.

  Non-modal on purpose: this is an inspector meant to stay open while you read,
  like devtools, so there is no focus trap, no click-outside dismissal and no
  backdrop on desktop.

  ⚠️ Escape must stopPropagation. The page-level Escape handler CANCELS an
  in-flight generation, so without this, closing the panel would abort the answer.

  ⚠️ RTL: pinned to `inset-inline-end`. It used to be a physical `right: 0` in both
  directions, but the conversation sidebar sits at inline-start (the right edge in
  RTL), so the panel covered the sidebar and "New chat" (UI-pass finding R1). The
  panel and the page's reserved padding both use the inline-end side so they mirror
  together.
-->
<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import { t } from '$stores/locale';
  import type { TraceState } from '$lib/chat/traceTree';
  import { flattenTrace } from '$lib/chat/traceTree';
  import { RevealPacer } from '$lib/chat/revealPacer';
  import { escapeKey } from '$lib/actions/escapeKey';
  import ChatTraceTree from './ChatTraceTree.svelte';

  export let open = false;
  export let trace: TraceState | undefined = undefined;
  export let streaming = false;
  /** The turn this trace belongs to; a change resets the pacer. */
  export let turnId: string | null = null;
  /** True once the turn errored before any stage ran. */
  export let failedEarly = false;
  /** True when the turn deliberately searched no recordings. */
  export let contextOff = false;
  /**
   * Whether the conversation has any turn at all.
   *
   * Defaults to `true` so every existing call site keeps its current copy; the
   * page passes the real value. Without it, opening the panel on a brand-new
   * thread claims the trace "was not stored" for a question nobody asked.
   */
  export let hasTurn = true;
  const dispatch = createEventDispatcher<{ close: void }>();

  let reducedMotion = false;
  let pacer = new RevealPacer();
  let visible: ReadonlySet<string> = new Set();
  let ticker: ReturnType<typeof setInterval> | undefined;
  let lastTurnId: string | null = null;

  onMount(() => {
    // `prefers-reduced-motion` needs handling in JS as well as CSS: the global
    // rule in animations.css collapses CSS durations, but it cannot reach the
    // reveal pacer, which is plain JavaScript.
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    const apply = (matches: boolean) => {
      reducedMotion = matches;
      pacer = new RevealPacer({ reducedMotion: matches });
      visible = new Set();
    };
    apply(query.matches);
    const onChange = (event: MediaQueryListEvent) => apply(event.matches);
    query.addEventListener('change', onChange);

    ticker = setInterval(() => {
      const released = pacer.tick();
      if (released.length) visible = new Set(pacer.visible);
    }, 25);

    return () => {
      query.removeEventListener('change', onChange);
      if (ticker) clearInterval(ticker);
    };
  });

  // A new turn starts a clean reveal; without this the previous turn's nodes
  // stay "already revealed" and the new tree appears fully-formed.
  function resetForNewTurn(id: string | null) {
    if (id === lastTurnId) return;
    lastTurnId = id;
    pacer.reset();
    visible = new Set();
  }

  $: resetForNewTurn(turnId);

  $: nodes = flattenTrace(trace);
  $: pacer.offer(nodes.map((node) => ({ key: node.key, parent: node.nodeId })));

  // The turn is over: release whatever is still queued rather than trailing it.
  $: if (!streaming && nodes.length) {
    const rest = pacer.finish();
    if (rest.length) visible = new Set(pacer.visible);
  }

  $: hasNodes = nodes.length > 0;
  // Always a string — it is only read in the `{:else}` branch, and returning
  // `null` there would only force a non-null assertion at the call site.
  //
  // The five states are deliberately distinct copy: "nothing has been asked
  // yet", "this turn failed before step 1", "context was off for this turn",
  // "waiting" and "traces are not stored" are five different facts, and
  // collapsing them would make a legitimately empty panel read as a bug.
  //
  // `noTurnYet` is checked FIRST because a thread with no turns satisfies none
  // of the others in any meaningful way — telling someone their trace "was not
  // stored" for a question they have not asked is simply wrong.
  $: emptyKey = !hasTurn
    ? 'chat.trace.empty.noTurnYet'
    : failedEarly
      ? 'chat.trace.empty.failedEarly'
      : contextOff
        ? 'chat.trace.empty.contextOff'
        : streaming
          ? 'chat.trace.empty.waiting'
          : 'chat.trace.empty.notStored';
</script>

{#if open}
  <!--
    `<aside>` already carries the `complementary` role implicitly, so spelling it
    out is redundant. `tabindex="-1"` makes the region programmatically
    focusable — which is what lets a container-scoped Escape handler be a real
    keyboard affordance rather than a listener stranded on inert markup.
  -->
  <aside
    class="trace-panel"
    tabindex="-1"
    aria-label={$t('chat.trace.title')}
    data-testid="chat-trace-panel"
    use:escapeKey={{ enabled: open, onEscape: () => dispatch('close') }}
  >
    <header class="trace-header">
      <h2 class="trace-title">{$t('chat.trace.title')}</h2>
      <!-- Sets expectations before a defect does. This panel reports on a
           retrieval pipeline that is itself under active development (#461), so
           a stage can legitimately read oddly while the thing it describes is
           being changed. The `title` carries the detail rather than spending
           header width on it. -->
      <span class="trace-beta" title={$t('chat.trace.betaTitle')} data-testid="chat-trace-beta">
        {$t('chat.trace.beta')}
      </span>
      {#if streaming}
        <span class="trace-live" data-testid="chat-trace-live">{$t('chat.trace.live')}</span>
      {/if}
      <button
        type="button"
        class="trace-close"
        on:click={() => dispatch('close')}
        aria-label={$t('chat.trace.close')}
      >
        <svg
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          aria-hidden="true"
        >
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </header>

    {#if trace?.truncated}
      <!-- Never dismissible: a shortened tree that does not say so is a trace
           that lies about what ran, which is the failure this panel exists for. -->
      <p class="trace-truncated" data-testid="chat-trace-truncated">
        {$t('chat.trace.truncated')}
      </p>
    {/if}

    <div class="trace-body">
      {#if hasNodes}
        <ChatTraceTree nodes={trace?.roots ?? []} {streaming} {reducedMotion} {visible} />
      {:else}
        <p class="trace-empty" data-testid="chat-trace-empty">{$t(emptyKey)}</p>
      {/if}
    </div>
  </aside>
{/if}

<style>
  .trace-panel {
    position: fixed;
    top: var(--content-top);
    inset-inline-end: 0;
    bottom: 0;
    z-index: calc(var(--z-sticky) + 15);
    display: flex;
    flex-direction: column;
    width: min(24rem, 92vw);
    border-inline-start: 1px solid var(--border-color);
    background-color: var(--surface-color);
    box-shadow: var(--shadow-lg);
  }

  .trace-header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-3-5);
    border-bottom: 1px solid var(--border-color);
  }

  .trace-title {
    margin: 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  /* Deliberately quieter than `.trace-live`: an outlined neutral chip, not a
     coloured one. It is a standing caveat, and a permanent badge competing with
     the live indicator would train people to stop reading both. `help` cursor
     is what advertises that the title carries more. */
  .trace-beta {
    padding: var(--space-hairline) var(--space-1-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-pill);
    color: var(--text-secondary);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    cursor: help;
    white-space: nowrap;
  }

  .trace-live {
    padding: var(--space-hairline) var(--space-1-5);
    border-radius: var(--radius-pill);
    background-color: rgba(var(--primary-color-rgb), 0.14);
    color: var(--primary-on-surface);
    font-size: var(--font-size-2xs);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  .trace-close {
    margin-inline-start: auto;
    display: inline-flex;
    padding: var(--space-1);
    border: none;
    border-radius: var(--radius-md);
    background: none;
    color: var(--text-secondary);
    cursor: pointer;
  }

  .trace-close:hover {
    background-color: var(--background-secondary);
    color: var(--text-color);
  }

  .trace-truncated {
    margin: 0;
    padding: var(--space-2) var(--space-3-5);
    border-bottom: 1px solid var(--border-color);
    color: var(--text-secondary);
    font-size: var(--font-size-xs);
    background: rgba(var(--primary-color-rgb), 0.06);
  }

  .trace-body {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--space-2-5) var(--space-3-5) var(--space-5);
  }

  .trace-empty {
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    line-height: 1.5;
  }

  @media (max-width: 900px) {
    .trace-panel {
      width: 100vw;
    }
  }
</style>
