"""Tests for MediaStatus."""

from pychromecast.controllers.media import MediaStatus


def _update(content_id: str, metadata: dict | None = None) -> dict:
    media: dict = {"contentId": content_id, "contentType": "x-youtube/video"}
    if metadata is not None:
        media["metadata"] = metadata
    return {"status": [{"playerState": "PLAYING", "media": media}]}


def test_metadata_cleared_when_content_changes() -> None:
    """Metadata from the previous item is not carried over to new content."""
    status = MediaStatus()
    status.update(
        _update("QAvV1iKljmI", {"title": "Tuoppein'nostelulaulu", "artist": "Artist"})
    )
    assert status.title == "Tuoppein'nostelulaulu"

    # The next item is a plain YouTube video whose status has no metadata.
    status.update(_update("IrSRcotvzhk"))
    assert status.content_id == "IrSRcotvzhk"
    assert status.title is None
    assert status.artist is None


def test_metadata_kept_for_partial_update_of_same_content() -> None:
    """Updates about the same item without metadata keep the known metadata."""
    status = MediaStatus()
    status.update(_update("QAvV1iKljmI", {"title": "Tuoppein'nostelulaulu"}))

    status.update(_update("QAvV1iKljmI"))
    assert status.title == "Tuoppein'nostelulaulu"

    # A status update without any media data at all also keeps it.
    status.update({"status": [{"playerState": "PAUSED"}]})
    assert status.title == "Tuoppein'nostelulaulu"


def test_metadata_replaced_when_content_changes_with_metadata() -> None:
    """New content that has metadata reports its own metadata."""
    status = MediaStatus()
    status.update(_update("a", {"title": "First"}))
    status.update(_update("b", {"title": "Second"}))
    assert status.title == "Second"
