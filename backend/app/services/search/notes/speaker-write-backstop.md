# Speaker-plane writes pass the privacy backstop (#1280)

**Every write to that speaker plane passes the privacy write backstop (#1280).** `speaker_write.add_speaker_embedding_v4` /
`bulk_add_speaker_embeddings_v4` / `add_speaker_embedding`, `profiles.store_profile_embedding_v4` / `store_profile_embedding` and
the cluster-centroid writes in `services/opensearch_service/clusters.py` call `services/privacy/policy.assert_voiceprint_write_allowed(user_id, organization_id)`; a speaker document passes its `media_file_id` too and the recording's per-file consent (#1356) is then re-read fresh on every write
first and return their existing "not written" value when it is False (the scope comes from the document's own owner and
organization, never request state; the cluster update reads it from the stored document and carries its `organization_id`
over, because the rewrite replaces the whole document and a document without the stamp reads as personal). The answer is cached 10 s per
process (`PRIVACY_WRITE_BACKSTOP_TTL_SECONDS`), a resolver or storage error denies and is not cached. A NEW function that writes a
speaker, profile or cluster embedding document must call it too; do not rely on the caller having checked, because the callers
are Celery tasks that may have been planned before a switch flipped. Deleting these documents is the purge
(`services/privacy/purge.py`, via `gdpr_voiceprint_erasure._erase_speaker_voiceprints`), never a side effect of switching a layer off.
The chunk plane in this package carries no voiceprint and is not gated.
