import { beforeEach, describe, expect, it, vi } from 'vitest';
import axiosInstance from '$lib/axios';
import {
  acceptedExtensions,
  formatForFileName,
  getTranscriptFormats,
  importTranscript,
  type TranscriptFormat,
} from './imports';

vi.mock('$lib/axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

const FORMATS: TranscriptFormat[] = [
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
];

describe('imports api', () => {
  beforeEach(() => vi.clearAllMocks());

  it('reads the formats from the server', async () => {
    vi.mocked(axiosInstance.get).mockResolvedValue({
      data: { formats: FORMATS, max_bytes: 8388608 },
    });
    const result = await getTranscriptFormats();
    expect(axiosInstance.get).toHaveBeenCalledWith('/imports/formats');
    expect(result.max_bytes).toBe(8388608);
  });

  it('sends the format and only the options the person set', async () => {
    vi.mocked(axiosInstance.post).mockResolvedValue({ data: { file_uuid: 'f' } });
    await importTranscript(new File(['x'], 'a.srt'), {
      format: 'srt',
      title: '  Standup ',
      language: '',
      recordedDate: '2024-03-15',
      speakerPrefixNames: true,
      runSummary: true,
    });

    const [url, form] = vi.mocked(axiosInstance.post).mock.calls[0] as [string, FormData];
    expect(url).toBe('/imports/transcript');
    expect(Object.fromEntries([...form.entries()].filter(([k]) => k !== 'file'))).toEqual({
      format: 'srt',
      title: 'Standup',
      recorded_date: '2024-03-15',
      speaker_prefix_names: 'true',
    });
    expect((form.get('file') as File).name).toBe('a.srt');
  });

  it('says so when the summary is switched off (the server default is on)', async () => {
    vi.mocked(axiosInstance.post).mockResolvedValue({ data: {} });
    await importTranscript(new File(['x'], 'a.vtt'), { format: 'vtt', runSummary: false });
    const form = vi.mocked(axiosInstance.post).mock.calls[0]?.[1] as FormData;
    expect(form.get('run_summary')).toBe('false');
  });

  it('picks the format from the extension, case-insensitively, or none', () => {
    expect(formatForFileName('Meeting.SRT', FORMATS)?.token).toBe('srt');
    expect(formatForFileName('export.json', FORMATS)?.token).toBe('ot_json');
    expect(formatForFileName('notes.docx', FORMATS)).toBeNull();
  });

  it('lists every extension for the file picker', () => {
    expect(acceptedExtensions(FORMATS)).toBe('.srt,.vtt,.json');
  });
});
