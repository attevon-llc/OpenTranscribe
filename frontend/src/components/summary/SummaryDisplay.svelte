<script lang="ts">
  import SanitizedHtml from '$components/ui/SanitizedHtml.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import type { MajorTopic, SummaryData, SummaryTemplateStamp } from '$lib/types/summary';
  import TopicsList from './TopicsList.svelte';
  import { t } from '$stores/locale';
  import { escapeHtml } from '$lib/utils/sanitizeHtml';
  import { isRecord } from '$lib/utils/typeGuards';
  import { orderedSections, type SummarySection } from '$lib/utils/summarySections';

  export let summary: SummaryData;
  export let searchQuery: string = '';
  export let currentMatchIndex: number = 0;
  // From `GET /files/{uuid}/summary`: the template was edited after this summary was made.
  // Disclosed only; nothing regenerates (plan decision D10).
  export let templateOutdated: boolean | null = null;

  interface ActionView {
    text: string;
    owner: string;
    dueDate: string;
    priority: string;
  }
  interface SpeakerView {
    name: string;
    role: string;
    talkTime: number | null;
    points: string[];
  }
  // One block per summary section, in `orderedSections` order. Every string is HTML-escaped and
  // search-highlighted when built, so a block renders the same with or without a query.
  type View =
    | { kind: 'text'; key: string; html: string }
    | { kind: 'decisions'; key: string; items: string[] }
    | { kind: 'followups'; key: string; items: string[] }
    | { kind: 'actions'; key: string; items: ActionView[] }
    | { kind: 'speakers'; key: string; items: SpeakerView[] }
    | { kind: 'topics'; key: string; topics: MajorTopic[] }
    | { kind: 'generic'; key: string; title: string; html: string };

  interface Counter {
    count: number;
  }

  function highlightText(text: string, counter: Counter): string {
    if (!searchQuery || !text) return text;

    const escapedQuery = searchQuery.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const regex = new RegExp(`(${escapedQuery})`, 'gi');

    return text.replace(regex, (match) => {
      const thisMatchIndex = counter.count;
      const mark = thisMatchIndex === currentMatchIndex ? 'current-match' : 'search-match';
      counter.count++;
      return `<mark class="${mark}" data-match-index="${thisMatchIndex}">${match}</mark>`;
    });
  }

  function formatFieldName(key: string): string {
    // Convert snake_case or camelCase to Title Case
    return key
      .replace(/_/g, ' ')
      .replace(/([A-Z])/g, ' $1')
      .split(' ')
      .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ');
  }

  // Recursive rendering of a section the card has no dedicated block for (a custom prompt's own
  // keys, a template's extra sections such as the Q&A panel's `Questions`).
  function renderObject(obj: unknown, depth: number, counter: Counter): string {
    if (!isRecord(obj)) return '';

    return Object.entries(obj)
      .filter(([key]) => key !== 'metadata')
      .map(
        ([key, value]) => `
      <div class="field-group depth-${depth}">
        <div class="field-title">${escapeHtml(formatFieldName(key))}</div>
        <div class="field-content">${renderValue(value, depth + 1, counter)}</div>
      </div>
    `
      )
      .join('');
  }

  function renderValue(value: unknown, depth: number, counter: Counter): string {
    if (value === null || value === undefined) return '';

    if (Array.isArray(value)) {
      if (value.length === 0)
        return `<em class="empty-list">${escapeHtml($t('summary.noItems'))}</em>`;

      if (!value.some(isRecord)) {
        return (
          '<ul class="simple-list">' +
          value
            .map((item) => `<li>${highlightText(escapeHtml(String(item)), counter)}</li>`)
            .join('') +
          '</ul>'
        );
      }
      // Records get their own bordered block, so two entries never run together.
      return value
        .map(
          (item) =>
            `<div class="list-item">${
              isRecord(item)
                ? renderObject(item, depth + 1, counter)
                : renderValue(item, depth + 1, counter)
            }</div>`
        )
        .join('');
    }

    if (isRecord(value)) return renderObject(value, depth, counter);

    if (typeof value === 'boolean') {
      return `<span class="bool-value">${escapeHtml(
        $t(value ? 'common.yes' : 'common.no')
      )}</span>`;
    }

    if (typeof value === 'number') {
      return `<span class="number-value">${value}</span>`;
    }

    return highlightText(escapeHtml(String(value)), counter).replace(/\n/g, '<br>');
  }

  // Extract text from value (handles both strings and objects)
  function extractText(value: unknown): string {
    if (typeof value === 'string') {
      return value;
    }
    if (isRecord(value)) {
      // Try common field names for text content
      for (const key of ['decision', 'text', 'item', 'description']) {
        const candidate = value[key];
        if (candidate) return String(candidate);
      }
      return JSON.stringify(value);
    }
    return String(value);
  }

  // Action items are shape-tolerant: the DEFAULT summary prompt
  // (backend/app/core/default_prompts.py) emits {item, owner, due_date,
  // priority, context, mentioned_timestamp}; schemas/summary.py's ActionItem
  // model (exported but dead — nothing produces it) declares a DIFFERENT
  // shape, {text, assigned_to, ..., status}. SummaryData is extra="allow", so
  // a custom prompt may emit either, or neither. Try both spellings; never
  // assume one.
  function actionView(item: unknown, counter: Counter): ActionView {
    const rec = isRecord(item) ? item : {};
    const text =
      typeof item === 'string' ? item : String(rec.item || rec.text || rec.description || '');
    const owner = String(rec.owner || rec.assigned_to || '');
    return {
      text: highlightText(escapeHtml(text), counter),
      owner: owner ? highlightText(escapeHtml(owner), counter) : '',
      dueDate: rec.due_date ? escapeHtml(String(rec.due_date)) : '',
      priority: rec.priority ? String(rec.priority) : '',
    };
  }

  // Speaker analysis: the default prompt's key is `speakers_analysis`, with entries shaped
  // {speaker, role, talk_time_percentage, key_contributions}. The `speakers` key and the
  // {name, percentage, key_points} shape are a legacy spelling this also tolerates.
  function speakerView(entry: unknown, counter: Counter): SpeakerView {
    const rec = isRecord(entry) ? entry : {};
    const pct = rec.talk_time_percentage ?? rec.percentage;
    const points = rec.key_contributions || rec.key_points;
    return {
      name: highlightText(escapeHtml(String(rec.speaker || rec.name || '')), counter),
      role: rec.role ? escapeHtml(String(rec.role)) : '',
      talkTime: pct === undefined || pct === null ? null : Number(pct),
      points: Array.isArray(points)
        ? points.map((p) => highlightText(escapeHtml(String(p || '')), counter))
        : [],
    };
  }

  function topicView(topic: MajorTopic, counter: Counter): MajorTopic {
    const mark = (text: string) => highlightText(escapeHtml(text || ''), counter);
    return {
      ...topic,
      topic: mark(topic.topic),
      key_points: (topic.key_points || []).map(mark),
      participants: (topic.participants || []).map(mark),
    };
  }

  const escapedItems = (list: unknown[], counter: Counter): string[] =>
    list.map((item) => highlightText(escapeHtml(extractText(item)), counter));

  const isTopicList = (list: unknown[]): list is MajorTopic[] => list.every(isRecord);

  // Blocks built from a list value, by key. A list that is not the shape its block expects
  // (`major_topics` holding strings) yields no view and falls through to the generic block.
  const LIST_VIEWS = new Map<
    string,
    (key: string, list: unknown[], counter: Counter) => View | undefined
  >([
    [
      'key_decisions',
      (key, list, counter) => ({ kind: 'decisions', key, items: escapedItems(list, counter) }),
    ],
    [
      'follow_up_items',
      (key, list, counter) => ({ kind: 'followups', key, items: escapedItems(list, counter) }),
    ],
    [
      'action_items',
      (key, list, counter) => ({
        kind: 'actions',
        key,
        items: list.map((item) => actionView(item, counter)),
      }),
    ],
    [
      'speakers_analysis',
      (key, list, counter) => ({
        kind: 'speakers',
        key,
        items: list.map((entry) => speakerView(entry, counter)),
      }),
    ],
    [
      'speakers',
      (key, list, counter) => ({
        kind: 'speakers',
        key,
        items: list.map((entry) => speakerView(entry, counter)),
      }),
    ],
    [
      'major_topics',
      (key, list, counter) =>
        isTopicList(list)
          ? { kind: 'topics', key, topics: list.map((topic) => topicView(topic, counter)) }
          : undefined,
    ],
  ]);

  // A known key whose value is not the shape its block expects (a custom prompt put a string
  // where the list should be) falls through to the generic block instead of rendering nothing.
  function viewOf(section: SummarySection, counter: Counter): View {
    const { key, value } = section;
    if ((key === 'bluf' || key === 'brief_summary') && typeof value === 'string') {
      return { kind: 'text', key, html: highlightText(escapeHtml(value), counter) };
    }
    const fromList = Array.isArray(value) ? LIST_VIEWS.get(key)?.(key, value, counter) : undefined;
    return (
      fromList ?? {
        kind: 'generic',
        key,
        title: section.title,
        html: renderValue(value, 1, counter),
      }
    );
  }

  // Rebuilt when the summary, the query or the current match changes. Views are built in section
  // order, which is the order they sit in the page, so match indices follow reading order.
  let views: View[];
  $: {
    void searchQuery;
    void currentMatchIndex;
    const counter: Counter = { count: 0 };
    views = orderedSections(summary).map((section) => viewOf(section, counter));
  }

  $: stamp = summary.metadata?.template;
  $: template = isRecord(stamp) ? (stamp as SummaryTemplateStamp) : null;
