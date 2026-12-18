import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import TaskStatusLabel from './TaskStatusLabel.svelte';

describe('TaskStatusLabel', () => {
  it('shows the word on a wide screen', () => {
    render(TaskStatusLabel, { status: 'completed', label: 'Completed' });
    expect(screen.getByText('Completed')).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
  });

  it('shows a glyph named by the word on a narrow screen', () => {
    render(TaskStatusLabel, { status: 'FAILED', label: 'Failed', compact: true });
    expect(screen.getByRole('img', { name: 'Failed' })).toHaveAttribute('title', 'Failed');
    expect(screen.queryByText('Failed')).toBeNull();
  });

  it('keeps the word for a status that has no glyph', () => {
    render(TaskStatusLabel, { status: 'skipped', label: 'Skipped', compact: true });
    expect(screen.getByText('Skipped')).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
  });
});
