"""A recording's location (container GPS) is personal data: a viewer a file is shared with never gets it.

The probe stores ``GPSLatitude`` / ``GPSLongitude`` in ``MediaFile.metadata_important``. No response
schema carries that column today, and this suite keeps it so: the shared viewer's reads of the file
must not contain the coordinates, and no response model may grow a field for them without the
viewer redaction (``app/services/privacy/redact_view.py``) that the owner-only rule needs.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg

from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.sharing import CollectionShare

LAT, LON = 48.858844, 2.294351
LOCATION_KEYS = {"metadata_important", "metadata_raw", "GPSLatitude", "GPSLongitude"}


def _shared_file_with_location(db, owner, viewer) -> MediaFile:
    fuuid = uuid_pkg.uuid4()
    media = MediaFile(
        uuid=fuuid,
        filename=f"loc_{str(fuuid)[:8]}.mp4",
        storage_path=f"media/test/{fuuid}.mp4",
        content_type="video/mp4",
        file_size=1024,
        user_id=owner.id,
        status="completed",
        metadata_important={"GPSLatitude": LAT, "GPSLongitude": LON, "format": "mov"},
    )
    db.add(media)
    db.commit()
    coll = Collection(name=f"loc coll {uuid_pkg.uuid4().hex[:6]}", user_id=owner.id)
    db.add(coll)
    db.commit()
    db.add(CollectionMember(collection_id=coll.id, media_file_id=media.id))
    db.add(
        CollectionShare(
            collection_id=coll.id,
            shared_by_id=owner.id,
            target_type="user",
            target_user_id=viewer.id,
            permission="viewer",
        )
    )
    db.commit()
    db.refresh(media)
    return media


def _mentions_location(text: str) -> bool:
    return any(token in text for token in (str(LAT), str(LON), "GPSLatitude", "GPSLongitude"))


def test_a_shared_viewer_never_sees_the_recordings_location(
    client, db_session, normal_user, other_user, other_user_auth_headers
):
    media = _shared_file_with_location(db_session, normal_user, other_user)
    assert (media.metadata_important or {}).get("GPSLatitude") == LAT  # stored: the control

    detail = client.get(f"/api/files/{media.uuid}", headers=other_user_auth_headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["filename"] == media.filename  # the viewer does reach the file
    assert not _mentions_location(detail.text)

    listing = client.get("/api/files", headers=other_user_auth_headers)
    assert listing.status_code == 200, listing.text
    assert not _mentions_location(listing.text)


def test_no_response_model_carries_the_location_columns():
    from app.main import app

    names: set[str] = set()

    def collect(node: object) -> None:
        if isinstance(node, dict):
            names.update(node.get("properties", {}))
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(json.loads(json.dumps(app.openapi())))
    assert names.isdisjoint(LOCATION_KEYS), names & LOCATION_KEYS
