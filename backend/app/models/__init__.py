"""
SQLAlchemy ORM models for OpenTranscribe.

This package contains database models for all entities in the system.
"""

from .audit_outbox import AuditOutbox
from .auth_config import AuthConfig
from .auth_config import AuthConfigAudit
from .chat import ChatConversation
from .chat import ChatMessage
from .chat import ChatMessageSource
from .chat import ChatProject
from .collection import Collection
from .collection import CollectionMember
from .content_hold import ContentHold
from .content_hold import ContentHoldFile
from .custom_vocabulary import CustomVocabulary
from .data_subject_request import DataSubjectRequest
from .email_notification_config import EmailNotificationConfig
from .email_notification_config import WatchSourceEmail
from .erasure import ErasureLedgerEntry
from .erasure import ErasureReceipt
from .file_facts import FileFacts
from .group import GroupMapping
from .group import UserGroup
from .group import UserGroupMember
from .hidden_media import UserHiddenMedia
from .invitation import EmailVerificationToken
from .invitation import UserInvitation
from .legal_acceptance import LegalAcceptance
from .live_session import LiveSession
from .live_session import LiveSessionCheckpoint
from .llm_task_assignment import LLMTaskAssignment
from .llm_token_budget import LLMTokenBudget
from .media import Analytics
from .media import Comment
from .media import FileStatus
from .media import MediaFile
from .media import Task
from .media import TranscriptSegment
from .model_licence_acceptance import ModelLicenceAcceptance
from .organization import Organization
from .organization import OrganizationMembership
from .organization_policy import OrganizationPolicy
from .password_history import PasswordHistory
from .password_reset import PasswordResetToken
from .pipeline_stage_record import PipelineStageRecord
from .pipeline_timing import FilePipelineTiming
from .privacy_export import PrivacyExport
from .privacy_purge_pending import PrivacyPurgePending
from .prompt import SummaryPrompt
from .prompt import UserSetting
from .refresh_token import RefreshToken
from .scim_token import SCIMToken
from .search_embedding_space import SearchEmbeddingSpace
from .search_embedding_space import SearchTenantSpace
from .search_index_run import SearchIndexRun
from .service_token import ServiceToken
from .sharing import CollectionShare
from .sharing import TagShare
from .speaker import Speaker
from .speaker import SpeakerCluster
from .speaker import SpeakerClusterMember
from .speaker import SpeakerCollection
from .speaker import SpeakerCollectionMember
from .speaker import SpeakerMatch
from .speaker import SpeakerProfile
from .speaker_identity_event import SpeakerIdentityEvent
from .support_access import SupportAccessGrant
from .support_access import SupportAccessUse
from .system_settings import SystemSettings
from .tag import FileTag
from .tag import Tag
from .takedown import TakedownNotice
from .takedown import TakedownNoticeFile
from .takedown import TakedownNotification
from .topic import TopicSuggestion
from .upload_batch import UploadBatch
from .usage_event import UsageEvent
from .user import User
from .user_asr_settings import UserASRSettings
from .user_diarization_settings import UserDiarizationSettings
from .user_llm_settings import UserLLMSettings
from .user_media_source import UserMediaSource
from .user_mfa import UserMFA
from .voiceprint_consent_record import VoiceprintConsentRecord
from .voiceprint_upgrade import SpeakerIdentityReview
from .voiceprint_upgrade import VoiceprintUpgradeItem
from .voiceprint_upgrade import VoiceprintUpgradeRun
from .watch_source import WatchSource
from .watch_source import WatchSourceFile

__all__ = [
    "User",
    "MediaFile",
    "TranscriptSegment",
    "FileTag",
    "Tag",
    "Speaker",
    "SpeakerProfile",
    "Comment",
    "Task",
    "FileStatus",
    "Analytics",
    "Collection",
    "ContentHold",
    "ContentHoldFile",
    "CollectionMember",
    "SpeakerCluster",
    "SpeakerClusterMember",
    "SpeakerMatch",
    "SpeakerCollection",
    "SpeakerCollectionMember",
    "SummaryPrompt",
    "UserSetting",
    "UserLLMSettings",
    "UserASRSettings",
    "UserDiarizationSettings",
    "UserMediaSource",
    "CustomVocabulary",
    "TopicSuggestion",
    "SCIMToken",
    "SearchEmbeddingSpace",
    "SearchIndexRun",
    "SearchTenantSpace",
    "ServiceToken",
    "SystemSettings",
    "TakedownNotice",
    "TakedownNoticeFile",
    "TakedownNotification",
    "RefreshToken",
    "UserMFA",
    "LegalAcceptance",
    "PasswordHistory",
    "PasswordResetToken",
    "UserInvitation",
    "EmailVerificationToken",
    "AuthConfig",
    "AuthConfigAudit",
    "AuditOutbox",
    "UserGroup",
    "UserGroupMember",
    "UserHiddenMedia",
    "GroupMapping",
    "CollectionShare",
    "TagShare",
    "UploadBatch",
    "FilePipelineTiming",
    "PipelineStageRecord",
    "LLMTaskAssignment",
    "LiveSession",
    "LiveSessionCheckpoint",
    "VoiceprintUpgradeRun",
    "ModelLicenceAcceptance",
    "VoiceprintUpgradeItem",
    "SpeakerIdentityReview",
    "FileFacts",
    "WatchSource",
    "WatchSourceFile",
    "EmailNotificationConfig",
    "WatchSourceEmail",
    "Organization",
    "OrganizationMembership",
    "OrganizationPolicy",
    "UsageEvent",
    "LLMTokenBudget",
    "PrivacyPurgePending",
    "PrivacyExport",
    "DataSubjectRequest",
    "VoiceprintConsentRecord",
    "ChatConversation",
    "ChatMessage",
    "ChatMessageSource",
    "ChatProject",
    "ErasureLedgerEntry",
    "ErasureReceipt",
    "SupportAccessGrant",
    "SupportAccessUse",
    "SpeakerIdentityEvent",
]
