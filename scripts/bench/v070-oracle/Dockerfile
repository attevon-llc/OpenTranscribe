# The v0.7.0 oracle image plus pytest: the only package the Python-vs-Rust oracles' own tests need that
# the shipped backend image lacks. Built on demand by scripts/bench/run-in-v070.sh --prepare (never by CI).
# BASE is the local tag --prepare gives the pinned image (a bare image id is not a valid FROM reference).
ARG BASE=opentranscribe-v070-ml:ae8846489a63
FROM ${BASE}
RUN python -m ensurepip --user && python -m pip install --no-cache-dir --user pytest==9.1.1
