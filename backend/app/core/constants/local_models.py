"""Coded defaults and limits of locally served models."""

# The engine's licence record directory (``<models>/engine/licences``), mounted read-write into the
# API container: the setup scripts append to it, the admin UI appends to it, the startup import
# reads it (services/local_models/licence_acceptance.py).
MODEL_LICENCES_DIR = "/model-licences"

# The engine's models root, mounted read-only into every service that embeds search text, at the
# path the engine itself uses (a --fresh stack's set directories are links into
# /models/engine-shared, mounted beside it). The search embedder's tokenizer.json is read from the
# engine's verified set here (services/embeddings/engine_tokenizer.py), never fetched.
ENGINE_MODELS_ROOT = "/models/engine"
