import { toastStore } from '$stores/app/toast';
import {
  createTag,
  deleteTags,
  getTagImpact,
  listFilesForTag,
  listTagCollisions,
  listTags,
  mergeTags,
  promoteTags,
  renameTag,
} from '$lib/api/tags';
import { getErrorMessage } from '$lib/utils/apiError';
import { latestOnly } from '$lib/utils/latestOnly';
import type {
  TagCollisionCluster,
  TaggedFile,
  TagImpact,
  TagMutationResult,
  TagScope,
} from '$lib/types/tag';
import type { TagFilterId } from './TagFilterBar.svelte';
import type { TagListEntry, TagSelectDetail } from './TagList.svelte';
import {
  buildEntryIndex,
  reduceSelection,
  suggestedSurvivor,
  visibleTags,
  type TagSort,
} from './tagManagerModel';

export type TagBusyKind = 'rename' | 'delete' | 'promote' | 'merge';

/** Looks a translation key up; the component hands in its `$t`. */
export type Translate = (key: string, params?: Record<string, unknown>) => string;

/**
 * What the tag manager knows and does: which view is loaded, what is selected, the impact
 * previews, and the one mutation allowed at a time. `TagManagerModal.svelte` is layout over this;
 * the pure rules (visibility, selection, survivor) stay in `tagManagerModel.ts`.
 *
 * Arrays and API rows are `$state.raw`: they are only ever replaced, never edited in place, so
 * they need no deep proxy, and identity comparisons against them stay honest.
 */
export class TagManagerState {
  filter = $state<TagFilterId>('all');
  scope = $state<TagScope>('all');
  search = $state('');
  sort = $state<TagSort>('usage');
  createText = $state('');
  creating = $state(false);

  loading = $state(true);
  loadError = $state('');
  flat = $state.raw<TagListEntry[]>([]);
  clusters = $state.raw<TagCollisionCluster[]>([]);

  selected = $state.raw<string[]>([]);
  deletePreview = $state.raw<TagImpact | null>(null);
  mergePreview = $state.raw<TagImpact | null>(null);
  renameMergeImpact = $state.raw<TagImpact | null>(null);
  previewLoading = $state(false);

  busy = $state<TagBusyKind | null>(null);
  pending = $state.raw<string[]>([]);

  files = $state.raw<TaggedFile[]>([]);
  fileTotal = $state(0);
  filesLoading = $state(false);
  shareTarget = $state.raw<{ uuid: string; name: string } | null>(null);

  index = $derived(buildEntryIndex(this.flat, this.clusters));
  selectedEntries = $derived(this.index.filter((entry) => this.selected.includes(entry.uuid)));
  selectedUuids = $derived(this.selectedEntries.map((entry) => entry.uuid));
  single = $derived(this.selectedEntries.length === 1 ? this.selectedEntries[0] ?? null : null);
  visible = $derived(visibleTags(this.flat, this.search, this.sort));
  clustering = $derived(this.clusters.length > 0);
  settled = $derived(!this.loading && this.loadError === '');
  showControls = $derived(this.settled && this.filter !== 'colliding');
  libraryEmpty = $derived(this.settled && !this.clustering && this.flat.length === 0);
  noMatch = $derived(
    this.settled && !this.clustering && this.flat.length > 0 && this.visible.length === 0
  );
  count = $derived(
    !this.settled ? null : this.clustering ? this.clusters.length : this.visible.length
  );
  survivorHint = $derived(suggestedSurvivor(this.clusters, this.selected));

  readonly #translate: Translate;

