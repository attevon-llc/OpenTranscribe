"""Statements over ``tag`` that account erasure and account deletion share."""

from sqlalchemy.orm import Session

from app.models.tag import FileTag
from app.models.tag import Tag


def delete_personal_tags(db: Session, user_id: int) -> int:
    """Remove a user's tags from the database before their row goes; return how many were deleted.

    ``tag.user_id`` is a plain FK, so it must be cleared before the user row or the delete fails.

    * PERSONAL tags are the user's and are deleted. The ``file_tag`` pass is belt and braces:
      ``file_tag.tag_id`` is ON DELETE CASCADE, so the database would sweep those rows anyway,
      including the ones hanging off ANOTHER user's file, which is the case worth naming.
    * ORGANIZATION tags belong to the tenant (v420) and are on colleagues' files; they survive,
      de-attributed (``user_id`` becomes NULL, the organization is kept).

    System tags (no owner, no tenant) are shared vocabulary and never touched. The two callers
    (``accounts.user_deletion_service`` and ``privacy.gdpr_erasure_steps``) stay independent
    lists of what to delete; only this statement set is shared.
    """
    db.query(Tag).filter(Tag.user_id == user_id, Tag.organization_id.is_not(None)).update(
        {Tag.user_id: None}, synchronize_session=False
    )
    tag_ids = [t.id for t in db.query(Tag.id).filter(Tag.user_id == user_id).all()]
    if tag_ids:
        db.query(FileTag).filter(FileTag.tag_id.in_(tag_ids)).delete(synchronize_session=False)
        db.query(Tag).filter(Tag.user_id == user_id).delete(synchronize_session=False)
    return len(tag_ids)
