/**
 * API client for transcript import (`/imports`, #797): bring in a transcript that did not come
 * from our speech recognition (SRT, WebVTT, SBV, an OpenTranscribe JSON export).
 *
 * The formats, their extensions and the size limit come from `GET /imports/formats`, so the
 * dialog keeps no list of its own. The format is always sent explicitly; the file name only picks
 * the dialog's initial choice (`formatForFileName`).
 */
import type { components } from '$lib/api/generated/openapi';
import axiosInstance from '$lib/axios';

export type TranscriptFormat = components['schemas']['TranscriptFormat'];
export type TranscriptFormats = components['schemas']['TranscriptFormatsResponse'];
export type TranscriptImportAccepted = components['schemas']['TranscriptImportAccepted'];

/** What a person chose in the dialog; `undefined` / empty values are not sent. */
export interface TranscriptImportOptions {
  format: string;
  title?: string;
  /** Whisper language code (`en`); empty = not specified. */
  language?: string;
  /** `YYYY-MM-DD`. */
  recordedDate?: string;
  speakerPrefixNames?: boolean;
  runSummary?: boolean;
  collectionUuid?: string;
}

export async function getTranscriptFormats(): Promise<TranscriptFormats> {
  const { data } = await axiosInstance.get<TranscriptFormats>('/imports/formats');
  return data;
}

/** Import one transcript file. Resolves when the server has read it and queued the import (202). */
export async function importTranscript(
  file: File,
  options: TranscriptImportOptions
): Promise<TranscriptImportAccepted> {
  const form = new FormData();
  form.append('file', file);
  form.append('format', options.format);
  if (options.title?.trim()) form.append('title', options.title.trim());
  if (options.language) form.append('language', options.language);
  if (options.recordedDate) form.append('recorded_date', options.recordedDate);
  if (options.speakerPrefixNames) form.append('speaker_prefix_names', 'true');
  if (options.runSummary === false) form.append('run_summary', 'false');
  if (options.collectionUuid) form.append('collection_uuid', options.collectionUuid);
  // The instance defaults to JSON, under which axios serialises a FormData body to JSON; naming
  // multipart makes axios pass the form through and the browser add the boundary.
  const { data } = await axiosInstance.post<TranscriptImportAccepted>('/imports/transcript', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return data;
}

/** The format whose extension the file name ends with, or `null` (the person then chooses). */
export function formatForFileName(
  name: string,
  formats: readonly TranscriptFormat[]
): TranscriptFormat | null {
  const lower = name.toLowerCase();
  return formats.find((f) => f.extensions.some((ext) => lower.endsWith(ext))) ?? null;
}

/** Every accepted extension, for the file input's `accept` attribute. */
export function acceptedExtensions(formats: readonly TranscriptFormat[]): string {
  return formats.flatMap((f) => f.extensions).join(',');
}

/** The refusal reasons the server names (`detail.reason_code`); each has an `importTranscript.reason.*` sentence. */
export const IMPORT_REASON_CODES = [
  'empty_file',
  'too_large',
  'unknown_format',
  'unsupported_language',
  'not_utf8',
  'bad_encoding',
  'invalid_caption_file',
  'not_an_export',
  'no_text',
] as const;
export type ImportReasonCode = (typeof IMPORT_REASON_CODES)[number];

/** Each refusal reason's sentence, as explicit literal keys (no key is built by interpolation). */
export const IMPORT_REASON_KEYS: Record<ImportReasonCode, string> = {
  empty_file: 'importTranscript.reason.empty_file',
  too_large: 'importTranscript.reason.too_large',
  unknown_format: 'importTranscript.reason.unknown_format',
  unsupported_language: 'importTranscript.reason.unsupported_language',
  not_utf8: 'importTranscript.reason.not_utf8',
  bad_encoding: 'importTranscript.reason.bad_encoding',
  invalid_caption_file: 'importTranscript.reason.invalid_caption_file',
  not_an_export: 'importTranscript.reason.not_an_export',
  no_text: 'importTranscript.reason.no_text',
};

/** The closed reason code of a refused import, or `null` for any other error. */
export function importReasonCode(error: unknown): ImportReasonCode | null {
  const code = (error as { response?: { data?: { detail?: { reason_code?: unknown } } } })?.response
    ?.data?.detail?.reason_code;
  return IMPORT_REASON_CODES.find((known) => known === code) ?? null;
}
