"""
Unit tests for workers/embedding_tasks.py and workers/embed_child.py
(FR-7.12, NFR-12): the model runs in child processes, never in the
worker's own, on the tiny model (tests/fixtures/embedding_model.py).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import workers.embedding_tasks as embedding_tasks
from tests.fixtures.embedding_model import build
from tests.fixtures.photos import jpeg, photo
from workers.embedding_tasks import embed_images

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    return str(build(tmp_path_factory.mktemp("model") / "tiny.onnx"))


async def test_the_child_embeds_the_photos_in_order(model):
    vectors = await embed_images([jpeg(photo(1)), b"not a picture", jpeg(photo(2))], model_path=model)
    assert [v is None for v in vectors] == [False, True, False]
    assert len(vectors[0]) == 384


async def test_several_children_for_many_photos_keep_the_order(model, monkeypatch):
    images = [jpeg(photo(seed)) for seed in range(1, 6)]
    expected = await embed_images(images, model_path=model)
    monkeypatch.setattr(embedding_tasks, "CHILD_BATCH", 2)          # three children
    assert await embed_images(images, model_path=model) == expected


async def test_a_child_that_cannot_load_the_model_raises(tmp_path):
    with pytest.raises(RuntimeError, match="Could not load the embedding model"):
        await embed_images([jpeg(photo(1))], model_path=str(tmp_path / "missing.onnx"))


async def test_a_child_past_its_time_is_stopped(model, monkeypatch):
    monkeypatch.setattr(embedding_tasks, "CHILD_SECONDS", 0.001)
    with pytest.raises(RuntimeError, match="ran past"):
        await embed_images([jpeg(photo(1))], model_path=model)


def test_fr712_the_worker_process_never_imports_onnx_runtime(model, tmp_path):
    # In a fresh interpreter, as the worker: embed through a child, then
    # look at what this process has imported.
    image = tmp_path / "photo.jpg"
    image.write_bytes(jpeg(photo(1)))
    script = f"""
import asyncio, sys
from workers.embedding_tasks import embed_images
vectors = asyncio.run(embed_images([open({str(image)!r}, "rb").read()], model_path={model!r}))
print(len(vectors[0]), "onnxruntime" in sys.modules, "numpy" in sys.modules)
"""
    out = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["384", "False", "False"]


def test_the_child_reads_and_writes_one_json_object(model):
    request = {"images": [__import__("base64").b64encode(jpeg(photo(1))).decode()], "model_path": model}
    out = subprocess.run([sys.executable, "-m", "workers.embed_child"], cwd=REPO, input=json.dumps(request),
                         capture_output=True, text=True, check=True)
    reply = json.loads(out.stdout)
    assert reply["model"] == "dinov2_vits14" and len(reply["vectors"][0]) == 384
