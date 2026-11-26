"""
Embedding photos for tier 2 (FR-7.8, FR-7.12, NFR-12), on the worker's
side. The model runs in a child process (workers/embed_child.py) that
this module starts for each batch and that exits when the batch is done:
the worker process, which also runs the browser, never imports ONNX
Runtime or holds the model. Starting the child and loading the model
takes about a second; a photo takes a fraction of one on 3 threads.
"""
import asyncio
import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from utils.image_embedding import THREADS

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
CHILD_SECONDS = 600             # a batch the child has not finished by then is stopped
CHILD_BATCH = 64                # photos one child embeds, at most


async def embed_images(images: Sequence[bytes], model_path: Optional[str] = None,
                       threads: int = THREADS) -> List[Optional[List[float]]]:
    """One unit-length vector per image, in order, None for bytes that are
    not an image, from a child process per CHILD_BATCH images. Raises when
    a child cannot load the model, fails, or runs past CHILD_SECONDS."""
    vectors: List[Optional[List[float]]] = []
    for start in range(0, len(images), CHILD_BATCH):
        batch = images[start:start + CHILD_BATCH]
        request = json.dumps({"images": [base64.b64encode(data).decode("ascii") for data in batch],
                              "model_path": model_path, "threads": threads}).encode()
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "workers.embed_child",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(REPO_ROOT), env={**os.environ, "OMP_NUM_THREADS": str(threads)},
        )
        try:
            out, err = await asyncio.wait_for(child.communicate(request), CHILD_SECONDS)
        except asyncio.TimeoutError:
            child.kill()
            await child.wait()
            raise RuntimeError(f"The embedding process ran past {CHILD_SECONDS} s on {len(batch)} photos")
        if child.returncode != 0:
            raise RuntimeError(f"The embedding process failed ({child.returncode}): "
                               f"{err.decode('utf-8', 'replace').strip()[-500:]}")
        reply = json.loads(out)
        if len(reply["vectors"]) != len(batch):
            raise RuntimeError(f"The embedding process gave {len(reply['vectors'])} vectors for {len(batch)} photos")
        vectors.extend(reply["vectors"])
    return vectors


def read_photos(keys: Sequence[str]) -> Tuple[Dict[str, bytes], List[str]]:
    """({key: bytes}, keys that could not be read) from MinIO."""
    from workers.minio_config import MINIO_BUCKET, get_minio_client
    client = get_minio_client()
    found, missing = {}, []
    for key in keys:
        try:
            response = client.get_object(MINIO_BUCKET, key)
            try:
                found[key] = response.read()
            finally:
                response.close()
                response.release_conn()
        except Exception:
            logger.warning("Could not read the photo to embed", extra={"object_key": key}, exc_info=True)
            missing.append(key)
    return found, missing
