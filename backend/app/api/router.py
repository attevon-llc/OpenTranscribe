import logging
from enum import Enum

from fastapi import APIRouter

from .endpoints import auth
from .endpoints import chat
from .endpoints import tags
from .endpoints.access import groups
from .endpoints.access import support_access
from .endpoints.accounts import admin_accounts
from .endpoints.accounts import admin_approvals
from .endpoints.accounts import admin_service_accounts
from .endpoints.accounts import legal
from .endpoints.accounts import legal_processing_gate
from .endpoints.accounts import user_settings
from .endpoints.accounts import users
from .endpoints.asr import asr_provider_policy
from .endpoints.asr import asr_settings
from .endpoints.asr import custom_vocabulary
from .endpoints.audit import admin_audit_content_access
from .endpoints.audit import admin_audit_integrity
from .endpoints.audit import admin_audit_logs
from .endpoints.audit import org_admin_audit
from .endpoints.auth import admin_email_readiness
from .endpoints.auth import admin_group_mappings
from .endpoints.auth import admin_identity
from .endpoints.auth import auth_config
from .endpoints.auth import auth_email_delivery
from .endpoints.auth import directory_sync_settings
from .endpoints.backup import backup_settings
from .endpoints.backup import media_mirror_settings
from .endpoints.clustering import speaker_clusters
from .endpoints.diarization import diarization_settings
from .endpoints.embeddings import embedding_migration
from .endpoints.embeddings import speaker_attribute_migration
from .endpoints.engine_roles import admin_engine_roles
from .endpoints.engine_roles import engine_settings
from .endpoints.erasure_receipt import erasure_receipts
from .endpoints.files import comments
from .endpoints.files import router as files_router
from .endpoints.files import user_files
from .endpoints.files.management import router as file_management_router
from .endpoints.holds import admin_holds
from .endpoints.holds import org_admin_holds
from .endpoints.jobs import tasks
from .endpoints.live import live
from .endpoints.llm import admin_llm_budget
from .endpoints.llm import bedrock_settings
from .endpoints.llm import llm_settings
from .endpoints.llm import llm_status
from .endpoints.llm import usage
from .endpoints.local_models import asr_local_model
from .endpoints.local_models import local_model_precision
from .endpoints.local_models import local_models
from .endpoints.media_collections import media_collections
from .endpoints.media_sources import media_private_hosts
from .endpoints.media_sources import youtube_settings
from .endpoints.organizations import admin_removed_members
from .endpoints.organizations import org_admin
from .endpoints.organizations import org_admin_ownership
from .endpoints.organizations import org_admin_policy
from .endpoints.playback import admin_playback_settings
from .endpoints.privacy import org_admin_erasure
from .endpoints.privacy import privacy
from .endpoints.privacy import privacy_consent
from .endpoints.privacy import privacy_rights
from .endpoints.privacy import self_erasure
from .endpoints.privacy import speaker_profile_privacy
from .endpoints.redaction import redaction_settings
from .endpoints.scim import admin_scim_tokens
from .endpoints.search import org_admin_search_model
from .endpoints.search import search
from .endpoints.search import search_chunking
from .endpoints.search import search_index_health
from .endpoints.search import search_models
from .endpoints.search import search_occurrences
from .endpoints.search import search_rebuild
from .endpoints.search import search_reindex
from .endpoints.search import search_spaces
from .endpoints.search import search_synonyms
from .endpoints.speakers import speaker_profiles
from .endpoints.speakers import speakers
from .endpoints.storage import admin_storage_integrity
from .endpoints.summaries import prompts
from .endpoints.summaries import summarization
from .endpoints.summaries import summary_access
from .endpoints.summaries import topics
from .endpoints.system import admin
from .endpoints.system import admin_maintenance
from .endpoints.system import admin_settings
from .endpoints.system import admin_telemetry
from .endpoints.system import first_run_wizard
from .endpoints.system import system
from .endpoints.system import version
from .endpoints.takedown import admin_quarantine
from .endpoints.takedown import admin_takedown_notices
from .endpoints.takedown import org_admin_takedown
from .endpoints.takedown import takedown_notices_user
from .endpoints.transcript_import import imports
from .endpoints.transcription import admin_timing
from .endpoints.transcription import pipeline_settings
from .endpoints.transcription import transcription_defaults
from .endpoints.transcripts import transcript_segments
from .endpoints.voiceprint_upgrade import speaker_reviews
from .endpoints.voiceprint_upgrade import voiceprint_upgrade
from .endpoints.watch_sources import watch_sources
from .websockets import endpoint as websocket_endpoint

