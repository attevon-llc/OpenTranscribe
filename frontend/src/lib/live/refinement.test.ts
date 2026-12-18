import { describe, expect, it } from 'vitest';
import type { Notification } from '$stores/websocket/websocket';
import { fileStatusSignal, isRefinementComplete } from '$lib/live/refinement';

const FILE = 'f-1';

function note(over: Partial<Notification> & { data?: Notification['data'] }): Notification {
  return {
    id: 'n',
    type: 'transcription_status',
    title: '',
    message: '',
    timestamp: new Date(0),
    read: false,
    ...over,
  };
}

describe('isRefinementComplete', () => {
  it('is false with no notification for the file', () => {
    expect(isRefinementComplete([], FILE)).toBe(false);
  });

  it('is true when the file reports transcription completed on the notification', () => {
    const done = note({ status: 'completed', data: { file_id: FILE } });
    expect(isRefinementComplete([done], FILE)).toBe(true);
  });

  it('reads a status nested under data too', () => {
    expect(
      isRefinementComplete([note({ data: { file_id: FILE, status: 'completed' } })], FILE)
    ).toBe(true);
  });

  it('stays false while the file is still processing', () => {
    const running = note({ status: 'processing', data: { file_id: FILE, progress: 40 } });
    expect(isRefinementComplete([running], FILE)).toBe(false);
  });

  it('ignores a completed notification for another file', () => {
    const other = note({ status: 'completed', data: { file_id: 'f-2' } });
    expect(isRefinementComplete([other], FILE)).toBe(false);
  });

  it('ignores completed notifications of other jobs (summary, redaction)', () => {
    const summary = note({
      type: 'summarization_status',
      status: 'completed',
      data: { file_id: FILE },
    });
    expect(isRefinementComplete([summary], FILE)).toBe(false);
  });

  it('judges by the newest transcription notification of the file', () => {
    const early = note({ id: 'a', status: 'completed', data: { file_id: FILE } });
    const later = note({
      id: 'b',
      status: 'processing',
      timestamp: new Date(1000),
      data: { file_id: FILE },
    });
    expect(isRefinementComplete([early, later], FILE)).toBe(false);
  });
});

describe('fileStatusSignal', () => {
  it('is empty when nothing arrived for the file', () => {
    expect(fileStatusSignal([], FILE)).toBe('');
    expect(fileStatusSignal([note({ data: { file_id: 'other' } })], FILE)).toBe('');
  });

  it('changes with the kind and status of the newest notification', () => {
    const processing = note({ status: 'processing', data: { file_id: FILE, progress: 10 } });
    const done = note({
      id: 'b',
      status: 'completed',
      timestamp: new Date(5),
      data: { file_id: FILE },
    });
    expect(fileStatusSignal([processing], FILE)).toBe('transcription_status:processing');
    expect(fileStatusSignal([processing, done], FILE)).toBe('transcription_status:completed');
  });

  it('does not change with progress alone', () => {
    const at = (progress: number) =>
      note({ status: 'processing', data: { file_id: FILE, progress } });
    expect(fileStatusSignal([at(10)], FILE)).toBe(fileStatusSignal([at(60)], FILE));
  });
});
