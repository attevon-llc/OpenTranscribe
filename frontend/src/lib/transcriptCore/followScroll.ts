/**
 * The "jump to live" and "resume auto-scroll" controller (plan section 2.5, principle P5).
 *
 * The view follows its target until the user takes over, and gets back with one click.
 * - `live`: the target is the bottom; the view counts as following again within 48 px of it, and
 *   while detached `newCount` counts the committed lines added since.
 * - `playback`: the target is the active segment, placed one third down the viewport (not centred,
 *   so the reader sees what comes next).
 *
 * Only a USER action detaches: a wheel, touch, PageUp/PageDown/Home/End/arrow key, or a scrollbar
 * drag, followed by the scroll it causes. Scrolling the controller does itself is ignored (no
 * user intent precedes it), so no timing guess is needed for smooth scrolling. `pause()` is the
 * visible Pause-scrolling button for keyboard users who cannot scroll the region (WCAG 2.2.2).
 * Smooth scrolling gives way to instant under `prefers-reduced-motion` (WCAG 2.3.3; MDN).
 */
import { writable, type Readable } from 'svelte/store';

interface FollowState {
  following: boolean;
  /** Committed lines added while detached (live mode only). */
  newCount: number;
}

export interface FollowScrollOptions {
  container: HTMLElement;
  mode: 'live' | 'playback';
  /** The element to bring back into view on `resume()` in playback mode. */
  getTarget?: () => HTMLElement | null;
  /** Distance from the bottom that counts as "at the live edge", in px. */
  edgePx?: number;
  prefersReducedMotion?: () => boolean;
}

export interface FollowScroll {
  readonly state: Readable<FollowState>;
  /** Live: a committed line was added (call after it is in the DOM). */
  lineAdded(): void;
  /** Playback: the active segment changed; scroll to it if still following. */
  follow(target: HTMLElement): void;
  /** Attach again and go to the target (the resume pill, or a click on a word or segment). */
  resume(): void;
  /** Detach on purpose (the Pause scrolling button). */
  pause(): void;
  destroy(): void;
}

const EDGE_PX = 48;
const TOWARD_START_KEYS = new Set(['PageUp', 'Home', 'ArrowUp']);
const SCROLL_KEYS = new Set(['PageUp', 'PageDown', 'Home', 'End', 'ArrowUp', 'ArrowDown', ' ']);
/** Quiet time after the last user input before scroll events stop counting as the user's. */
const INTENT_MS = 200;

const systemReducedMotion = (): boolean =>
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches;

export function createFollowScroll(options: FollowScrollOptions): FollowScroll {
  const { container, mode, getTarget, edgePx = EDGE_PX } = options;
  const reducedMotion = options.prefersReducedMotion ?? systemReducedMotion;
  const state = writable<FollowState>({ following: true, newCount: 0 });
  let following = true;
  let newCount = 0;
  let intent = false;
  let intentTimer: ReturnType<typeof setTimeout> | null = null;
  let frame: number | null = null;

  const publish = () => state.set({ following, newCount });
  const distanceFromBottom = () =>
    container.scrollHeight - container.scrollTop - container.clientHeight;

  function detach() {
    if (following) {
      following = false;
      publish();
    }
  }

  function attach() {
    following = true;
    newCount = 0;
    publish();
  }

  function markIntent(holdUntilReleased = false) {
    intent = true;
    if (intentTimer !== null) clearTimeout(intentTimer);
    intentTimer = holdUntilReleased
      ? null
      : setTimeout(() => {
          intent = false;
        }, INTENT_MS);
  }

  function scrollToBottom() {
    container.scrollTo({ top: container.scrollHeight, behavior: 'auto' });
  }

  function scrollToSegment(target: HTMLElement) {
    const box = target.getBoundingClientRect();
    const top = container.scrollTop + (box.top - container.getBoundingClientRect().top);
    container.scrollTo({
      top: Math.max(0, top - container.clientHeight / 3),
      behavior: reducedMotion() ? 'auto' : 'smooth',
    });
  }

  function onWheel(e: WheelEvent) {
    markIntent();
    if (mode === 'playback' || e.deltaY < 0) detach();
  }

  function onTouch() {
    markIntent();
    if (mode === 'playback') detach();
  }

  function onKey(e: KeyboardEvent) {
    if (!SCROLL_KEYS.has(e.key)) return;
    markIntent();
    if (mode === 'playback' || TOWARD_START_KEYS.has(e.key)) detach();
  }

  /** A press on the container's own scrollbar is a drag; presses on content are not scrolls. */
  function onPointerDown(e: PointerEvent) {
    if (e.target !== container) return;
    const onBar = e.clientX - container.getBoundingClientRect().left >= container.clientWidth;
    if (onBar) markIntent(true);
  }

  function onPointerUp() {
    if (intent && intentTimer === null) markIntent();
  }

  function onScroll() {
    if (!intent) return;
    if (mode === 'playback') {
      detach();
    } else if (distanceFromBottom() <= edgePx) {
      if (!following || newCount > 0) attach();
    } else {
      detach();
    }
  }

  container.addEventListener('wheel', onWheel, { passive: true });
  container.addEventListener('touchmove', onTouch, { passive: true });
  container.addEventListener('keydown', onKey);
  container.addEventListener('pointerdown', onPointerDown);
  window.addEventListener('pointerup', onPointerUp);
  container.addEventListener('scroll', onScroll, { passive: true });

  return {
    state: { subscribe: state.subscribe },
    lineAdded() {
      if (mode !== 'live') return;
      if (!following) {
        newCount += 1;
        publish();
        return;
      }
      if (frame === null) {
        frame = requestAnimationFrame(() => {
          frame = null;
          scrollToBottom();
        });
      }
    },
    follow(target) {
      if (mode === 'playback' && following) scrollToSegment(target);
    },
    resume() {
      attach();
      if (mode === 'live') {
        scrollToBottom();
      } else {
        const target = getTarget?.();
        if (target) scrollToSegment(target);
      }
    },
    pause: detach,
    destroy() {
      container.removeEventListener('wheel', onWheel);
      container.removeEventListener('touchmove', onTouch);
      container.removeEventListener('keydown', onKey);
      container.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('pointerup', onPointerUp);
      container.removeEventListener('scroll', onScroll);
      if (intentTimer !== null) clearTimeout(intentTimer);
      if (frame !== null) cancelAnimationFrame(frame);
    },
  };
}