logger = logging.getLogger(__name__)

api_router = APIRouter()


# Function to include routers with proper route handling for consistent frontend-backend communication
def include_router_with_consistency(
    router: APIRouter,
    prefix: str,
    tags: list[str | Enum] | None = None,
    capability: str | None = None,
    platform_admin_bypass: bool = True,
    refuse_under_grant: bool | None = None,
) -> None:
    """Include a router with consistent route handling that works both with and without trailing slashes

    This ensures consistent API behavior regardless of whether the frontend sends requests
    with or without trailing slashes, which is important for production with nginx.

    Args:
        router: The router to include
        prefix: The prefix for the router (e.g., '/users')
        tags: Tags for the router for API documentation
        capability: Optional capability key gating the whole router — routes
            return 404 when the deployment's capability resolver disables it
            (community default: everything enabled, so no behavior change;
            platform staff bypass applies). See app.core.capabilities.
        platform_admin_bypass: Let superusers through a disabled capability.
            Off for deployment-locked surfaces, which no account may reach.
        refuse_under_grant: Answer 403 ``support_grant_action_not_permitted`` to a request
            carrying a support-access grant header. ``None`` (default) means "yes for every
            ``/admin`` prefix, no otherwise": a grant is for in-product diagnosis of one
            tenant and never reaches deployment administration, chat/LLM, search or
            account surfaces (#1122).
    """
    if tags is None:
        tags = [prefix.strip("/")]  # Default tag based on prefix

    # Ensure prefix starts with / but doesn't end with one
    normalized_prefix = "/" + prefix.strip("/")
    if refuse_under_grant is None:
        refuse_under_grant = normalized_prefix == "/admin" or normalized_prefix.startswith(
            "/admin/"
        )

    from fastapi import Depends

    dependencies = []
    if capability is not None:
        from app.api.capability_dependency import require_capability

        dependencies.append(
            Depends(require_capability(capability, platform_admin_bypass=platform_admin_bypass))
        )
    if refuse_under_grant:
        from .deps_context import refuse_under_support_grant

        dependencies.append(Depends(refuse_under_support_grant))

    # Include the router with the normalized prefix
    api_router.include_router(
        router, prefix=normalized_prefix, tags=tags, dependencies=dependencies or None
    )


