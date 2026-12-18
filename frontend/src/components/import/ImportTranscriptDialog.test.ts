import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
vi.mock('$lib/api/imports', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/imports')>()),
  getTranscriptFormats: vi.fn(),
  importTranscript: vi.fn(),
}));
vi.mock('$lib/api/transcriptionSettings', () => ({
  getTranscriptionSystemDefaults: vi.fn().mockResolvedValue({
    available_source_languages: { auto: 'Auto-detect', en: 'English', de: 'German' },
  }),
}));
vi.mock('$lib/api/collections', () => ({
  CollectionsApi: { list: vi.fn().mockResolvedValue([{ uuid: 'c-1', name: 'Board meetings' }]) },
}));
vi.mock('$stores/app/toast', () => ({
  toastStore: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}));

import { getTranscriptFormats, importTranscript } from '$lib/api/imports';
import { toastStore } from '$stores/app/toast';
import ImportTranscriptDialog from './ImportTranscriptDialog.svelte';

const FORMATS = {
  max_bytes: 8 * 1024 * 1024,
  formats: [
    {
      token: 'srt',
      label: 'SubRip (SRT)',
      extensions: ['.srt'],
      speaker_source: 'name_prefix',
      carries_metadata: false,
    },
    {
      token: 'vtt',
      label: 'WebVTT',
      extensions: ['.vtt'],
      speaker_source: 'voice_tags',
      carries_metadata: false,
    },
    {
      token: 'ot_json',
      label: 'OpenTranscribe JSON export',
      extensions: ['.json'],
      speaker_source: 'speaker_table',
      carries_metadata: true,
    },
  ],
};

async function open(onClose = vi.fn()) {
  const view = render(ImportTranscriptDialog, { isOpen: true, onClose });
  await waitFor(() => expect(view.getByTestId('import-limits')).toBeTruthy());
  return { ...view, onClose };
}

function pick(view: { container: HTMLElement }, file: File) {
  const input = view.container.ownerDocument.querySelector('#import-file') as HTMLInputElement;
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  return fireEvent.change(input);
}

