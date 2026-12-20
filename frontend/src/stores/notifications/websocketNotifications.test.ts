/**
 * The notification list actions the panel and client-side sources call. The behaviours that matter:
 * a progressive notification with a known progressId updates in place instead of duplicating,
 * a processing notification that cannot be dismissed regenerates, read and clear update the
 * persisted copy, and nothing outside `notifications` is touched.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { get, writable } from 'svelte/store';
import { createNotificationActions, type WebSocketState } from './websocketNotifications';
import type { Notification } from '$lib/notifications/types';

const stateStore = () =>
  writable<WebSocketState>({
    socket: null,
    status: 'connected',
    notifications: [],
    reconnectAttempts: 0,
    error: null,
  });

const note = (over: Partial<Notification> = {}): Notification => ({
  id: 'n1',
  type: 'transcription_status',
  title: 'T',
  message: 'm',
  timestamp: new Date(),
  read: false,
  dismissible: true,
  status: 'completed',
  ...over,
});

let store: ReturnType<typeof stateStore>;
let actions: ReturnType<typeof createNotificationActions>;
const persisted = (): Notification[] => JSON.parse(localStorage.getItem('notifications') ?? '[]');

beforeEach(() => {
  localStorage.clear();
  store = stateStore();
  actions = createNotificationActions(store.update);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('addNotification', () => {
  it('puts a new notification first, unread, with an id and a timestamp, and persists it', () => {
    actions.addNotification({ type: 'echo', title: 'A', message: 'a' } as never);
    actions.addNotification({ type: 'echo', title: 'B', message: 'b' } as never);

    const list = get(store).notifications;
    expect(list.map((n) => n.title)).toEqual(['B', 'A']);
    expect(list[0]!.read).toBe(false);
    expect(list[0]!.id).toMatch(/^ws/);
    expect(list[0]!.timestamp).toBeInstanceOf(Date);
    expect(persisted().map((n) => n.title)).toEqual(['B', 'A']);
  });

  it('a second add with the same progressId updates the first in place and keeps its id and time', () => {
    actions.addNotification({
      type: 'echo',
      title: 'A',
      message: 'one',
      progressId: 'p1',
    } as never);
    const first = get(store).notifications[0]!;
    actions.addNotification({
      type: 'echo',
      title: 'A',
      message: 'two',
      progressId: 'p1',
    } as never);

    const list = get(store).notifications;
    expect(list).toHaveLength(1);
    expect(list[0]!.message).toBe('two');
    expect(list[0]!.id).toBe(first.id);
    expect(list[0]!.timestamp).toEqual(first.timestamp);
    expect(list[0]!.read).toBe(false);
  });
});

describe('updateNotification', () => {
  it('merges the update into the notification with that progressId only', () => {
    actions.addNotification({ type: 'echo', title: 'A', message: 'a', progressId: 'p1' } as never);
    actions.addNotification({ type: 'echo', title: 'B', message: 'b', progressId: 'p2' } as never);

    actions.updateNotification('p1', { message: 'changed' });

    const byProgress = Object.fromEntries(
      get(store).notifications.map((n) => [n.progressId, n.message])
    );
    expect(byProgress).toEqual({ p1: 'changed', p2: 'b' });
    expect(persisted().find((n) => n.progressId === 'p1')!.message).toBe('changed');
  });

  it('is a no-op for an unknown progressId', () => {
    actions.addNotification({ type: 'echo', title: 'A', message: 'a', progressId: 'p1' } as never);

    actions.updateNotification('nope', { message: 'x' });

    expect(get(store).notifications[0]!.message).toBe('a');
  });
});

describe('markAsRead / markAllAsRead', () => {
  it('marks a completed notification read, with a read time, and persists it', () => {
    store.update((s) => ({ ...s, notifications: [note({ id: 'a' }), note({ id: 'b' })] }));

    actions.markAsRead('a');

    const [a, b] = get(store).notifications;
    expect(a!.read).toBe(true);
    expect(a!.readAt).toBeInstanceOf(Date);
    expect(b!.read).toBe(false);
    expect(persisted().find((n) => n.id === 'a')!.read).toBe(true);
  });

  it('a processing notification that cannot be dismissed comes back unread', () => {
    vi.useFakeTimers();
    store.update((s) => ({
      ...s,
      notifications: [note({ id: 'p', status: 'processing', dismissible: false })],
    }));

    actions.markAsRead('p');
    expect(get(store).notifications[0]!.read).toBe(true);
    vi.advanceTimersByTime(150);

    expect(get(store).notifications[0]!.read).toBe(false);
    expect(get(store).notifications[0]!.readAt).toBeUndefined();
  });

  it('read-all marks everything read and keeps the time of ones already read', () => {
    const earlier = new Date('2026-01-01T00:00:00Z');
    store.update((s) => ({
      ...s,
      notifications: [note({ id: 'a' }), note({ id: 'b', read: true, readAt: earlier })],
    }));

    actions.markAllAsRead();

    const [a, b] = get(store).notifications;
    expect(a!.read && b!.read).toBe(true);
    expect(b!.readAt).toEqual(earlier);
    expect(a!.readAt!.getTime()).toBeGreaterThan(earlier.getTime());
  });
});

describe('removeNotification / clearAll', () => {
  it('removes a dismissible notification for good', () => {
    vi.useFakeTimers();
    store.update((s) => ({ ...s, notifications: [note({ id: 'a' }), note({ id: 'b' })] }));

    actions.removeNotification('a');
    vi.advanceTimersByTime(500);

    expect(get(store).notifications.map((n) => n.id)).toEqual(['b']);
    expect(persisted().map((n) => n.id)).toEqual(['b']);
  });

  it('a processing notification that cannot be dismissed is re-added shortly after, under a new id', () => {
    vi.useFakeTimers();
    store.update((s) => ({
      ...s,
      notifications: [
        note({ id: 'p', progressId: 'job', status: 'processing', dismissible: false }),
      ],
    }));

    actions.removeNotification('p');
    expect(get(store).notifications).toHaveLength(0);
    vi.advanceTimersByTime(150);

    const [back] = get(store).notifications;
    expect(back!.progressId).toBe('job');
    expect(back!.id).not.toBe('p');
    expect(back!.read).toBe(false);
  });

  it('clear all empties the list and the persisted copy', () => {
    store.update((s) => ({ ...s, notifications: [note({ id: 'a' })] }));
    actions.addNotification({ type: 'echo', title: 'A', message: 'a' } as never);

    actions.clearAll();

    expect(get(store).notifications).toEqual([]);
    expect(persisted()).toEqual([]);
  });

  it('never touches the socket state', () => {
    store.update((s) => ({ ...s, reconnectAttempts: 3, error: 'x' }));

    actions.addNotification({ type: 'echo', title: 'A', message: 'a' } as never);
    actions.clearAll();

    expect(get(store).reconnectAttempts).toBe(3);
    expect(get(store).error).toBe('x');
  });
});
