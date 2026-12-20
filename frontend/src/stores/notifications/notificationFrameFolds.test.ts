/**
 * Folding inbound frames into the notification list: a repeated progress frame updates its
 * card in place and moves it to the front (never a second card), a task recovered after a
 * reconnect rebuilds or refreshes its card, silent frames are kept out of storage, and regular
 * frames are added once.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { get, writable } from 'svelte/store';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);

import { createFrameFolds } from './notificationFrameFolds';
import type { WebSocketState } from './websocketNotifications';
import type { Notification } from '$lib/notifications/types';
import type { ProgressFields } from '$lib/notifications/progressFrame';
import type { ActiveTask, RecoveredTask } from '$lib/notifications/activeTaskRecovery';

const stateStore = () =>
  writable<WebSocketState>({
    socket: null,
    status: 'connected',
    notifications: [],
    reconnectAttempts: 0,
    error: null,
  });

const fields = (over: Partial<ProgressFields> = {}, pct = 10): ProgressFields => ({
  progressId: 'summary-f1',
  status: 'processing',
  currentStep: 'Working',
  progress: { current: pct, total: 100, percentage: pct, etaSeconds: null, etaDisplay: undefined },
  ...over,
});

let store: ReturnType<typeof stateStore>;
let folds: ReturnType<typeof createFrameFolds>;
const persisted = (): Notification[] => JSON.parse(localStorage.getItem('notifications') ?? '[]');
const list = () => get(store).notifications;

beforeEach(() => {
  localStorage.clear();
  store = stateStore();
  folds = createFrameFolds(store.update);
});

describe('foldProgressFrame', () => {
  it('creates a processing card on the first frame, not dismissible', () => {
    folds.foldProgressFrame('summarization_status', { file_id: 'f1' }, fields());

    expect(list()).toHaveLength(1);
    const [card] = list();
    expect(card!.progressId).toBe('summary-f1');
    expect(card!.status).toBe('processing');
    expect(card!.dismissible).toBe(false);
    expect(card!.read).toBe(false);
    expect(card!.progress!.percentage).toBe(10);
    expect(persisted()).toHaveLength(1);
  });

  it('a later frame for the same progressId updates the one card and merges its data', () => {
    folds.foldProgressFrame('summarization_status', { file_id: 'f1' }, fields());
    folds.foldProgressFrame(
      'summarization_status',
      { message: 'half' },
      fields({ currentStep: 'Half way' }, 50)
    );

    expect(list()).toHaveLength(1);
    const [card] = list();
    expect(card!.currentStep).toBe('Half way');
    expect(card!.progress!.percentage).toBe(50);
    expect(card!.data).toMatchObject({ file_id: 'f1', message: 'half' });
  });

  it('an update marks the card unread again and moves it to the front', () => {
    folds.foldProgressFrame('summarization_status', {}, fields());
    folds.foldProgressFrame('topic_extraction_status', {}, fields({ progressId: 'topics-f1' }));
    store.update((s) => {
      s.notifications.forEach((n) => (n.read = true));
      return s;
    });

    folds.foldProgressFrame('summarization_status', {}, fields({}, 60));

    expect(list().map((n) => n.progressId)).toEqual(['summary-f1', 'topics-f1']);
    expect(list()[0]!.read).toBe(false);
    expect(list()[1]!.read).toBe(true);
  });

  it.each(['completed', 'error'])('a %s frame makes the card dismissible', (status) => {
    folds.foldProgressFrame('summarization_status', {}, fields());
    folds.foldProgressFrame('summarization_status', {}, fields({ status }, 100));

    expect(list()[0]!.dismissible).toBe(true);
    expect(list()[0]!.status).toBe(status);
  });

  it('a pending YouTube frame is dismissible from the start', () => {
    folds.foldProgressFrame(
      'youtube_processing_status',
      {},
      fields({ progressId: 'yt1', status: 'pending' }, 0)
    );

    expect(list()[0]!.dismissible).toBe(true);
  });
});

describe('addRegularFrame / addSilentFrame', () => {
  it('a regular frame is added once, first, dismissible and persisted', () => {
    folds.addRegularFrame('file_created', { message: 'New file' });
    folds.addRegularFrame('file_created', { message: 'Another' });

    expect(list().map((n) => n.message)).toEqual(['Another', 'New file']);
    expect(list()[0]!.dismissible).toBe(true);
    expect(persisted()).toHaveLength(2);
  });

  it('a regular frame with no text says so instead of showing nothing', () => {
    folds.addRegularFrame('file_created', {});

    expect(list()[0]!.message).toBe('No message provided');
  });

  it('a silent frame is flagged silent and never written to storage', () => {
    folds.addSilentFrame('file_updated', {});

    expect(list()[0]!.silent).toBe(true);
    expect(list()[0]!.message).toBe('Gallery update');
    expect(localStorage.getItem('notifications')).toBeNull();
  });
});

describe('upsertRecoveredTask', () => {
  const task: ActiveTask = {
    task_type: 'reindex',
    user_id: 1,
    total: 200,
    processed: 50,
    status: 'running',
    message: 'Reindexing',
    eta_seconds: null,
  };
  const recovered: RecoveredTask = {
    notificationType: 'reindex_progress',
    progressId: 'reindex',
    percentage: 25,
    etaDisplay: undefined,
    event: null,
  };

  it('rebuilds a card for a task found running after a reconnect', () => {
    folds.upsertRecoveredTask(task, recovered);

    expect(list()).toHaveLength(1);
    expect(list()[0]!.progressId).toBe('reindex');
    expect(list()[0]!.progress!.percentage).toBe(25);
    expect(list()[0]!.dismissible).toBe(false);
    expect(persisted()).toHaveLength(1);
  });

  it('a second recovery refreshes the same card and keeps its id', () => {
    folds.upsertRecoveredTask(task, recovered);
    const id = list()[0]!.id;

    folds.upsertRecoveredTask({ ...task, processed: 100 }, { ...recovered, percentage: 50 });

    expect(list()).toHaveLength(1);
    expect(list()[0]!.id).toBe(id);
    expect(list()[0]!.progress!.percentage).toBe(50);
  });
});

describe('applyPostProcessing', () => {
  const frame = {
    file_id: 'f1',
    run_at: 1000,
    tasks: { search_indexing: { state: 'started', at: 2000 } },
  };

  it('drops a live frame for a file that has no card yet and leaves storage alone', () => {
    folds.applyPostProcessing(frame);

    expect(list()).toEqual([]);
    expect(localStorage.getItem('notifications')).toBeNull();
  });

  it('a forced snapshot creates the file record and persists it', () => {
    folds.applyPostProcessing(frame, true);

    expect(list()).toHaveLength(1);
    expect(list()[0]!.progressId).toBe('post_processing_status_f1');
    expect(list()[0]!.postProcessing!.tasks.search_indexing!.state).toBe('started');
    expect(persisted()).toHaveLength(1);
  });

  it('a later frame for the same file updates the record instead of adding another', () => {
    folds.applyPostProcessing(frame, true);
    folds.applyPostProcessing({
      file_id: 'f1',
      run_at: 1000,
      tasks: { search_indexing: { state: 'done', at: 3000 } },
    });

    expect(list()).toHaveLength(1);
    expect(list()[0]!.postProcessing!.tasks.search_indexing!.state).toBe('done');
  });
});
