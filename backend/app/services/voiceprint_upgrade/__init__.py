"""The v0.8.0 voiceprint upgrade: re-embed every speaker into the community-1 space.

``vocab`` holds the closed vocabularies, ``repository`` every SQL statement of the upgrade.
The phase logic, the engine call and the API live in sibling modules owned by later lanes
(the v0.8.0 speaker-embedding cutover design notes). Nothing here is a post-processing step:
the upgrade is an admin batch and never reports through ``services/post_processing_status``.
"""
