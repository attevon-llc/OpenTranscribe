/**
 * The per-file transcription model choices of the upload wizard and the reprocess dialog, with
 * what each one returns (issue #1243).
 *
 * "Use my setting" is whatever the user's active transcription would run (their saved provider
 * and model, else this server's model), and "Fast" is the lightweight local model. Their speaker
 * and timing flags come from the same ASR catalog as the Settings pickers: nothing is named
 * here by hand, so a catalog change reaches every surface.
 */
import {
  ASRSettingsApi,
  type ASRProviderInfo,
  type ASRStatusResponse,
  type LocalModelFamily,
} from '$lib/api/asrSettings';
import { modelCapability, type ModelCapability } from './asrCapabilities';

/** The one model the Fast option requests; it runs on this server's engine like any other. */
export const FAST_MODEL = 'base';

export interface PerFileFacts {
  providers: ASRProviderInfo[];
  status: ASRStatusResponse;
}

export interface PerFileOption {
  /** What is sent as `whisper_model`; null keeps the user's transcription setting. */
  value: string | null;
  kind: 'default' | 'fast' | 'local';
  /** Set on a downloaded local model of the engine path: the group it is listed under. */
  family: LocalModelFamily | null;
  /** Runs on this server (its speakers come from this server's detector). */
  local: boolean;
  /** Cloud vendor shown in the label; null for this server. */
  vendor: string | null;
  model: string;
  /** Null when the catalog does not list the model: no flags are claimed. */
  capability: ModelCapability | null;
}

/** The option's name as ONE translated string (no fragments glued together). */
export function optionName(
  option: PerFileOption,
  translate: (key: string, vars?: Record<string, string>) => string
): string {
  if (option.kind === 'fast') return translate('uploader.fastProcessingOption');
  if (option.kind === 'local') return option.model;
  return option.vendor
    ? translate('uploader.cloudDefaultOption', { provider: option.vendor, model: option.model })
    : translate('uploader.highQualityOption', { model: option.model });
}

/** Null when either call fails: the picker then shows its options without flags. */
export async function loadPerFileFacts(): Promise<PerFileFacts | null> {
  try {
    const [catalog, status] = await Promise.all([
      ASRSettingsApi.getProviders(),
      ASRSettingsApi.getStatus(),
    ]);
    return { providers: catalog.providers, status };
  } catch {
    return null;
  }
}

/** The provider and model that "use the admin's setting" resolves to. */
function defaultTarget(
  status: PerFileFacts['status'] | undefined,
  adminModel: string
): { cloud: boolean; providerId: string; model: string } {
  const cloud = status?.is_cloud_provider === true && !!status.active_provider;
  if (!cloud) return { cloud, providerId: 'local', model: adminModel };
  return {
    cloud,
    providerId: status?.active_provider as string,
    model: status?.active_model ?? '',
  };
}

/**
 * The engine cannot run the Fast model: the catalog does not offer it (the engine does not serve
 * it) or its files are not downloaded.
 */
function fastModelMissing(providers: ASRProviderInfo[]): boolean {
  const local = providers.find((p) => p.id === 'local');
  return local?.models.find((m) => m.id === FAST_MODEL)?.downloaded !== true;
}

/** The downloaded local models of the engine path, except the one the first option already runs. */
function engineLocalOptions(
  facts: PerFileFacts | null,
  runningModel: string | null
): PerFileOption[] {
  // The engine loads models lazily, so only there can any downloaded model be chosen per file.
  if (!facts?.status.engine_backend_active || facts.status.deployment_mode === 'lite') return [];
  const providers = facts.providers;
  const local = providers.find((p) => p.id === 'local');
  return (local?.models ?? [])
    .filter((m) => m.downloaded && m.family && m.id !== FAST_MODEL && m.id !== runningModel)
    .map(
      (m): PerFileOption => ({
        value: m.id,
        kind: 'local',
        family: m.family ?? null,
        local: true,
        vendor: null,
        model: m.display_name,
        capability: modelCapability(providers, 'local', m.id),
      })
    );
}

/**
 * The options in display order. Lite transcribes in the cloud only, so it has no Fast option
 * (the server refuses a per-file model there), and the Fast option is left out while the catalog
 * does not offer its model or it is not downloaded (the engine cannot run it and the server
 * refuses the choice). Where the engine serves transcription every
 * downloaded local model is offered after them, so a Parakeet or a larger Whisper model can be
 * chosen for one file; the Python path can only run its pinned model.
 */
export function perFileOptions(facts: PerFileFacts | null, adminModel: string): PerFileOption[] {
  const status = facts?.status;
  const providers = facts?.providers ?? [];
  const { cloud, providerId, model } = defaultTarget(status, adminModel);
  const info = providers.find((p) => p.id === providerId);
  const options: PerFileOption[] = [
    {
      value: null,
      kind: 'default',
      family: null,
      local: !cloud,
      vendor: cloud ? info?.display_name ?? providerId : null,
      model,
      capability: facts ? modelCapability(providers, providerId, model) : null,
    },
  ];
  if (status?.deployment_mode !== 'lite' && !fastModelMissing(providers)) {
    options.push({
      value: FAST_MODEL,
      kind: 'fast',
      family: null,
      local: true,
      vendor: null,
      model: FAST_MODEL,
      capability: facts ? modelCapability(providers, 'local', FAST_MODEL) : null,
    });
  }
  options.push(...engineLocalOptions(facts, cloud ? null : model));
  return options;
}
