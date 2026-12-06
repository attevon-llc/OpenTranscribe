"""OpenSearch, search and RAG settings, with the validators that guard them.

See ``settings_proxy_auth`` for why these are mixins of ``Settings``.
"""

import os
from typing import ClassVar

from pydantic import Field
from pydantic import ValidationInfo
from pydantic import field_validator
from pydantic_settings import BaseSettings

from app.core.chat_defaults import DEFAULT_CHAT_RERANKER_TORCH_THREADS
from app.core.env import env_bool
from app.utils.cpu_budget import parse_thread_count_setting


class SearchSettings(BaseSettings):
    # OpenSearch settings
    OPENSEARCH_HOST: str = os.getenv("OPENSEARCH_HOST", "localhost")
    OPENSEARCH_PORT: str = os.getenv("OPENSEARCH_PORT", "9200")
    # No "admin" fallback (issue #858): the security plugin ships disabled, so an
    # empty credential is exactly as inert as "admin" today, and if the plugin is
    # ever enabled with nothing configured, an empty credential fails closed --
    # OpenSearch answers 401 -- instead of an unconfigured install silently
    # succeeding on the plugin's own well-known bootstrap superuser password.
    OPENSEARCH_USER: str = os.getenv("OPENSEARCH_USER", "")
    OPENSEARCH_PASSWORD: str = os.getenv("OPENSEARCH_PASSWORD", "")
    OPENSEARCH_USE_TLS: bool = env_bool("OPENSEARCH_USE_TLS", False)
    OPENSEARCH_VERIFY_CERTS: bool = env_bool("OPENSEARCH_VERIFY_CERTS", False)
    # How to authenticate to OpenSearch (issue #284 A1.13). "basic" (default) sends the
    # OPENSEARCH_USER/OPENSEARCH_PASSWORD pair the bundled container expects. "sigv4"
    # signs every request with AWS SigV4 from the IAM-role chain, which is the only
    # accepted auth on an Amazon OpenSearch Service domain locked to an IAM policy.
    OPENSEARCH_AUTH: str = os.getenv("OPENSEARCH_AUTH", "basic")  # basic | sigv4
    # Signing region and service for OPENSEARCH_AUTH=sigv4. "es" is a managed domain;
    # "aoss" is OpenSearch Serverless (a different signing service name).
    # Plain "" default; resolved to AWS_REGION in `validate_auth_settings` below when
    # empty — same self-referential-default bug as S3_REGION/BEDROCK_REGION.
    OPENSEARCH_AWS_REGION: str = os.getenv("OPENSEARCH_AWS_REGION", "")  # empty -> AWS_REGION
    OPENSEARCH_AWS_SERVICE: str = os.getenv("OPENSEARCH_AWS_SERVICE", "es")  # es | aoss
    OPENSEARCH_TRANSCRIPT_INDEX: str = "transcripts"
    OPENSEARCH_SPEAKER_INDEX: str = "speakers"
    OPENSEARCH_SUMMARY_INDEX: str = "transcript_summaries"

    # Search & RAG settings
    # The chunk plane's WRITE alias only, and not an operator setting (it is absent from
    # .env.example). Reads use the separate read alias ``index_schema.CHUNKS_ALIAS_NAME``
    # ("transcript_search") and rewrites use ``<this>_all``, so changing this value moves
    # writes and leaves reads where they were. Tests move all three together through
    # ``tests/fixtures/chunks_plane.point_chunks_plane``.
    OPENSEARCH_CHUNKS_INDEX: str = "transcript_chunks"
    # Index topology, applied ONLY at index CREATION (deployment-tier plan, AWS profile).
    # Defaults are the historical single-node values and MUST NOT change here — a changed
    # default silently reshards every fresh install, and shards cannot be changed on a live
    # index without a full reindex into a new one. Replicas > 0 need more than one data node
    # to mean anything; on a single-node box (laptop/home-server) they leave every replica
    # shard permanently UNASSIGNED and the index status yellow. See
    # docs-site/docs/operations/deployment-configuration.md's AWS profile section.
    OPENSEARCH_CHUNKS_INDEX_SHARDS: int = 1
    OPENSEARCH_CHUNKS_INDEX_REPLICAS: int = 0
    # Versioned chunk indices (#1232 Lane A): after a rebuild swaps, the previous index stays
    # reachable for rewrites and a rollback for this many hours, then it is deleted (owner D7).
    SEARCH_INDEX_ROLLBACK_RETENTION_HOURS: int = Field(default=168, ge=1)

    @field_validator("OPENSEARCH_CHUNKS_INDEX_SHARDS", "OPENSEARCH_CHUNKS_INDEX_REPLICAS")
    @classmethod
    def _clamp_chunks_index_topology(cls, v: int, info: ValidationInfo) -> int:
        """Floor each field again, AFTER pydantic-settings has resolved it.

        The ``max(_int_env(...), N)`` in the field default above only runs once, at class
        BODY execution time, to compute the field's *default* — but ``Settings`` is a
        ``BaseSettings`` subclass, so pydantic-settings separately re-reads the matching env
        var at every ``Settings()`` construction and casts it straight to ``int``, bypassing
        that default (and its clamp) entirely whenever the var is actually set. A negative
        ``OPENSEARCH_CHUNKS_INDEX_SHARDS`` env var reached ``settings.OPENSEARCH_CHUNKS_INDEX_
        SHARDS`` unclamped until this validator was added — caught by
        ``tests/unit/test_index_topology.py::test_negative_values_are_clamped_to_the_topology_floor``
        failing against the ``max()``-only version of this field.
        """
        floor = 1 if info.field_name == "OPENSEARCH_CHUNKS_INDEX_SHARDS" else 0
        return max(v, floor)

    # Torch intra-op threads for the chat reranker's scoring call (issue #1270): "auto" or a
    # positive integer. Deployment-scoped, not a SystemSettings row, because torch latches the
    # count per thread, so a live change would only apply after a restart. See
    # app/services/chat/reranker_threads.py.
    CHAT_RERANKER_TORCH_THREADS: str = DEFAULT_CHAT_RERANKER_TORCH_THREADS

    @field_validator("CHAT_RERANKER_TORCH_THREADS", mode="after")
    @classmethod
    def _validate_reranker_torch_threads(cls, v: str) -> str:
        """Refuse a value that is neither ``auto`` nor a positive integer."""
        try:
            parse_thread_count_setting(v)
        except ValueError as exc:
            raise ValueError(f"CHAT_RERANKER_TORCH_THREADS={exc}") from exc
        return v.strip().lower()

    OPENSEARCH_SEARCH_PIPELINE: str = "transcript-hybrid-search"

    # Indexing writes (bulk / index) are slower than queries under load; the client's 10 s
    # default timed out repeatedly and left files out of search (issue #1182). This applies to
    # indexing write calls only, never to search/query calls.
    OPENSEARCH_INDEX_TIMEOUT_S: float = 60.0
    # Extra in-call attempts after a read timeout. Safe because every indexing write uses an
    # explicit document _id, so a repeat overwrites rather than duplicates.
    OPENSEARCH_INDEX_TIMEOUT_RETRIES: int = 2
    # index_transcript_search_task keeps retrying for this long (exponential backoff with
    # jitter, per-attempt delay capped) before the row is marked failed; the periodic sweep
    # then re-dispatches it.
    SEARCH_INDEX_RETRY_HORIZON_S: int = 6 * 3600
    SEARCH_INDEX_RETRY_BASE_DELAY_S: int = 30
    SEARCH_INDEX_RETRY_MAX_DELAY_S: int = 600
    # Sweep that re-dispatches completed files whose search indexing failed or never ran.
    SEARCH_INDEX_SWEEP_BATCH_SIZE: int = 25
    SEARCH_INDEX_SWEEP_COOLDOWN_S: int = 1800
    SEARCH_INDEX_SWEEP_LOOKBACK_HOURS: int = 72
    SEARCH_CHUNK_TARGET_WORDS: int = 200
    SEARCH_CHUNK_OVERLAP_WORDS: int = 40
    SEARCH_RRF_RANK_CONSTANT: int = 30
    SEARCH_RRF_WINDOW_SIZE: int = 500
    # Hybrid fusion strategy (issue #363). "rrf" is the shipped default;
    # "normalization" selects OpenSearch's normalization-processor instead.
    # Env-only and deliberately NOT DB-backed, like SEARCH_RRF_RANK_CONSTANT above:
    # these are measurement knobs for the #363 A/B, not admin settings. A request
    # may override all four per call — see services/search/fusion.py.
    SEARCH_FUSION_STRATEGY: str = os.getenv("SEARCH_FUSION_STRATEGY", "rrf")
    SEARCH_NORMALIZATION_TECHNIQUE: str = os.getenv("SEARCH_NORMALIZATION_TECHNIQUE", "min_max")
    SEARCH_COMBINATION_TECHNIQUE: str = os.getenv("SEARCH_COMBINATION_TECHNIQUE", "arithmetic_mean")
    # Comma-separated per-leg weights, e.g. "0.7,0.3" (BM25, neural). Empty = equal.
    SEARCH_COMBINATION_WEIGHTS: str = os.getenv("SEARCH_COMBINATION_WEIGHTS", "")
    # Relevance arms (#1076 SQ-R, plan section 8.2). Env-only measurement knobs per #566, like
    # the fusion knobs above, and every one defaults to "off" or to the historical value, so
    # production ranking is unchanged until a measured winner flips a default. Read per request
    # by services/search/relevance_arms.py; the benchmark sets them with --surface search flags.
    # Boost on the ``title`` / ``speaker`` fields of the Search page's BM25 leg (historical 2 / 3).
    SEARCH_BOOST_TITLE: float = Field(default=2.0, gt=0)
    SEARCH_BOOST_SPEAKER: float = Field(default=3.0, gt=0)
    # Gaussian recency decay on ``upload_time``, BM25 leg only. Off unless the owner asks (Q11).
    SEARCH_RECENCY_ENABLED: bool = False
    SEARCH_RECENCY_SCALE_DAYS: int = Field(default=180, ge=1)
    SEARCH_RECENCY_DECAY: float = Field(default=0.5, gt=0, lt=1)
    # Weight of the summary plane's file rank as a third RRF list, fused at file level (0 = off).
    SEARCH_SUMMARY_RRF_WEIGHT: float = Field(default=0.0, ge=0)
    # File score = best chunk's fused score + beta * ln(1 + matching chunks) (0 = off). In RRF
    # units: a rank-1 hit on one leg scores 1 / (SEARCH_RRF_RANK_CONSTANT + 1).
    SEARCH_FILE_SCORE_BETA: float = Field(default=0.0, ge=0)
    SEARCH_BULK_BATCH_SIZE: int = 100
    SEARCH_NEURAL_BATCH_SIZE: int = 5
    REINDEX_PARALLEL_WORKERS: int = 4
    SEARCH_HYBRID_MIN_SCORE: float = 0.005
    SEARCH_SEMANTIC_HIGH_CONFIDENCE: float = 0.010
    # Intra-semantic suppression: filter semantic-only results whose score falls
    # below this fraction of the semantic score range. 0.5 = keep top half.
    SEARCH_SEMANTIC_SUPPRESS_RATIO: float = 0.20

    # Max concurrent group searches for collapse inner_hits (OpenSearch default: 0 = sequential)
    SEARCH_COLLAPSE_MAX_CONCURRENT: int = 20
    # Maximum number of collapsed file groups to over-fetch for client-side sorting: the most
    # files a result list can page through (#1076 SQ-P measures p95 at 1,000 / 2,000 / 5,000 and
    # sets it). Above it the page states the cap. Bounded by OpenSearch's index.max_result_window.
    SEARCH_MAX_OVERFETCH: int = Field(default=1000, ge=100, le=10000)
    # Speed and limit arms (#1076 SQ-P, plan section 9). Env-only measurement knobs (#566), each
    # defaulting to the behaviour before it existed: services/search/notes/speed-and-limits.md.
    # The fused hybrid window's per-subquery depth (the hybrid query's `pagination_depth`).
    # 0 = the page-1 over-fetch it has always been (10 x page size, capped as above).
    SEARCH_HYBRID_PAGINATION_DEPTH: int = Field(default=0, ge=0, le=10000)
    # `request_cache` sent with the size-0 facet and match-count requests (false bypasses it).
    SEARCH_REQUEST_CACHE: bool = True
    # The hybrid BM25 leg queries `content.exact` only, as the keyword body does.
    SEARCH_HYBRID_BM25_EXACT_ONLY: bool = False
    # Log OpenSearch's `profile` of the collapsed search beside the request's own wall time.
    SEARCH_PROFILE: bool = False
    # Index-level arms, applied to every live chunk index at bootstrap. Unset leaves the index
    # as it is; true/false makes it match. Eager global ordinals on `language`/`content_type`,
    # and OpenSearch 3.10's distinct groups for collapsed hybrid queries.
    SEARCH_EAGER_GLOBAL_ORDINALS: bool | None = None
    SEARCH_HYBRID_DISTINCT_GROUPS: bool | None = None
    # Chunk threshold above which bulk indexing temporarily disables OpenSearch
    # refresh (sets refresh_interval=-1) for the target index to avoid one
    # segment-refresh per bulk batch. The interval is restored afterwards so
    # normal search latency is unaffected. Tuned for 6+ hour transcripts.
    SEARCH_LARGE_TRANSCRIPT_CHUNKS: int = 500

    # OpenSearch Neural Search settings (ML Commons-based)
    # When enabled, embeddings are generated server-side by OpenSearch instead of Python
    OPENSEARCH_NEURAL_SEARCH_ENABLED: bool = env_bool("OPENSEARCH_NEURAL_SEARCH_ENABLED", True)
    # Default model to register/deploy (from OPENSEARCH_EMBEDDING_MODELS in constants.py)
    OPENSEARCH_NEURAL_MODEL: str = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
    # Neural ingest pipeline name
    OPENSEARCH_NEURAL_PIPELINE: str = os.getenv(
        "OPENSEARCH_NEURAL_PIPELINE", "transcript-neural-ingest"
    )
    # Where the embedding model comes from (issue #284 A1.13).
    #   "local"   (default) — today's behaviour: we mutate ML Commons cluster settings,
    #             download OPENSEARCH_NEURAL_MODEL, and register/deploy it in the cluster.
    #   "managed" — the domain already hosts the model (a remote-model connector, or one
    #             an operator registered by hand). We touch no cluster settings and
    #             download nothing; OPENSEARCH_NEURAL_MODEL_ID names the model to use.
    # A managed OpenSearch domain rejects the "local" path outright: registering a model
    # from a file:// or arbitrary https:// URL needs cluster settings AWS does not expose.
    OPENSEARCH_EMBEDDING_MODE: str = os.getenv("OPENSEARCH_EMBEDDING_MODE", "local")
    # Pre-registered ML Commons model id, used when OPENSEARCH_EMBEDDING_MODE=managed.
    OPENSEARCH_NEURAL_MODEL_ID: str = os.getenv("OPENSEARCH_NEURAL_MODEL_ID", "")

    #: The only values OPENSEARCH_EMBEDDING_MODE may take. Derived from the single
    #: comparison site (services/search/neural_bootstrap.py::_managed_embedding_mode) —
    #: keep them together, or a new mode gets accepted here and ignored there.
    _OPENSEARCH_EMBEDDING_MODES: ClassVar[frozenset[str]] = frozenset({"local", "managed"})

    @field_validator("OPENSEARCH_EMBEDDING_MODE", mode="after")
    @classmethod
    def _validate_embedding_mode(cls, v: str) -> str:
        """Reject an unrecognized mode instead of silently falling through to "local".

        ``_managed_embedding_mode()`` compares this value with a single ``== "managed"``,
        so ANY other string — including a plausible typo like "app" — resolves to the
        "local" branch with no error. On a self-hosted cluster that still works (the local
        bootstrap registers/deploys the model itself); on a MANAGED domain the local path's
        cluster-settings mutation is rejected, and semantic search silently returns nothing
        while keyword search keeps working (issue #893).

        Normalizes the same way the comparison site does (strip + lower) so a
        trailing-space or differently-cased value is accepted rather than rejected on a
        technicality.
        """
        normalized = v.strip().lower()
        if normalized not in cls._OPENSEARCH_EMBEDDING_MODES:
            raise ValueError(
                f"OPENSEARCH_EMBEDDING_MODE={v!r} is not a valid mode. "
                f"Accepted values: {', '.join(sorted(cls._OPENSEARCH_EMBEDDING_MODES))}."
            )
        return normalized

    # Where search embeddings are computed (issue #1232). Deployment topology, so env-only.
    # Orthogonal to OPENSEARCH_EMBEDDING_MODE, which only says who registers the ML Commons
    # model. "remote" (default since v0.8.0, FD-7) calls an OpenAI-compatible /v1/embeddings
    # server: the engine's own unless SEARCH_EMBEDDING_REMOTE_URLS names another (HF
    # text-embeddings-inference is the operator's alternative), on this host or compose network
    # or, with the egress flag, elsewhere. An existing install that still holds an ML Commons
    # model stays on "opensearch" until the startup parity check accepts the remote provider.
    # There is no in-process provider: PyTorch is not in the images (owner ruling D21).
    # The model CHOICE stays DB-backed (`search.embedding_model`). See
    # app/services/embeddings/CLAUDE.md.
    SEARCH_EMBEDDING_PROVIDER: str = "remote"
    # Comma-separated base URLs of the remote embedding servers. More than one only during a
    # model switch: each URL's GET /info names the model it serves. Blank = the engine's own
    # /v1/embeddings (DIAR_NATIVE_URL), the default embedder.
    SEARCH_EMBEDDING_REMOTE_URLS: str = ""
    # Optional bearer token of an operator's own server (TEI --api-key). Blank with the engine
    # as the endpoint = the engine's internal secret, read from its file.
    SEARCH_EMBEDDING_REMOTE_API_KEY: str = ""
    # Embedding runs on UNREDACTED transcript text, so a remote URL outside loopback /
    # RFC1918 / link-local / a compose service name is refused unless this is true.
    SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS: bool = False
    # In-flight embedding calls per process (back-pressure on the embedding server).
    SEARCH_EMBEDDING_INFLIGHT: int = 2
    # Most live vector spaces (one per served model fingerprint) at once. Tenants share a space;
    # each extra one is an index family and a served model. Needs SEARCH_EMBEDDING_PROVIDER=remote.
    SEARCH_EMBEDDING_MAX_SPACES: int = 3

    #: The only values SEARCH_EMBEDDING_PROVIDER may take; the factory dispatches on them.
    _SEARCH_EMBEDDING_PROVIDERS: ClassVar[frozenset[str]] = frozenset({"opensearch", "remote"})

    @field_validator("SEARCH_EMBEDDING_PROVIDER", mode="after")
    @classmethod
    def _validate_embedding_provider(cls, v: str) -> str:
        """Refuse an unknown provider instead of silently running the default one."""
        normalized = v.strip().lower()
        if normalized not in cls._SEARCH_EMBEDDING_PROVIDERS:
            raise ValueError(
                f"SEARCH_EMBEDDING_PROVIDER={v!r} is not a valid provider. "
                f"Accepted values: {', '.join(sorted(cls._SEARCH_EMBEDDING_PROVIDERS))}."
            )
        return normalized

    @field_validator("SEARCH_EMBEDDING_INFLIGHT")
    @classmethod
    def _floor_embedding_inflight(cls, v: int) -> int:
        """At least one call must be allowed, or indexing would block forever."""
        return max(v, 1)

    @field_validator("SEARCH_EMBEDDING_MAX_SPACES")
    @classmethod
    def _floor_embedding_max_spaces(cls, v: int) -> int:
        """There is always at least the personal tenant's space."""
        return max(v, 1)
