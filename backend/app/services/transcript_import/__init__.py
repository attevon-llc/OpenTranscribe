"""Transcripts that did not come from our ASR: the shared model, row writers and parsers.

Two callers write through this package: the transcript importer (#797) and the RAG-eval
corpus injector (``app.scripts.corpus_injection``, #403). See ``CLAUDE.md`` here.
"""
