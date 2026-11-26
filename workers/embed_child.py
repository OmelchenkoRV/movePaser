"""
The embedding child process (FR-7.12, NFR-12): the only process that
loads ONNX Runtime and the model. workers/embedding_tasks.py starts one
for each batch of photos and it exits when they are done, so the model's
memory is freed and it is never in the worker process, which also runs
the browser.

Reads one JSON object from stdin:
    {"images": [base64 of each image's bytes, ...], "model_path": ..., "threads": ...}
(model_path and threads may be left out) and writes one to stdout:
    {"model": "dinov2_vits14", "vectors": [[384 floats] or null, ...]}
in the order of the images, null for bytes that are not an image. Exits
with 1, and the reason on stderr, when the model cannot be loaded.

    python -m workers.embed_child < request.json
"""
import base64
import json
import sys


def main() -> int:
    request = json.load(sys.stdin)
    from utils.image_embedding import MODEL, THREADS, Embedder
    try:
        embedder = Embedder(request.get("model_path"), int(request.get("threads") or THREADS))
    except Exception as e:
        sys.stderr.write(f"Could not load the embedding model: {type(e).__name__}: {e}\n")
        return 1
    images = [base64.b64decode(data) for data in request["images"]]
    json.dump({"model": MODEL, "vectors": embedder.embed(images)}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
