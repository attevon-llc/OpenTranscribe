import { describe, it, expect } from 'vitest';
import { taskStatusLabel, translateFileStatus } from './statusLabel';

const t = (key: string) => `[${key}]`;

describe('translateFileStatus', () => {
  it('picks the label from the status code, ignoring the English display text', () => {
    expect(translateFileStatus(t, 'completed', 'Completed')).toBe('[common.completed]');
    expect(translateFileStatus(t, 'In Progress', '')).toBe('[fileStatus.inProgress]');
  });
  it('falls back to the server text for a status it has no key for', () => {
    expect(translateFileStatus(t, 'mystery', 'Mystery')).toBe('Mystery');
    expect(translateFileStatus(t, null, 'Unknown')).toBe('Unknown');
  });
});

describe('taskStatusLabel', () => {
  it('translates the task and Celery states an admin table shows', () => {
    expect(taskStatusLabel(t, 'success')).toBe('[common.success]');
    expect(taskStatusLabel(t, 'skipped')).toBe('[notifications.job.state.skipped]');
    expect(taskStatusLabel(t, 'cancelled')).toBe('[common.cancelled]');
    expect(taskStatusLabel(t, 'REVOKED')).toBe('[common.cancelled]');
    expect(taskStatusLabel(t, 'waiting')).toBe('[fileStatus.waiting]');
    expect(taskStatusLabel(t, 'orphaned')).toBe('[common.orphaned]');
  });
  it('shows an unknown code as readable words, never raw snake_case', () => {
    expect(taskStatusLabel(t, 'weird_new_state')).toBe('Weird New State');
    expect(taskStatusLabel(t, null)).toBe('');
  });
});
