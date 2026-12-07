/**
 * One quiet voice for assistive technology (plan section 2.4, principle P4).
 *
 * One visually hidden polite `role="status"` region per view, throttled and coalesced, plus a
 * separate `role="alert"` region reserved for an error that is ending the session. Partials are
 * never announced and committed lines only when the user opts in; that policy lives in the view,
 * this module only keeps the region from flooding a screen-reader user (WCAG 4.1.3 status
 * messages; MDN "ARIA live regions": `role=status` is polite and atomic, `role=alert` assertive).
 *
 * Rules: the first message goes out at once; after that no two announcements are closer than
 * `minGapMs` (a category may have a longer gap); messages in the same category replace each other,
 * so a burst collapses to the latest text; categories that are ready together are spoken as one.
 */

export interface AnnouncerOptions {
  /** Least spacing between any two announcements, in ms. */
  minGapMs: number;
  /** A longer minimum spacing for one category (for example status messages: 5000). */
  categoryGapMs?: Readonly<Record<string, number>>;
  /** Where the regions live; defaults to `document.body`. */
  container?: HTMLElement;
}

export interface Announcer {
  /** Queue a polite message; the latest text of a category wins. */
  announce(category: string, text: string): void;
  /** Assertive and unthrottled: only for an error that is ending the session. */
  alert(text: string): void;
  destroy(): void;
}

function hiddenRegion(role: 'status' | 'alert', container: HTMLElement): HTMLElement {
  const el = document.createElement('div');
  el.className = 'sr-only';
  el.setAttribute('role', role);
  if (role === 'status') {
    el.setAttribute('aria-live', 'polite');
    el.setAttribute('aria-atomic', 'true');
  }
  container.append(el);
  return el;
}

export function createAnnouncer(options: AnnouncerOptions): Announcer {
  const { minGapMs, categoryGapMs = {}, container = document.body } = options;
  const status = hiddenRegion('status', container);
  const alertRegion = hiddenRegion('alert', container);
  const pending = new Map<string, string>();
  const lastByCategory = new Map<string, number>();
  let lastAny = Number.NEGATIVE_INFINITY;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let lastText = '';

  const readyAt = (category: string): number =>
    Math.max(
      lastAny + minGapMs,
      (lastByCategory.get(category) ?? Number.NEGATIVE_INFINITY) +
        (categoryGapMs[category] ?? minGapMs)
    );

  function flush(): void {
    timer = null;
    const now = Date.now();
    const ready = [...pending.keys()].filter((c) => readyAt(c) <= now);
    if (ready.length > 0) {
      const text = ready.map((c) => pending.get(c) as string).join('. ');
      for (const c of ready) {
        pending.delete(c);
        lastByCategory.set(c, now);
      }
      lastAny = now;
      // The same text twice in a row would not re-trigger the region; a trailing nbsp does.
      lastText = text === lastText ? `${text}\u00a0` : text;
      status.textContent = lastText;
    }
    schedule();
  }

  function schedule(): void {
    if (timer !== null || pending.size === 0) return;
    const next = Math.min(...[...pending.keys()].map(readyAt));
    timer = setTimeout(flush, Math.max(0, next - Date.now()));
  }

  return {
    announce(category, text) {
      const trimmed = text.trim();
      if (!trimmed) return;
      pending.set(category, trimmed);
      schedule();
    },
    alert(text) {
      alertRegion.textContent = text;
    },
    destroy() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
      status.remove();
      alertRegion.remove();
    },
  };
}