describe('ImportTranscriptDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getTranscriptFormats).mockResolvedValue(FORMATS as never);
  });

  it('states the accepted formats, the size limit and what a media-less file cannot do', async () => {
    const view = await open();
    expect(view.getByTestId('import-limits').textContent).toContain('.srt, .vtt, .json');
    expect(view.getByTestId('import-limits').textContent).toContain('8.0 MB');
    const text = view.getByTestId('import-transcript-dialog').textContent ?? '';
    expect(text).toContain('no audio or video');
    expect(text).toContain('no re-transcription');
  });

  it('picks the format from the extension and waits for a file before it can import', async () => {
    const view = await open();
    const importButton = view.getByText('Import', { selector: 'button' }) as HTMLButtonElement;
    expect(importButton.disabled).toBe(true);

    await pick(view, new File(['1'], 'meeting.vtt'));

    expect(
      (view.container.ownerDocument.querySelector('#import-format') as HTMLSelectElement).value
    ).toBe('vtt');
    expect(importButton.disabled).toBe(false);
    expect(view.getByTestId('import-format-hint').textContent).toContain('voice tags');
  });

  it('offers the Name: option only for a format with no speaker field', async () => {
    const view = await open();
    await pick(view, new File(['1'], 'a.vtt'));
    expect(view.queryByText(/written as/)).toBeNull();

    await pick(view, new File(['1'], 'a.srt'));
    expect(view.getByText(/written as/)).toBeTruthy();
  });

  it('refuses a file over the limit before uploading it', async () => {
    const view = await open();
    const big = new File(['x'], 'big.srt');
    Object.defineProperty(big, 'size', { value: FORMATS.max_bytes + 1 });
    await pick(view, big);

    expect(view.getByRole('alert').textContent).toContain('larger than 8.0 MB');
    expect((view.getByText('Import', { selector: 'button' }) as HTMLButtonElement).disabled).toBe(
      true
    );
    expect(importTranscript).not.toHaveBeenCalled();
  });

  it('sends the choices, reports what was found and closes', async () => {
    vi.mocked(importTranscript).mockResolvedValue({
      import_uuid: 'i',
      file_uuid: 'f',
      segment_count: 3,
      speaker_count: 1,
      speakers: ['Speaker'],
      duration_seconds: 8,
      word_count: 20,
      warnings: {},
      duplicate_cues: 0,
    });
    const view = await open();
    await pick(view, new File(['1'], 'a.srt'));
    await fireEvent.click(view.getByRole('checkbox', { name: /written as/ }));
    await fireEvent.click(view.getByText('Import', { selector: 'button' }));

    await waitFor(() => expect(importTranscript).toHaveBeenCalled());
    expect(vi.mocked(importTranscript).mock.calls[0]?.[1]).toMatchObject({
      format: 'srt',
      speakerPrefixNames: true,
      runSummary: true,
    });
    await waitFor(() => expect(view.onClose).toHaveBeenCalled());
    expect(toastStore.success).toHaveBeenCalledWith(expect.stringContaining('Lines: 3'));
    expect(toastStore.info).toHaveBeenCalledWith(expect.stringContaining('Only one speaker'));
  });

  it('shows the server reason for a file it cannot read and stays open', async () => {
    vi.mocked(importTranscript).mockRejectedValue({
      response: { status: 422, data: { detail: 'The file is not a valid SRT caption file.' } },
    });
    const view = await open();
    await pick(view, new File(['1'], 'a.srt'));
    await fireEvent.click(view.getByText('Import', { selector: 'button' }));

    await waitFor(() =>
      expect(view.getByTestId('import-error').textContent).toContain('not a valid SRT')
    );
    expect(view.onClose).not.toHaveBeenCalled();
  });

  it.each([
    ['not_utf8', 'The file is not valid UTF-8 text.'],
    ['bad_encoding', 'not valid text in the expected encoding'],
    ['invalid_caption_file', 'not a valid caption file of that format'],
    ['not_an_export', 'not an OpenTranscribe JSON transcript export'],
    ['no_text', 'contains no transcript text'],
    ['unknown_format', 'transcript format is not supported'],
    ['unsupported_language', 'language is not supported'],
    ['empty_file', 'The file is empty.'],
  ])(
    'explains the %s refusal from its reason code, not the server text',
    async (code, sentence) => {
      vi.mocked(importTranscript).mockRejectedValue({
        response: { status: 422, data: { detail: { reason_code: code, message: 'SERVER TEXT' } } },
      });
      const view = await open();
      await pick(view, new File(['1'], 'a.srt'));
      await fireEvent.click(view.getByText('Import', { selector: 'button' }));

      await waitFor(() => expect(view.getByTestId('import-error').textContent).toContain(sentence));
      expect(view.getByTestId('import-error').textContent).not.toContain('SERVER TEXT');
    }
  );

  it('keeps the size sentence for a too_large refusal', async () => {
    vi.mocked(importTranscript).mockRejectedValue({
      response: { status: 413, data: { detail: { reason_code: 'too_large', message: 'x' } } },
    });
    const view = await open();
    await pick(view, new File(['1'], 'a.srt'));
    await fireEvent.click(view.getByText('Import', { selector: 'button' }));
    await waitFor(() =>
      expect(view.getByTestId('import-error').textContent).toContain('larger than')
    );
  });

  it('sends the chosen collection and reports duplicate cues', async () => {
    vi.mocked(importTranscript).mockResolvedValue({
      import_uuid: 'i',
      file_uuid: 'f',
      segment_count: 4,
      speaker_count: 2,
      speakers: ['A', 'B'],
      duration_seconds: 8,
      word_count: 20,
      warnings: {},
      duplicate_cues: 2,
    });
    const view = await open();
    await pick(view, new File(['1'], 'a.srt'));
    const picker = await waitFor(() => view.getByLabelText('Add to a collection'));
    await fireEvent.change(picker, { target: { value: 'c-1' } });
    await fireEvent.click(view.getByText('Import', { selector: 'button' }));

    await waitFor(() => expect(importTranscript).toHaveBeenCalled());
    expect(vi.mocked(importTranscript).mock.calls[0]?.[1]).toMatchObject({
      collectionUuid: 'c-1',
    });
    expect(toastStore.info).toHaveBeenCalledWith(expect.stringContaining('repeat an earlier line'));
  });
});
