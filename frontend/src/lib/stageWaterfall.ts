/**
 * Lays a file's stage records out as waterfall rows (#1171). Pure: the component renders what
 * this returns, and the table a screen reader gets is built from the same rows as the bars.
 */
import type { StageRecord } from '$lib/api/stageTimings';

export interface WaterfallRow {
  uuid: string;
  stage: string;
  /** The engine's `queue` record: time spent waiting, not running. */
  isQueueWait: boolean;
  /** 1 for the first run of a stage, 2+ for a retry. */
  attempt: number;
  failed: boolean;
  device: string | null;
  startOffsetMs: number;
  durationMs: number;
  /** Bar position and width as percentages of the whole timeline. */
  leftPct: number;
  widthPct: number;
}

export const MIN_BAR_PCT = 0.5;

export function buildWaterfall(records: StageRecord[]): { rows: WaterfallRow[]; totalMs: number } {
  if (!records.length) return { rows: [], totalMs: 0 };
  const timed = records.map((r) => ({ r, start: Date.parse(r.started_at) }));
  const origin = Math.min(...timed.map((t) => t.start));
  const totalMs = Math.max(...timed.map(({ r, start }) => start - origin + r.duration_ms), 1);
  const seen = new Map<string, number>();
  const rows = timed.map(({ r, start }): WaterfallRow => {
    const attempt = (seen.get(r.stage) ?? 0) + 1;
    seen.set(r.stage, attempt);
    const startOffsetMs = start - origin;
    return {
      uuid: r.uuid,
      stage: r.stage,
      isQueueWait: r.stage === 'queue',
      attempt,
      failed: r.outcome === 'failure',
      device: r.device,
      startOffsetMs,
      durationMs: r.duration_ms,
      leftPct: (startOffsetMs / totalMs) * 100,
      widthPct: Math.max((r.duration_ms / totalMs) * 100, MIN_BAR_PCT),
    };
  });
  return { rows, totalMs };
}

/** `850` -> `"850 ms"`, `12_340` -> `"12.3 s"`, `185_000` -> `"3m 5s"`. */
export function formatStageMs(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const total = Math.round(ms / 1000);
  return `${Math.floor(total / 60)}m ${total % 60}s`;
}

const OTHER_STAGE_LABEL_KEY = 'fileProcessing.waterfall.stage.other';

export const STAGE_LABEL_KEYS: Record<string, string> = {
  queue: 'fileProcessing.waterfall.stage.queue',
  fetch: 'fileProcessing.waterfall.stage.fetch',
  decode: 'fileProcessing.waterfall.stage.decode',
  preprocess: 'fileProcessing.waterfall.stage.preprocess',
  vad: 'fileProcessing.waterfall.stage.vad',
  asr: 'fileProcessing.waterfall.stage.asr',
  diarization: 'fileProcessing.waterfall.stage.diarization',
  speaker_assignment: 'fileProcessing.waterfall.stage.speaker_assignment',
  embed: 'fileProcessing.waterfall.stage.embed',
  assemble: 'fileProcessing.waterfall.stage.assemble',
  redact: 'fileProcessing.waterfall.stage.redact',
  finalize: 'fileProcessing.waterfall.stage.finalize',
  speaker_embedding: 'fileProcessing.waterfall.stage.speaker_embedding',
  postprocess: 'fileProcessing.waterfall.stage.postprocess',
  search_indexing: 'fileProcessing.waterfall.stage.search_indexing',
  other: OTHER_STAGE_LABEL_KEY,
};

export function stageLabelKey(stage: string): string {
  return STAGE_LABEL_KEYS[stage] ?? OTHER_STAGE_LABEL_KEY;
}

/** The device a stage ran on (`pipeline_stage_record.device`, CHECK `cpu`/`gpu`). */
export const DEVICE_LABEL_KEYS: Record<string, string> = {
  cpu: 'fileProcessing.waterfall.device.cpu',
  gpu: 'fileProcessing.waterfall.device.gpu',
};

/** The label key of a stage's device, or `null` when none was recorded or it is unknown. */
export function deviceLabelKey(device: string | null): string | null {
  return device ? DEVICE_LABEL_KEYS[device] ?? null : null;
}
