/**
 * Whether a file has media to play, show a waveform for, download or re-transcribe.
 *
 * An imported transcript (`source_kind === 'import'`) is a library file with segments and NO
 * media. Every gate on the file page that mounts a player, fetches a stream URL, offers a media
 * download or a re-transcription asks this one question, so a new surface cannot forget the
 * rule. The server refuses the same requests (404/409); this keeps the page from making them.
 */
export interface FileOrigin {
  source_kind?: string | null;
}

/** The value the server stamps on an imported transcript. */
export const SOURCE_KIND_IMPORT = 'import';

export function hasPlayableMedia(file: FileOrigin | null | undefined): boolean {
  return file?.source_kind !== SOURCE_KIND_IMPORT;
}

/** An imported transcript: a file with no media. */
export function isImportedTranscript(file: FileOrigin | null | undefined): boolean {
  return !hasPlayableMedia(file);
}
