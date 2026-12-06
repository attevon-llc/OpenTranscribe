import { describe, it, expect } from 'vitest';
import { assignRows, jumpTarget, turnIndexAt, type Turn } from '$lib/fileDetail/speakerTimeline';

// [start_s, end_s, ordinal], sorted by start, as the speaker-timeline endpoint returns them.
const TURNS: Turn[] = [
  [0, 10, 1],
  [10, 20, 2],
  [20, 30, 1],
  [25, 28, 3],
  [40, 50, 2],
];

describe('turnIndexAt', () => {
  it('finds the turn containing a time and misses gaps', () => {
    expect(turnIndexAt(TURNS, 5)).toBe(0);
    expect(turnIndexAt(TURNS, 10)).toBe(1);
    expect(turnIndexAt(TURNS, 35)).toBe(-1);
    expect(turnIndexAt(TURNS, 99)).toBe(-1);
  });

  it('prefers the row given when turns overlap', () => {
    expect(turnIndexAt(TURNS, 26, 3)).toBe(3);
    expect(turnIndexAt(TURNS, 26, 1)).toBe(2);
  });
});

describe('assignRows', () => {
  it('stacks overlapping turns into sub-rows and keeps the rest on row 0', () => {
    const { rows, count } = assignRows(TURNS);
    expect(rows).toEqual([0, 0, 0, 1, 0]);
    expect(count).toBe(2);
  });

  it('is one row for an empty list', () => {
    expect(assignRows([])).toEqual({ rows: [], count: 1 });
  });
});

describe('jumpTarget', () => {
  it('goes to the next turn of the given speaker', () => {
    expect(jumpTarget(TURNS, 5, 'next', 2)).toBe(10);
    expect(jumpTarget(TURNS, 10, 'next', 2)).toBe(40);
  });

  it('goes to the next turn of any speaker when none is given', () => {
    expect(jumpTarget(TURNS, 5, 'next')).toBe(10);
  });

  it('goes back to the start of the current turn, then the one before', () => {
    expect(jumpTarget(TURNS, 14, 'prev', 2)).toBe(10);
    expect(jumpTarget(TURNS, 10.2, 'prev', 2)).toBeNull();
    expect(jumpTarget(TURNS, 25, 'prev', 1)).toBe(20);
    expect(jumpTarget(TURNS, 20.2, 'prev', 1)).toBe(0);
  });

  it('returns null past the last or before the first turn', () => {
    expect(jumpTarget(TURNS, 45, 'next', 2)).toBeNull();
    expect(jumpTarget(TURNS, 0.1, 'prev')).toBeNull();
  });

  it('jumps to the first and last turn', () => {
    expect(jumpTarget(TURNS, 15, 'first', 1)).toBe(0);
    expect(jumpTarget(TURNS, 15, 'last', 1)).toBe(20);
    expect(jumpTarget(TURNS, 15, 'last')).toBe(40);
    expect(jumpTarget([], 0, 'first')).toBeNull();
  });
});
