"""Which note template a summary was made with.

A summary records the template that produced it (:func:`template_stamp`, written into
``summary_data.metadata.template`` by ``tasks/summarization._persist_summary``): the template's
uuid and name, and the digest of the text that was run, so a later edit of the template is
detectable (``docs/design/v0100_plan.md`` section 10.3).
"""

from __future__ import annotations

from app.models.prompt import SummaryPrompt
from app.models.prompt import prompt_text_sha256


def template_stamp(prompt: SummaryPrompt) -> dict[str, str | None]:
    """The facts a summary keeps about its template: who it was and what its text hashed to.

    The digest is the stored one (the ORM restamps it on every write of the text) and is
    computed from the text only for a row that predates the column.
    """
    digest = prompt.prompt_text_sha256 or prompt_text_sha256(str(prompt.prompt_text))
    return {
        "uuid": str(prompt.uuid),
        "name": str(prompt.name),
        "content_type": prompt.content_type,
        "prompt_text_sha256": digest,
    }
