"""
Unit tests for the fingerprints the image task stores with each photo
(FR-7.1, FR-7.13). HTTP, MinIO and the database are replaced.
"""
from unittest.mock import MagicMock, patch

import pytest

from tests.fixtures.photos import jpeg, photo
from utils.photo_fingerprint import fingerprint

pytestmark = pytest.mark.unit


@pytest.fixture
def image_task(monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test")
    from workers import image_tasks
    return image_tasks


def _http(bodies):
    """An httpx.Client stand-in answering each GET with the next body."""
    client = MagicMock()
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=False)
    responses = []
    for body in bodies:
        response = MagicMock(content=body)
        response.raise_for_status = MagicMock()
        responses.append(response)
    client.get = MagicMock(side_effect=responses)
    return MagicMock(return_value=client)


def _run(image_task, bodies):
    saved = {}

    def save(listing_id, keys, rows, attempted=None):
        saved.update(listing_id=listing_id, keys=keys, rows=rows, attempted=attempted)

        async def done():
            return None
        return done()

    with patch.object(image_task.httpx, "Client", _http(bodies)), \
         patch.object(image_task, "get_minio_client", MagicMock()), \
         patch.object(image_task, "ensure_bucket_exists", MagicMock()), \
         patch.object(image_task, "_save_images", side_effect=save):
        result = image_task.download_property_images("100", [f"https://img/{i}.jpg" for i in range(len(bodies))])
    return result, saved


def test_each_stored_photo_gets_its_hash_and_white_share(image_task):
    bodies = [jpeg(photo(1)), jpeg(photo(2))]

    result, saved = _run(image_task, bodies)

    assert result["images_saved"] == 2 and result["images_hashed"] == 2
    assert saved["keys"] == ["properties/100/0.jpg", "properties/100/1.jpg"]
    expected = fingerprint(bodies[1])
    assert saved["rows"][1] == ("properties/100/1.jpg", expected.phash, expected.white_ratio)


def test_a_photo_that_cannot_be_read_is_still_stored(image_task, caplog):
    result, saved = _run(image_task, [b"not an image", jpeg(photo(2))])

    assert result["images_saved"] == 2 and result["images_hashed"] == 1
    assert [r[0] for r in saved["rows"]] == ["properties/100/1.jpg"]
    assert saved["attempted"] == 2
    assert any(r.getMessage().startswith("Could not fingerprint image") for r in caplog.records)
