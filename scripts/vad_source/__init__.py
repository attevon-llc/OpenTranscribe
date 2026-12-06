"""SX-2: speech regions from the diarization's segmentation activity, instead of a Silero pass.

Plan: ``docs/design/v080_speed_experiments_plan.md`` section 3. Nothing here decodes audio or
computes an embedding: the activity comes from the speaker bank's stored ``segmentation_u8``.
"""
