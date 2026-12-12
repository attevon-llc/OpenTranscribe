/**
 * TypeScript types for speaker clustering and global speaker management.
 */

interface GenderComposition {
  male_count: number;
  female_count: number;
  unknown_count: number;
  total_with_gender: number;
  dominant_gender: string | null;
  gender_coherence: number | null;
  gender_label: string | null;
  has_gender_conflict: boolean;
}

export interface SpeakerCluster {
  uuid: string;
  label: string | null;
  description: string | null;
  user_id: number;
  member_count: number;
  promoted_to_profile_id: number | null;
  promoted_to_profile_uuid: string | null;
  promoted_to_profile_name: string | null;
  promoted_to_profile_avatar_url: string | null;
  suggested_name: string | null;
  quality_score: number | null;
  min_similarity: number | null;
  separation_score: number | null;
  gender_composition: GenderComposition | null;
  created_at: string;
  updated_at: string;
}

export interface SpeakerClusterMember {
  uuid: string;
  speaker_uuid: string;
  speaker_name: string;
  display_name: string | null;
  suggested_name: string | null;
  media_file_uuid: string | null;
  media_file_title: string | null;
  confidence: number;
  margin: number | null;
  verified: boolean;
  predicted_gender: string | null;
  predicted_age_range: string | null;
  gender_confidence: number | null;
  gender_confirmed_by_user: boolean;
  has_audio_clip: boolean;
  created_at: string | null;
}

export interface SpeakerClusterDetail extends SpeakerCluster {
  members: SpeakerClusterMember[];
}

export interface SpeakerInboxItem {
  speaker_uuid: string;
  speaker_name: string;
  display_name: string | null;
  suggested_name: string | null;
  suggestion_source: string | null;
  confidence: number | null;
  media_file_uuid: string | null;
  media_file_title: string | null;
  media_file_duration: number | null;
  cluster_uuid: string | null;
  cluster_label: string | null;
  cluster_member_count: number;
  verified: boolean;
  predicted_gender: string | null;
  predicted_age_range: string | null;
  created_at: string | null;
}

/** One keyset page; `total` is counted on the first page only (`null` on later ones). */
export interface PaginatedResponse<T> {
  items: T[];
  total: number | null;
  per_page: number;
  /** Cursor of the page after this one; `null` on the last page. */
  next_cursor: string | null;
  labeled_count?: number;
  unlabeled_count?: number;
  last_clustered_at?: string | null;
}

export interface BatchVerifyResponse {
  updated_count: number;
  failed_count: number;
  errors: string[];
  /** Speakers skipped because the user earlier unassigned/rejected that identity. */
  blocked_speaker_uuids: string[];
}

export interface ReclusterResponse {
  status: string;
  task_id: string | null;
  message: string;
}

export interface MinorityAnalysisItem {
  speaker_uuid: string;
  speaker_name: string;
  predicted_gender: string;
  sim_to_centroid: number;
  avg_sim_to_majority: number;
  avg_sim_to_minority_peers: number | null;
  outlier_score: number;
  recommendation: 'likely_outlier' | 'borderline' | 'likely_valid';
}

export interface OutlierAnalysisResponse {
  cluster_uuid: string;
  majority_gender: string;
  minority_gender: string;
  minority_analysis: MinorityAnalysisItem[];
}

export interface SpeakerProfile {
  uuid: string;
  name: string;
  description: string | null;
  embedding_count: number;
  instance_count?: number;
  media_count?: number;
  predicted_gender: string | null;
  /** `needs_sample` once the voiceprint upgrade left the profile with no usable voice. */
  voice_state?: 'ok' | 'needs_sample';
  source_cluster_id: number | null;
  created_at: string;
  updated_at: string;
  avatar_url?: string | null;
  is_shared?: boolean;
  owner_name?: string | null;
}
