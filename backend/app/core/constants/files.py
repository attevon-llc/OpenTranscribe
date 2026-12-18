"""Coded defaults and limits of media files: upload, type filter, post-processing status, per-user hide."""

# File upload constants
UPLOAD_CHUNK_SIZE = 10 * 1024 * 1024  # 10MB chunks for file uploads
# How long a file's post-processing states stay readable after the last report (seconds).
POST_PROCESSING_STATUS_TTL_S = 2 * 24 * 3600

# Coarse buckets the SPA's `file_type` filter sends, mapped to the MIME family prefix that
# actually appears in the indexed/stored `content_type` field (`audio/mpeg`, `video/mp4`, ...).
# The single source of truth for both the search plane (services/search/filters.py's
# _file_type_filter_clause) and the gallery plane (files/filtering.py's
# apply_file_type_filter) — issue #871. They used to keep separate copies, and only the
# search plane's got the #463 fix that makes an unrecognized value narrow to nothing instead
# of being silently dropped.
FILE_TYPE_MIME_PREFIXES: dict[str, str] = {"audio": "audio/", "video": "video/"}

# --- Per-user hide of media files (issue #1102) -----------------------------------------
#: Most files one user may hide. Search excludes a user's hidden files with one OpenSearch
#: ``terms`` clause, and this cap keeps that clause far below ``index.max_terms_count``
#: (65,536). A constant, not a setting: raising it is a capacity decision about the index.
HIDDEN_MEDIA_PER_USER_CAP = 10_000
