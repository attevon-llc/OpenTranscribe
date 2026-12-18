"""SX-1: a logistic-regression head that labels a speaker's sex from the 256-d voiceprint.

Vectors come only from the speaker bank's verified exports (``scripts/bench/speaker_bank``); nothing
here computes an embedding. The speed experiments design notes.
"""
