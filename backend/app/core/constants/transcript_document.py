"""Coded defaults and limits of Word and PDF transcript documents."""

# --- DOCX / PDF transcript export (issue #1278) ------------------------------------------
# Safety bounds, not tuning: a document export that exceeds one of them is refused, so none of
# them is an environment variable or a SystemSettings row.
#: Numbered lines on each PDF page. Fixed so a page:line pair is a stable citation: the page
#: size changes the line height, never the grid.
DOCUMENT_LINES_PER_PAGE = 25
#: Hard cap on laid-out lines (about 2,400 pages, eight times a measured four-hour recording).
DOCUMENT_EXPORT_MAX_LINES = 60_000
#: Celery soft time limit of one document render, in seconds. Never retried.
DOCUMENT_EXPORT_SOFT_TIME_LIMIT_S = 300
#: Where the images carry the pinned Noto fonts the PDF renderer embeds (see the ``fonts``
#: stage of ``Dockerfile.prod``/``Dockerfile.lite``).
DOCUMENT_FONT_DIR = "/usr/share/fonts/opentranscribe"
#: Expiry of the Redis guard that collapses a repeated identical export request onto one job.
DOCUMENT_EXPORT_GUARD_TTL_S = 300
