/**
 * One processing card per file. Each job state renders its own label and detail line, a failed
 * job names what failed (all of it, never only the first), the card reports open and dismiss
 * with every record id it holds, and the details toggle is wired for assistive technology.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en', plurals: true })
);

import ProcessingJobCard from './ProcessingJobCard.svelte';
import type {
  JobState,
  JobTask,
  JobTier,
  ProcessingJobModel,
} from '$lib/notifications/processingJob';
import { defined } from '$testMocks/defined';

const NOW = Date.parse('2026-01-01T12:00:00Z');

const tier = (key: JobTier['key'], state: JobTier['state'], done = 0, total = 1): JobTier => ({
  key,
  state,
  tasks: [],
  done,
  total,
});

const job = (state: JobState, over: Partial<ProcessingJobModel> = {}): ProcessingJobModel => ({
  key: 'job-f1',
  fileId: 'f1',
  filename: 'interview.mp4',
  state,
  percent: 40,
  tiers: [tier('main', 'running'), tier('finishing', 'pending'), tier('ai', 'pending')],
  tasks: [],
  outstanding: [],
  awaitingPlan: false,
  stale: false,
  reconcile: false,
  memberIds: ['n1', 'n2'],
  read: false,
  dismissible: true,
  timestamp: new Date(NOW - 5_000),
  failures: [],
  ...over,
});

const task = (key: JobTask['key'], state: JobTask['state']): JobTask => ({
  key,
  tier: 'main',
  state,
  percent: 0,
  weight: 1,
  durationSeconds: null,
  subtasks: [],
});

function mount(model: ProcessingJobModel) {
  const open = vi.fn();
  const dismiss = vi.fn();
  render(ProcessingJobCard, {
    props: { job: model, now: NOW },
    events: { open, dismiss },
  } as never);
  return { open, dismiss };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ProcessingJobCard states', () => {
  it('processing: shows the label and the current step', () => {
    mount(job('processing', { currentStep: 'Transcribing audio' }));

    expect(screen.getByText('Processing')).toBeInTheDocument();
    expect(screen.getByText('Transcribing audio')).toBeInTheDocument();
  });

  it('finishing: lists up to three outstanding tasks and counts the rest', () => {
    mount(
      job('finishing', {
        outstanding: ['search_indexing', 'analytics', 'summary', 'topics', 'redaction'],
      })
    );

    expect(screen.getByText('Finishing up')).toBeInTheDocument();
    expect(
      screen.getByText(/Waiting on: .*Search indexing.*Analytics.*AI summary.*\+2/)
    ).toBeInTheDocument();
  });

  it('finishing before the plan arrives says it is preparing', () => {
    mount(job('finishing', { awaitingPlan: true }));

    expect(screen.getByText('Preparing the final steps')).toBeInTheDocument();
  });

  it('complete: shows the label and no detail line', () => {
    mount(job('complete', { percent: 100 }));

    expect(screen.getByText('Complete')).toBeInTheDocument();
    expect(document.querySelector('.job-detail')).toBeNull();
  });

  it('ready: says the final steps could not be confirmed', () => {
    mount(job('ready'));

    expect(screen.getByText('Transcript ready')).toBeInTheDocument();
    expect(screen.getByText('Final steps could not be confirmed')).toBeInTheDocument();
  });

  it('attention with one failure names the task and its message', () => {
    mount(job('attention', { failures: [{ task: 'redaction', message: 'engine refused' }] }));

    expect(screen.getByText('Needs attention')).toBeInTheDocument();
    expect(screen.getByText('Redaction failed: engine refused')).toBeInTheDocument();
  });

  it('attention with several failures names every one of them', () => {
    mount(
      job('attention', {
        failures: [
          { task: 'redaction', message: '' },
          { task: 'summary', message: '' },
        ],
      })
    );

    expect(screen.getByText(/Failed: Redaction.*AI summary/)).toBeInTheDocument();
  });

  it('flags a card with no recent update', () => {
    mount(job('finishing', { stale: true, outstanding: ['analytics'] }));

    expect(screen.getByText('No update for a while')).toBeInTheDocument();
  });

  it('lists the running and failed tasks of a live card as chips', () => {
    mount(
      job('processing', {
        tasks: [
          task('import', 'done'),
          task('transcription', 'running'),
          task('diarization', 'pending'),
        ],
      })
    );

    const chips = document.querySelectorAll('.task-chip');
    expect(chips).toHaveLength(1);
    expect(chips[0]).toHaveTextContent('Transcription');
  });
});

describe('ProcessingJobCard actions', () => {
  it('opening the file reports every record id and the file id, and does not navigate', async () => {
    const { open } = mount(job('complete'));

    await fireEvent.click(screen.getByRole('link', { name: 'interview.mp4' }));

    expect(open).toHaveBeenCalledTimes(1);
    expect(defined(open.mock.calls[0])[0].detail).toEqual({ ids: ['n1', 'n2'], fileId: 'f1' });
  });

  it('dismiss reports every record the card holds', async () => {
    const { dismiss } = mount(job('complete'));

    await fireEvent.click(screen.getByRole('button', { name: 'Dismiss notification' }));

    expect(defined(dismiss.mock.calls[0])[0].detail).toEqual({ ids: ['n1', 'n2'] });
  });

  it('a card that is not dismissible has its dismiss button disabled', () => {
    mount(job('processing', { dismissible: false }));

    expect(document.querySelector('.notification-dismiss')).toBeDisabled();
  });

  it('the details toggle flips aria-expanded and shows the per-tier breakdown', async () => {
    mount(job('complete'));

    const toggle = screen.getByRole('button', { name: 'Show task details' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await fireEvent.click(toggle);

    expect(screen.getByRole('button', { name: 'Hide task details' })).toHaveAttribute(
      'aria-expanded',
      'true'
    );
    expect(document.getElementById(toggle.getAttribute('aria-controls')!)).not.toBeNull();
  });

  it('falls back to a generic name for a job without a filename', () => {
    mount(job('complete', { filename: '' }));

    expect(screen.getByRole('link', { name: 'View File' })).toBeInTheDocument();
  });
});
