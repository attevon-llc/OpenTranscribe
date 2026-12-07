/**
 * API client for admin settings management
 */

import axiosInstance from '$lib/axios';

export interface RetryConfig {
  max_retries: number;
  retry_limit_enabled: boolean;
  /** Queued or running transcriptions per user before later ones wait behind other users' (0 = off). */
  fair_share_threshold: number;
}

export interface RetryConfigUpdate {
  max_retries?: number;
  retry_limit_enabled?: boolean;
  fair_share_threshold?: number;
}

export interface GarbageCleanupConfig {
  garbage_cleanup_enabled: boolean;
  max_word_length: number;
}

export interface GarbageCleanupConfigUpdate {
  garbage_cleanup_enabled?: boolean;
  max_word_length?: number;
}

/**
 * Media playback (`playback.*` system settings): whether video the browser cannot decode is
 * transcoded on the fly or plays audio only, the picture height of that transcode, and whether it
 * may use the card's hardware encoder (NVENC) while one is free.
 */
export interface PlaybackConfig {
  video_transcode: 'auto' | 'off';
  max_height: 480 | 720 | 1080;
  video_encoder: 'auto' | 'cpu';
  storage_mode: 'on_demand' | 'pre_render';
}

export type PlaybackConfigUpdate = Partial<PlaybackConfig>;

/** The deployment-wide auto-summary switch (`/admin/system/ai-summary`). */
export interface SystemAiSummarySetting {
  ai_summary_enabled: boolean;
  scope: 'system';
}

export class AdminSettingsApi {
  private static readonly BASE_PATH = '/admin';

  /**
   * Get retry configuration (admin only)
   */
  static async getRetryConfig(): Promise<RetryConfig> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/settings/retry-config`);
    return response.data;
  }

  /**
   * Update retry configuration (admin only)
   */
  static async updateRetryConfig(config: RetryConfigUpdate): Promise<RetryConfig> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/settings/retry-config`, config);
    return response.data;
  }

  /**
   * Get garbage cleanup configuration (admin only)
   */
  static async getGarbageCleanupConfig(): Promise<GarbageCleanupConfig> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/settings/garbage-cleanup`);
    return response.data;
  }

  /**
   * Update garbage cleanup configuration (admin only)
   */
  static async updateGarbageCleanupConfig(
    config: GarbageCleanupConfigUpdate
  ): Promise<GarbageCleanupConfig> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/settings/garbage-cleanup`, config);
    return response.data;
  }

  /**
   * Get the media playback configuration (admin only)
   */
  static async getPlaybackConfig(): Promise<PlaybackConfig> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/settings/playback`);
    return response.data;
  }

  /**
   * Update the media playback configuration (admin only)
   */
  static async updatePlaybackConfig(config: PlaybackConfigUpdate): Promise<PlaybackConfig> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/settings/playback`, config);
    return response.data;
  }

  /**
   * Queue a stored render of every existing video that needs one (admin only). Needs
   * `storage_mode` `pre_render`; the pass runs in the background.
   */
  static async startPreRenderBackfill(): Promise<{ status: 'queued' }> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/playback/pre-render`);
    return response.data;
  }

  /**
   * Set the deployment-wide auto-summary switch (admin only).
   *
   * `enabled` is a QUERY parameter on this route, not a body field: the handler declares a
   * bare `bool`, so a JSON body is refused with a 422.
   */
  static async setSystemAiSummary(enabled: boolean): Promise<SystemAiSummarySetting> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/system/ai-summary`, null, {
      params: { enabled },
    });
    return response.data;
  }
}