# Include routers from different endpoints with consistent path handling
include_router_with_consistency(auth.router, prefix="/auth", tags=["auth"])
include_router_with_consistency(files_router, prefix="/files", tags=["files"])
include_router_with_consistency(file_management_router, prefix="/files", tags=["file-management"])
# Content creation: no support-access grant reaches it (the whole router refuses one).
include_router_with_consistency(
    imports.router, prefix="/imports", tags=["imports"], refuse_under_grant=True
)
include_router_with_consistency(
    search.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_reindex.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_chunking.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_rebuild.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_spaces.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_synonyms.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_index_health.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_models.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(
    search_occurrences.router, prefix="/search", tags=["search"], refuse_under_grant=True
)
include_router_with_consistency(speakers.router, prefix="/speakers", tags=["speakers"])
include_router_with_consistency(
    speaker_profiles.router, prefix="/speaker-profiles", tags=["speaker-profiles"]
)
include_router_with_consistency(
    speaker_clusters.router, prefix="/speaker-clusters", tags=["speaker-clusters"]
)
include_router_with_consistency(comments.router, prefix="/comments", tags=["comments"])
include_router_with_consistency(tags.router, prefix="/tags", tags=["tags"])
# The grantee's own pending-request surface; registered before users.router so
# /users/me/support-access is not read as a /users/{uuid}/... path.
include_router_with_consistency(
    support_access.me_router, prefix="/users/me/support-access", tags=["support-access"]
)
# The subject's own erasure request (issue #1354); before users.router for the same reason.
include_router_with_consistency(
    self_erasure.router, prefix="/users/me/erasure-request", tags=["privacy"]
)
include_router_with_consistency(
    self_erasure.admin_router, prefix="/admin/self-erasure", tags=["admin"]
)
# A speaker profile's consent withdrawal and restriction (issue #1132).
include_router_with_consistency(
    speaker_profile_privacy.router,
    prefix="/privacy/profiles",
    tags=["privacy"],
    refuse_under_grant=True,
)
# Accounts an administrator removed, waiting out their grace period (issue #1104).
include_router_with_consistency(
    admin_removed_members.router, prefix="/admin/removed-members", tags=["admin"]
)
include_router_with_consistency(users.router, prefix="/users", tags=["users"])
include_router_with_consistency(
    support_access.router, prefix="/support-access", tags=["support-access"]
)
include_router_with_consistency(
    watch_sources.router,
    prefix="/watch-sources",
    tags=["watch-sources"],
    capability="watch_sources",
)
include_router_with_consistency(tasks.router, prefix="/tasks", tags=["tasks"])
# The admin.py monolith was split by concern. These routers keep its original registration
# order (stats/users, settings, accounts, identity, audit, maintenance, quarantine).
include_router_with_consistency(admin.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_settings.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_playback_settings.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_accounts.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_identity.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_audit_logs.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_maintenance.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_quarantine.router, prefix="/admin", tags=["admin"])
# The instance administrator's legal holds without a takedown (v467). No capability, like the
# takedown routes: an operator must always be able to act on a legal demand. Refused under a
# support grant by the /admin prefix.
include_router_with_consistency(admin_holds.router, prefix="/admin/holds", tags=["admin"])
include_router_with_consistency(youtube_settings.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(media_private_hosts.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(transcription_defaults.router, prefix="/admin", tags=["admin"])
include_router_with_consistency(admin_timing.router, prefix="/admin", tags=["admin-timing"])
include_router_with_consistency(
    admin_storage_integrity.router, prefix="/admin", tags=["admin-storage-integrity"]
)
# Takedown notice records (issue #1254): the durable history of why a file was taken down.
include_router_with_consistency(
    admin_takedown_notices.router, prefix="/admin", tags=["admin-takedown-notices"]
)
# The signed-in owner's own takedown history. Refused under a support grant: a grant never
# reads what a user was told about their own content.
include_router_with_consistency(
    takedown_notices_user.router,
    prefix="/takedown-notices",
    tags=["takedown-notices"],
    refuse_under_grant=True,
)
# Working the approval queue is user management, so it sits at the admin tier next
# to /admin/users — unlike the switch that creates the queue, which is deployment
# configuration and lives under /admin/auth-config at the super_admin tier.
include_router_with_consistency(
    admin_approvals.router, prefix="/admin/user-approvals", tags=["admin"]
)
# Erasure receipts and single-file erasure (issue #1353). /admin refuses a support grant by
# prefix; the org-admin half is refused under a grant too.
include_router_with_consistency(erasure_receipts.admin_router, prefix="/admin", tags=["admin"])
include_router_with_consistency(
    erasure_receipts.org_router,
    prefix="/org-admin",
    tags=["org-admin"],
    capability="organizations",
    refuse_under_grant=True,
)

# Org-admin tenant administration (audit-log read + GDPR erasure). Gated by the
# "organizations" capability: 404 in the community edition (no orgs), enabled by
# the cloud capability resolver. require_org_admin further gates each route.
include_router_with_consistency(
    org_admin.router,
    prefix="/org-admin",
    tags=["org-admin"],
    capability="organizations",
)
# Scheduled organization and member erasure (issue #1105): same capability and org-admin gate,
# and refused under a support grant (a grant must never schedule an organization's erasure).
include_router_with_consistency(
    org_admin_erasure.router,
    prefix="/org-admin",
    tags=["org-admin"],
    capability="organizations",
    refuse_under_grant=True,
)
# Hand the organization to another administrator (v468): owner only, refused under a grant.
include_router_with_consistency(
    org_admin_ownership.router,
    prefix="/org-admin",
    tags=["org-admin"],
    capability="organizations",
    refuse_under_grant=True,
)
# Organization-scoped quarantine/release (issue #1253). Its own capability so a deployment
# can expose it without the rest of /org-admin; no platform-admin bypass, because these are
# not a platform surface (a superuser gets the same 404 as anyone while the key is off).
include_router_with_consistency(
    org_admin_takedown.router,
    prefix="/org-admin/files",
    tags=["org-admin"],
    capability="org.takedown",
    platform_admin_bypass=False,
)
# The organization admin's audit download (issue #1277), behind its own capability so a deployment
# can offer the read without the export. No platform-admin bypass: a superuser gets the same 404.
# Under a support-access grant it answers 403: audit history is not diagnosis.
include_router_with_consistency(
    org_admin_audit.router,
    prefix="/org-admin/audit-logs",
    tags=["org-admin"],
    capability="org.audit_logs",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
# Organization legal holds (issue #1276): own capability, no platform-admin bypass (platform staff
# are not organization administrators and cannot place or release an organization's hold), and
# refused under a support grant.
include_router_with_consistency(
    org_admin_holds.router,
    prefix="/org-admin/holds",
    tags=["org-admin"],
    capability="org.legal_hold",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
# An organization's privacy policy and redaction floor (issues #1280, #1279): own capability
# (``org.defaults``), no platform-admin bypass, refused under a support grant. The organization is
# always the caller's own (``ctx.org_id``); there is no organization parameter.
include_router_with_consistency(
    org_admin_policy.router,
    prefix="/org-admin/policy",
    tags=["org-admin"],
    capability="org.defaults",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
# An organization's own embedding model (issue #978): own capability, no platform-admin bypass
# (platform staff are not organization administrators), refused under a support grant. The
# organization is always the caller's own (``ctx.org_id``).
include_router_with_consistency(
    org_admin_search_model.router,
    prefix="/org-admin/search-model",
    tags=["org-admin"],
    capability="search.model_choice",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
include_router_with_consistency(
    support_access.org_router,
    prefix="/org-admin/support-access",
    tags=["support-access"],
    capability="organizations",
)
include_router_with_consistency(
    auth_config.router,
    prefix="/admin/auth-config",
    tags=["auth-config"],
    capability="auth.config_ui",
)
# Same prefix, same capability: which mail config carries password resets and
# invitations is auth configuration. It rides here rather than under
# /watch-sources so it survives an edition that disables auto-import.
include_router_with_consistency(
    auth_email_delivery.router,
    prefix="/admin/auth-config",
    tags=["auth-config"],
    capability="auth.config_ui",
)
# Status read for plain admins who invite users; outside the super_admin auth-config
# namespace on purpose. Same capability: it reports on the auth-mail surface.
include_router_with_consistency(
    admin_email_readiness.router,
    prefix="/admin/email",
    tags=["admin"],
    capability="auth.config_ui",
)
# Which directory group becomes which in-app group — and which one hands out
# admin — is authorization configuration, so it rides the auth-config capability
# and the super_admin tier rather than the /groups (per-user sharing) router.
include_router_with_consistency(
    admin_group_mappings.router,
    prefix="/admin/group-mappings",
    tags=["group-mappings"],
    capability="auth.config_ui",
)
# Periodic LDAP reconciliation/deprovisioning sweep settings (issue #484). Same
# capability + super_admin tier as group-mappings above: it reconciles group
# membership (privilege) as well as disabling absent accounts.
include_router_with_consistency(
    directory_sync_settings.router,
    prefix="/admin/directory-sync",
    tags=["directory-sync"],
    capability="auth.config_ui",
)
# Versioned legal documents + acknowledgments. Any authenticated user may read; the
# operator acknowledgment is super_admin-only, enforced per-route.
include_router_with_consistency(legal.router, prefix="/legal", tags=["legal"])
# Completion state for the guided first-run flow (HANDOFF #28) — not itself a
# config category, so no capability gate; super_admin only, enforced per-route.
include_router_with_consistency(
    first_run_wizard.router,
    prefix="/admin/first-run-wizard",
    tags=["first-run-wizard"],
)
# Issuing a credential that can create and disable accounts across the whole
# deployment is infrastructure configuration, not user management — same tier as the
# LDAP bind password. The SCIM surface those tokens authenticate lives at /scim/v2,
# outside this router, because RFC 7644 fixes its base path (see main.py).
include_router_with_consistency(
    admin_scim_tokens.router,
    prefix="/admin/scim-tokens",
    tags=["scim-tokens"],
    capability="auth.config_ui",
)
# Issue #1393: service accounts and their scoped tokens are integration credentials, the
# same tier and capability as SCIM tokens; super_admin is enforced per route.
include_router_with_consistency(
    admin_service_accounts.router,
    prefix="/admin/service-accounts",
    tags=["service-accounts"],
    capability="auth.config_ui",
)
include_router_with_consistency(system.router, prefix="/system", tags=["system"])
# Unauthenticated and capability-ungated on purpose: the release harness, upgrade
# smoke tests and load balancers all need the running build identity, and several
# of them have no credentials. See app/api/endpoints/system/version.py.
include_router_with_consistency(version.router, prefix="/version", tags=["version"])
include_router_with_consistency(
    media_collections.router, prefix="/collections", tags=["collections"]
)
include_router_with_consistency(groups.router, prefix="/groups", tags=["groups"])
include_router_with_consistency(user_files.router, prefix="/my-files", tags=["user-files"])
include_router_with_consistency(summarization.router, prefix="/files", tags=["summarization"])
include_router_with_consistency(summary_access.router, prefix="/files", tags=["summarization"])
include_router_with_consistency(prompts.router, prefix="/prompts", tags=["prompts"])
include_router_with_consistency(
    llm_settings.router,
    prefix="/llm-settings",
    tags=["llm-settings"],
    capability="llm.user_settings",
)
include_router_with_consistency(
    bedrock_settings.router,
    prefix="/llm-settings/bedrock",
    tags=["llm-settings"],
    capability="llm.user_settings",
)
include_router_with_consistency(llm_status.router, prefix="/llm", tags=["llm-status"])
include_router_with_consistency(
    asr_settings.router,
    prefix="/asr-settings",
    tags=["asr-settings"],
    capability="asr.user_providers",
)
# Pinning the local Whisper model rides its own capability: a deployment that turns off
# bring-your-own cloud ASR keys (asr.user_providers) still lets its operator pick the model
# (issue #1207). Same prefix as above; the paths are unchanged.
include_router_with_consistency(
    asr_local_model.router,
    prefix="/asr-settings",
    tags=["asr-settings"],
    capability="asr.model_selection",
)
include_router_with_consistency(
    asr_provider_policy.router,
    prefix="/admin/asr-providers",
    tags=["admin"],
    capability="asr.user_providers",
)
include_router_with_consistency(
    admin_audit_integrity.router,
    prefix="/admin/security/audit-integrity",
    tags=["admin"],
    capability="audit.logs",
)
include_router_with_consistency(
    admin_audit_content_access.router,
    prefix="/admin/audit/content-access",
    tags=["admin"],
    capability="audit.logs",
)
# Voiceprint and inferred-gender controls (issue #1280). The user surface reads the policy that
# applies to a file (allowed under a support grant, which diagnoses speaker screens) and refuses
# a grant on the routes that change or delete anything, per route. The instance layer is
# super_admin and, being under /admin, refuses a grant by prefix.
include_router_with_consistency(privacy.user_router, prefix="/privacy", tags=["privacy"])
# Exports and data subject requests (issues #1132, #796). The person's routes refuse a support
# grant (an export is data leaving the system); /admin refuses it by prefix; the organization
# administrator's half sits behind org.defaults like the rest of the privacy policy.
include_router_with_consistency(privacy_rights.user_router, prefix="/privacy", tags=["privacy"])
include_router_with_consistency(
    privacy_rights.admin_router, prefix="/admin/privacy", tags=["admin"]
)
include_router_with_consistency(
    privacy_rights.org_router,
    prefix="/org-admin/privacy",
    tags=["org-admin"],
    capability="org.defaults",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
include_router_with_consistency(
    privacy.admin_router, prefix="/admin/privacy-policy", tags=["admin"]
)
# Consent notices and records (issue #1132, lane L3): the notices in force for any user, the
# operator's own text for a notice for super_admin (under /admin, so a grant is refused by prefix).
include_router_with_consistency(privacy_consent.user_router, prefix="/privacy", tags=["privacy"])
include_router_with_consistency(
    privacy_consent.notices_admin_router, prefix="/admin/privacy-notices", tags=["admin"]
)
include_router_with_consistency(
    privacy_consent.admin_consent_router, prefix="/admin/privacy/consent", tags=["admin"]
)
# Who has consented, for an organization's own administrators: the same capability as the
# organization's privacy policy (``org.defaults``), no platform-admin bypass, refused under a grant.
include_router_with_consistency(
    privacy_consent.org_admin_consent_router,
    prefix="/org-admin/privacy/consent",
    tags=["org-admin"],
    capability="org.defaults",
    platform_admin_bypass=False,
    refuse_under_grant=True,
)
# Legal documents required before processing (super_admin). Enforcement is
# app.legal.processing_gate, at every entry point that starts processing.
include_router_with_consistency(
    legal_processing_gate.router, prefix="/admin/legal-processing-gate", tags=["admin"]
)
# Opt-in anonymous usage report (issue #1019, super_admin). Under /admin, so a support grant
# is refused by prefix.
include_router_with_consistency(admin_telemetry.router, prefix="/admin/telemetry", tags=["admin"])
# Per-role engine health and the tasks waiting on each role (admin status page).
include_router_with_consistency(
    admin_engine_roles.router, prefix="/admin/engine-roles", tags=["admin"]
)
include_router_with_consistency(
    local_models.router,
    prefix="/admin/local-models",
    tags=["admin"],
    capability="engine.settings",
)
include_router_with_consistency(
    local_model_precision.router,
    prefix="/admin/local-models",
    tags=["admin"],
    capability="engine.settings",
)
include_router_with_consistency(
    engine_settings.router,
    prefix="/admin/engine-settings",
    tags=["admin"],
    capability="engine.settings",
)
include_router_with_consistency(
    custom_vocabulary.router, prefix="/custom-vocabulary", tags=["custom-vocabulary"]
)
include_router_with_consistency(
    user_settings.router, prefix="/user-settings", tags=["user-settings"]
)
# The per-user pyannote.ai diarization key (issue #1204). Same gate as the per-user cloud
# ASR keys: pyannote.ai only runs beside a per-user cloud ASR provider.
include_router_with_consistency(
    diarization_settings.router,
    prefix="/user-settings",
    tags=["diarization-settings"],
    capability="asr.user_providers",
)
# Read-only view of how the caller's next file is processed (issue #1224); hidden with the
# rest of the transcription preferences.
include_router_with_consistency(
    pipeline_settings.router,
    prefix="/user-settings",
    tags=["pipeline-settings"],
    capability="transcription.prefs",
)
include_router_with_consistency(
    redaction_settings.user_router, prefix="/user-settings", tags=["redaction-settings"]
)
# RAG chat over the user's transcripts. Router-level capability gate: the whole
# surface 404s when a deployment disables chat (community default: enabled).
include_router_with_consistency(
    chat.router,
    prefix="/chat",
    tags=["chat"],
    capability="chat.rag",
    refuse_under_grant=True,
)
include_router_with_consistency(
    chat.user_router, prefix="/user-settings", tags=["chat-settings"], refuse_under_grant=True
)
include_router_with_consistency(chat.admin_router, prefix="/admin/chat-settings", tags=["admin"])
include_router_with_consistency(
    redaction_settings.admin_router, prefix="/admin/redaction-policy", tags=["admin"]
)
include_router_with_consistency(backup_settings.router, prefix="/admin/backup", tags=["admin"])
include_router_with_consistency(
    media_mirror_settings.router, prefix="/admin/backup/mirror", tags=["admin"]
)
include_router_with_consistency(topics.router, prefix="/files", tags=["topics"])
include_router_with_consistency(usage.router, prefix="/usage", tags=["usage"])
include_router_with_consistency(admin_llm_budget.router, prefix="/admin/llm-budget", tags=["admin"])
include_router_with_consistency(
    transcript_segments.router, prefix="/transcripts", tags=["transcript-segments"]
)
include_router_with_consistency(
    embedding_migration.router, prefix="/embeddings/migration", tags=["embedding-migration"]
)
# A platform-wide job over every file; superusers are its only callers, so the
# capability has no admin bypass or turning it off would change nothing.
include_router_with_consistency(
    speaker_attribute_migration.router,
    prefix="/speaker-attributes/migration",
    tags=["speaker-attribute-migration"],
    capability="speaker_attributes.migration",
    platform_admin_bypass=False,
)
# The voiceprint upgrade: the admin run page, every user's banner, and the
# review queue. A support grant never answers a review (an identity write on a person's behalf).
include_router_with_consistency(
    voiceprint_upgrade.admin_router, prefix="/admin/voiceprint-upgrade", tags=["admin"]
)
include_router_with_consistency(
    voiceprint_upgrade.router, prefix="/voiceprint-upgrade", tags=["voiceprint-upgrade"]
)
# Live transcription (v0.8.0, issue #69): session start and token minting. Audio never passes
# through the API; the browser talks to the engine. A support grant never starts a recording.
include_router_with_consistency(live.router, prefix="/live", tags=["live"])
include_router_with_consistency(
    speaker_reviews.router,
    prefix="/speaker-reviews",
    tags=["speaker-reviews"],
    refuse_under_grant=True,
)

# Include WebSocket router without prefix since it handles its own paths
api_router.include_router(websocket_endpoint.router, tags=["websockets"])