  // Overlapping requests settle in any order; only the newest of each kind may touch the state.
  readonly #libraryLoad = latestOnly((filter: TagFilterId, scope: TagScope) =>
    filter === 'colliding'
      ? listTagCollisions().then((clusters) => ({ flat: [] as TagListEntry[], clusters }))
      : listTags({ unused: filter === 'unused' ? true : undefined, scope }).then((flat) => ({
          flat: flat as TagListEntry[],
          clusters: [] as TagCollisionCluster[],
        }))
  );
  readonly #impactLoad = latestOnly(getTagImpact);
  readonly #filesLoad = latestOnly(listFilesForTag);

  constructor(translate: Translate) {
    this.#translate = translate;
  }

  async load(): Promise<void> {
    this.loading = true;
    this.loadError = '';
    const outcome = await this.#libraryLoad(this.filter, this.scope);
    if (outcome.kind === 'superseded') return;
    this.loading = false;
    if (outcome.kind === 'ok') {
      this.flat = outcome.value.flat;
      this.clusters = outcome.value.clusters;
    } else if (outcome.kind === 'error') {
      this.flat = [];
      this.clusters = [];
      this.loadError = getErrorMessage(outcome.cause, this.#translate('tags.manager.loadFailed'));
    }
  }

  /** Files of the one selected tag; the panel shows none for a failed lookup, and no toast. */
  async loadFilesFor(entry: TagListEntry | null): Promise<void> {
    this.files = [];
    this.fileTotal = 0;
    this.filesLoading = entry !== null;
    if (entry === null) {
      this.#filesLoad.invalidate();
      return;
    }
    const outcome = await this.#filesLoad(entry.uuid);
    if (outcome.kind === 'superseded') return;
    this.filesLoading = false;
    if (outcome.kind === 'ok') {
      this.files = outcome.value.files;
      this.fileTotal = outcome.value.total;
    }
  }

  setFilter(filter: TagFilterId): void {
    this.filter = filter;
    this.#restartView();
  }

  setScope(scope: TagScope): void {
    this.scope = scope;
    this.#restartView();
  }

  select(detail: TagSelectDetail): void {
    this.selected = reduceSelection(this.selected, detail);
    this.dropPreviews();
  }

  clearSelection(): void {
    this.selected = [];
    this.dropPreviews();
  }

  /** Forget every preview, including one still being fetched. */
  dropPreviews(): void {
    this.#impactLoad.invalidate();
    this.previewLoading = false;
    this.deletePreview = null;
    this.mergePreview = null;
    this.renameMergeImpact = null;
  }

  previewDelete(): Promise<void> {
    return this.#preview(this.selectedUuids, (impact) => (this.deletePreview = impact));
  }

  previewMerge(survivor: string): Promise<void> {
    const sources = this.selectedUuids.filter((uuid) => uuid !== survivor);
    return this.#preview(sources, (impact) => (this.mergePreview = impact));
  }

  removeSelected(): Promise<void> {
    const uuids = this.selectedUuids;
    return this.#mutate(
      'delete',
      uuids,
      () => deleteTags(uuids),
      () => this.#translate('tags.manager.toast.deleted')
    );
  }

  promoteSelected(): Promise<void> {
    const uuids = this.selectedUuids;
    return this.#mutate(
      'promote',
      uuids,
      () => promoteTags(uuids),
      () => this.#translate('tags.manager.promote.done')
    );
  }

  async mergeInto(survivor: string): Promise<void> {
    const sources = this.selectedUuids.filter((uuid) => uuid !== survivor);
    if (sources.length === 0) return;
    await this.#mutate(
      'merge',
      this.selectedUuids,
      () => mergeTags(survivor, sources),
      () => this.#translate('tags.manager.toast.merged')
    );
  }

  async renameSingle(name: string, confirmMerge: boolean): Promise<void> {
    const target = this.single;
    if (!target) return;
    await this.#mutate(
      'rename',
      [target.uuid],
      () => renameTag(target.uuid, { name, confirm_merge: confirmMerge }),
      (result) => {
        this.renameMergeImpact = result.requires_confirmation ? result.impact : null;
        if (result.requires_confirmation) return null;
        return this.#translate(
          result.merged ? 'tags.manager.toast.merged' : 'tags.manager.toast.renamed'
        );
      }
    );
  }

  async create(): Promise<void> {
    const name = this.createText.trim();
    if (name === '' || this.creating) return;
    this.creating = true;
    try {
      const known = await this.#knownUuids();
      const created = await createTag(name);
      const alreadyThere = known.includes(created.uuid) || created.name !== name;
      toastStore.success(
        this.#translate(
          alreadyThere ? 'tags.manager.create.resolved' : 'tags.manager.create.created',
          { name: created.name }
        )
      );
      this.createText = '';
      await this.load();
      if (this.index.some((entry) => entry.uuid === created.uuid)) {
        this.selected = [created.uuid];
        this.dropPreviews();
      }
    } catch (err) {
      toastStore.error(getErrorMessage(err, this.#translate('tags.manager.create.failed')));
    } finally {
      this.creating = false;
    }
  }

  openShare(): void {
    if (this.single) this.shareTarget = { uuid: this.single.uuid, name: this.single.name };
  }

  #restartView(): void {
    this.selected = [];
    this.dropPreviews();
    void this.load();
  }

  async #preview(uuids: string[], show: (impact: TagImpact) => void): Promise<void> {
    if (uuids.length === 0) return;
    this.dropPreviews();
    this.previewLoading = true;
    const outcome = await this.#impactLoad(uuids);
    if (outcome.kind === 'superseded') return;
    this.previewLoading = false;
    if (outcome.kind === 'ok') show(outcome.value);
    else if (outcome.kind === 'error') {
      toastStore.error(
        getErrorMessage(outcome.cause, this.#translate('tags.manager.toast.previewFailed'))
      );
    }
  }

  /** One mutation at a time. `describe` returns the success toast, or null when nothing applied. */
  async #mutate(
    kind: TagBusyKind,
    affected: string[],
    action: () => Promise<TagMutationResult>,
    describe: (result: TagMutationResult) => string | null
  ): Promise<void> {
    if (this.busy !== null) return;
    this.busy = kind;
    this.pending = affected;
    try {
      const message = describe(await action());
      if (message === null) return;
      toastStore.success(message);
      this.selected = [];
      this.dropPreviews();
      void this.load();
    } catch (err) {
      toastStore.error(getErrorMessage(err, this.#translate('tags.manager.toast.actionFailed')));
    } finally {
      this.busy = null;
      this.pending = [];
    }
  }

  /** Uuids the person could already see, so a create that lands on one reads as "found". */
  async #knownUuids(): Promise<string[]> {
    const inView = this.index.map((entry) => entry.uuid);
    if (this.filter === 'all' && this.scope === 'all') return inView;
    try {
      return (await listTags()).map((tag) => tag.uuid);
    } catch {
      return inView;
    }
  }
}