</script>

<div class="summary-content">
  {#if template?.name}
    <div class="template-line" data-testid="summary-template">
      <span>{$t('summary.madeWithTemplate', { name: template.name })}</span>
      {#if templateOutdated}
        <span class="template-outdated" data-testid="summary-template-outdated">
          {$t('summary.templateOutdated')}
        </span>
      {/if}
    </div>
  {/if}

  {#each views as view (view.key)}
    {#if view.kind === 'text'}
      <section class={view.key === 'bluf' ? 'bluf-section' : 'brief-summary-section'}>
        <h3 class="section-title">
          {$t(view.key === 'bluf' ? 'summary.executiveSummary' : 'summary.briefSummary')}
        </h3>
        <div class={view.key === 'bluf' ? 'bluf-content' : 'brief-summary-content'}>
          <SanitizedHtml html={view.html} />
        </div>
      </section>
    {:else if view.kind === 'topics'}
      <TopicsList topics={view.topics} />
    {:else if view.kind === 'actions'}
      <section class="action-items-section">
        <h3 class="section-title">{$t('summary.actionItems')}</h3>
        <div class="action-items-list">
          {#each view.items as item, i (i)}
            <div class="action-item">
              <div class="action-item-bullet" aria-hidden="true">
                <MenuIcon name="checkbox" size="sm" />
              </div>
              <div class="action-item-body">
                <div class="action-item-text"><SanitizedHtml html={item.text} /></div>
                {#if item.owner || item.dueDate || item.priority}
                  <div class="action-item-meta">
                    {#if item.owner}
                      <span class="action-item-owner">
                        {$t('summary.owner')}: <SanitizedHtml html={item.owner} />
                      </span>
                    {/if}
                    {#if item.dueDate}
                      <span class="action-item-due">
                        {$t('summary.dueDate')}: <SanitizedHtml html={item.dueDate} />
                      </span>
                    {/if}
                    {#if item.priority}
                      <span class="action-item-priority priority-{item.priority}">
                        {item.priority}
                      </span>
                    {/if}
                  </div>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      </section>
    {:else if view.kind === 'decisions'}
      <section class="key-decisions-section">
        <h3 class="section-title">{$t('summary.keyDecisions')}</h3>
        <div class="key-decisions-list">
          {#each view.items as decision, i (i)}
            <div class="key-decision-item">
              <div class="decision-bullet" aria-hidden="true">
                <MenuIcon name="check" size="sm" />
              </div>
              <div class="decision-text"><SanitizedHtml html={decision} /></div>
            </div>
          {/each}
        </div>
      </section>
    {:else if view.kind === 'followups'}
      <section class="follow-up-section">
        <h3 class="section-title">{$t('summary.followUpItems')}</h3>
        <div class="follow-up-list">
          {#each view.items as item, i (i)}
            <div class="follow-up-item">
              <div class="follow-up-bullet" aria-hidden="true">
                <MenuIcon name="arrow-right" size="sm" />
              </div>
              <div class="follow-up-text"><SanitizedHtml html={item} /></div>
            </div>
          {/each}
        </div>
      </section>
    {:else if view.kind === 'speakers'}
      <section class="speaker-analysis-section">
        <h3 class="section-title">{$t('summary.speakerAnalysis')}</h3>
        <div class="speakers-list">
          {#each view.items as s, i (i)}
            <div class="speaker-item">
              <div class="speaker-header">
                <span class="speaker-name"><SanitizedHtml html={s.name} /></span>
                {#if s.role}<span class="speaker-role"><SanitizedHtml html={s.role} /></span>{/if}
                {#if s.talkTime !== null && s.talkTime !== undefined}
                  <span class="speaker-talktime" dir="ltr">{s.talkTime}%</span>
                {/if}
              </div>
              {#if s.points.length > 0}
                <ul class="speaker-points">
                  {#each s.points as point, j (j)}
                    <li><SanitizedHtml html={point} /></li>
                  {/each}
                </ul>
              {/if}
            </div>
          {/each}
        </div>
      </section>
    {:else}
      <section class="extra-section" data-section={view.key}>
        <h3 class="section-title">{view.title}</h3>
        <div class="field-content"><SanitizedHtml html={view.html} /></div>
      </section>
    {/if}
  {/each}

  <!-- AI Disclaimer -->
  <section class="ai-disclaimer-section">
    <div class="ai-disclaimer">
      <p class="disclaimer-text">
        {$t('summary.aiDisclaimer')}
        {#if summary.metadata}
          {$t('summary.generatedBy', {
            provider: summary.metadata.provider,
            model: summary.metadata.model,
          })}
        {/if}
      </p>
    </div>
  </section>
</div>

<style>
  .summary-content {
    padding: var(--space-6);
    max-height: calc(100vh - 200px);
    max-height: calc(100dvh - 200px);
    overflow-y: auto;
  }

  .section-title {
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    margin-bottom: var(--space-3);
    color: var(--text-color);
    border-bottom: 2px solid var(--border-color);
    padding-bottom: var(--space-2);
  }

  .bluf-section,
  .brief-summary-section {
    margin-bottom: var(--space-8);
  }

  /* Add consistent spacing between all sections */
  section {
    margin-bottom: var(--space-8);
  }

  section:last-child {
    margin-bottom: var(--space-4);
  }

  .bluf-content,
  .brief-summary-content {
    line-height: 1.6;
    color: var(--text-secondary);
  }

  .key-decisions-list,
  .follow-up-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .key-decision-item,
  .follow-up-item {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
  }

  .decision-bullet,
  .follow-up-bullet {
    display: inline-flex;
    color: var(--success-text);
    margin-top: var(--space-1);
  }

  .decision-text,
  .follow-up-text {
    flex: 1;
    line-height: 1.5;
  }

  .action-items-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .action-item {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
  }

  .action-item-bullet {
    display: inline-flex;
    color: var(--primary-on-surface);
    margin-top: var(--space-1);
  }

  .action-item-body {
    flex: 1;
  }

  .action-item-text {
    line-height: 1.5;
  }

  .action-item-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    margin-top: var(--space-1);
    font-size: var(--font-size-md);
    color: var(--text-secondary);
  }

  .action-item-priority {
    text-transform: uppercase;
    font-weight: var(--font-weight-semibold);
    padding: var(--space-hairline) var(--space-1-5);
    border-radius: var(--radius-sm);
  }

  .action-item-priority.priority-high {
    color: var(--error-text);
  }

  .action-item-priority.priority-medium {
    color: var(--warning-text);
  }

  .action-item-priority.priority-low {
    color: var(--text-secondary);
  }

  .speakers-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .speaker-item {
    padding-inline-start: var(--space-3);
    border-inline-start: 2px solid var(--border-color);
  }

  .speaker-header {
    display: flex;
    align-items: baseline;
    gap: var(--space-2);
    flex-wrap: wrap;
  }

  .speaker-name {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .speaker-role {
    color: var(--text-secondary);
    font-style: italic;
    font-size: var(--font-size-body);
  }

  .speaker-talktime {
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
    font-size: var(--font-size-md);
  }

  .speaker-points {
    margin: var(--space-1-5) 0 0;
    padding-inline-start: var(--space-5);
  }

  .speaker-points li {
    margin-bottom: var(--space-1);
    line-height: 1.5;
    color: var(--text-secondary);
  }

  .ai-disclaimer-section {
    margin-top: var(--space-8);
    padding-top: var(--space-4);
    border-top: 1px solid var(--border-color);
  }

  .ai-disclaimer {
    text-align: center;
  }

  .disclaimer-text {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    font-style: italic;
    margin: 0;
    line-height: 1.4;
  }

  /* Template line: which note template made this summary. */
  .template-line {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    align-items: baseline;
    margin-bottom: var(--space-6);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .template-outdated {
    padding-inline: var(--space-1-5);
    border-radius: var(--radius-sm);
    color: var(--warning-text);
    border: 1px solid var(--warning-text);
  }

  /* Sections with no dedicated block (a custom prompt's keys, a template's extra sections). */
  :global(.field-group) {
    margin-bottom: var(--space-6);
    padding-inline-start: var(--space-4);
  }

  :global(.list-item + .list-item) {
    margin-top: var(--space-4);
    padding-top: var(--space-4);
    border-top: 1px solid var(--border-color);
  }

  :global(.field-group.depth-1) {
    border-inline-start: 2px solid var(--border-color);
    padding-inline-start: var(--space-3);
  }

  :global(.field-group.depth-2) {
    border-inline-start: 1px solid var(--border-color);
    padding-inline-start: var(--space-2);
  }

  :global(.field-title) {
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    margin-bottom: var(--space-2);
    color: var(--text-color);
  }

  :global(.field-content) {
    color: var(--text-secondary);
    line-height: 1.6;
  }

  :global(.simple-list) {
    margin: var(--space-2) 0;
    padding-inline-start: var(--space-6);
  }

  :global(.simple-list li) {
    margin-bottom: var(--space-1);
    line-height: 1.5;
  }

  :global(.empty-list) {
    color: var(--text-tertiary);
    font-style: italic;
  }

  :global(.bool-value) {
    font-weight: var(--font-weight-medium);
    color: var(--success-text);
  }

  :global(.number-value) {
    font-weight: var(--font-weight-medium);
    color: var(--primary-on-surface);
  }

  /* Search highlighting: .search-match / .current-match live in src/styles/search.css
     (shared across TranscriptModal, SummaryDisplay, TopicsList — see G7). */
</style>
