# The v0.7.0 oracle image plus pytest: the only package the Python-vs-Rust oracles' own tests need that
# the shipped backend image lacks. Built on demand by scripts/bench/run-in-v070.sh --pytest (never by CI).
ARG BASE=sha256:ae8846489a633439c578ff56af11e18554bad71977f2ad0d89ceef955904313d
FROM ${BASE}
RUN pip install --no-cache-dir --user pytest==9.1.1
