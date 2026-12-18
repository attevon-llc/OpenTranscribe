"""Thin client side of the ot-engine contract (``engine/proto/ot_engine/v1/engine.proto``).

``_gen`` holds the stubs ``scripts/build/gen-engine-proto.sh`` generates (committed, drift-checked by
the ``engine-proto-drift`` hook); ``contract`` checks the engine's contract version and the
features a request needs; ``mapping`` turns engine results into the backend's own types;
``client`` makes the bounded gRPC calls, ``errors`` types their failures, ``request_builder``
builds a job's request and ``progress`` turns engine progress into rate-limited frames.
"""
