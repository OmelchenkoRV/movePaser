"""
Unit tests for utils/image_embedding.py (FR-7.8, NFR-12): how a photo is
prepared for DINOv2, and the ONNX Runtime session, run on a tiny model of
the same shape (tests/fixtures/embedding_model.py).
"""
import io
import math

import numpy as np
import pytest
from PIL import Image

from tests.fixtures.embedding_model import build
from tests.fixtures.photos import jpeg, photo
from utils.image_embedding import DIMENSIONS, INPUT_SIDE, MEAN, STD, THREADS, Embedder, model_available, prepare

pytestmark = pytest.mark.unit


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    return str(build(tmp_path_factory.mktemp("model") / "tiny.onnx"))


def test_a_photo_is_resized_cropped_and_normalised_as_dinov2_was_trained():
    pixels = prepare(_png(Image.new("RGB", (640, 480), "white")))
    assert pixels.shape == (3, INPUT_SIDE, INPUT_SIDE) and pixels.dtype == np.float32
    for channel in range(3):
        assert pixels[channel].mean() == pytest.approx((1 - MEAN[channel]) / STD[channel], abs=1e-5)


def test_the_centre_is_kept():
    # Red, green and blue thirds side by side: the 224 x 224 centre of the
    # 512 x 256 resize is green only.
    image = Image.new("RGB", (600, 300))
    for i, colour in enumerate(["red", "green", "blue"]):
        image.paste(Image.new("RGB", (200, 300), colour), (200 * i, 0))
    pixels = prepare(_png(image))
    assert pixels[1].mean() > pixels[0].mean() and pixels[1].mean() > pixels[2].mean()


def test_a_transparent_image_is_laid_on_white():
    pixels = prepare(_png(Image.new("RGBA", (300, 300), (0, 0, 0, 0))))
    assert pixels[0].mean() == pytest.approx((1 - MEAN[0]) / STD[0], abs=1e-5)


def test_bytes_that_are_no_image_raise():
    with pytest.raises(Exception):
        prepare(b"not a picture")


def test_embeds_each_photo_as_a_unit_vector_in_order(model):
    vectors = Embedder(model).embed([jpeg(photo(1)), b"not a picture", jpeg(photo(1, (480, 360))), jpeg(photo(2))])
    assert vectors[1] is None
    assert [len(v) for v in (vectors[0], vectors[2], vectors[3])] == [DIMENSIONS] * 3
    assert math.sqrt(_cosine(vectors[0], vectors[0])) == pytest.approx(1.0, abs=1e-5)
    assert _cosine(vectors[0], vectors[2]) > 0.99          # one photo at another size
    assert _cosine(vectors[0], vectors[3]) < 0.9


def test_more_photos_than_a_batch_keep_their_order(model):
    images = [jpeg(photo(seed)) for seed in range(1, 12)]
    together = Embedder(model).embed(images)
    one_by_one = [Embedder(model).embed([image])[0] for image in images]
    assert all(_cosine(a, b) == pytest.approx(1.0, abs=1e-5) for a, b in zip(together, one_by_one))


def test_takes_the_class_token_when_the_model_gives_every_token(tmp_path):
    embedder = Embedder(str(build(tmp_path / "tokens.onnx", last_hidden_state=True)))
    assert embedder.output == "last_hidden_state"
    assert len(embedder.embed([jpeg(photo(1))])[0]) == DIMENSIONS


def test_a_model_of_other_dimensions_is_refused(tmp_path):
    with pytest.raises(ValueError, match="gives 768 dimensions"):
        Embedder(str(build(tmp_path / "wide.onnx", dimensions=768))).embed([jpeg(photo(1))])


def test_nfr12_runs_on_three_threads(model):
    options = Embedder(model).session.get_session_options()
    assert THREADS == 3 and options.intra_op_num_threads == 3 and options.inter_op_num_threads == 1


def test_model_available_reads_the_path_when_called(tmp_path, monkeypatch, model):
    import utils.image_embedding as image_embedding
    monkeypatch.setattr(image_embedding, "MODEL_PATH", str(tmp_path / "missing.onnx"))
    assert not model_available()
    monkeypatch.setattr(image_embedding, "MODEL_PATH", model)
    assert model_available()
