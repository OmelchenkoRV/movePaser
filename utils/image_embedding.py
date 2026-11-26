"""
Image embeddings for tier 2 photo matching (FR-7.8, NFR-12): DINOv2
ViT-S/14 through ONNX Runtime on CPU, one 384-dimension vector per photo,
unit length, so two photos compare by cosine similarity (FR-7.9). DINOv2
recognises the same room or frontage from another angle; CLIP matches by
meaning, so similar kitchens look alike to it.

Only the embedding child process (workers/embed_child.py) builds an
Embedder: ONNX Runtime and the model never load in the worker process,
which also runs the browser (FR-7.12). This module imports neither at the
top, so the worker may read its constants.

The model is the ONNX export of facebook/dinov2-small published as
onnx-community/dinov2-small, onnx/model.onnx at revision ef1fb100,
88.5 MB, which the Docker image downloads and checks by its SHA-256 at
build time (Dockerfile). Its output pooler_output is the class token
after the final layer norm. Each photo is prepared as DINOv2 was trained:
laid on white, resized so its shorter side is 256 pixels (bicubic),
cropped to the 224 x 224 centre, scaled to 0..1 and normalised with
ImageNet's mean and standard deviation.
"""
import io
import os
from typing import List, Optional, Sequence

MODEL = "dinov2_vits14"         # listing_image_embeddings.model
DIMENSIONS = 384
MODEL_PATH = os.getenv("EMBEDDING_MODEL", "/opt/models/dinov2-small/model.onnx")
THREADS = 3                     # NFR-12: a scrape can run beside it on the VPS's 6 vCPUs
RESIZE_SIDE = 256
INPUT_SIDE = 224
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
BATCH = 8                       # photos a run of the model takes


def model_available(path: Optional[str] = None) -> bool:
    """Whether the model file is in place, as in the worker's image."""
    return os.path.isfile(path or MODEL_PATH)


def prepare(data: bytes):
    """A photo's bytes as the model's input: float32, 3 x 224 x 224.
    Raises when the bytes are not an image."""
    import numpy as np
    from PIL import Image

    from utils.photo_fingerprint import on_white

    with Image.open(io.BytesIO(data)) as image:
        image.load()
        rgb = on_white(image)
    scale = RESIZE_SIDE / min(rgb.size)
    rgb = rgb.resize((max(INPUT_SIDE, round(rgb.width * scale)), max(INPUT_SIDE, round(rgb.height * scale))),
                     Image.BICUBIC)
    left, top = (rgb.width - INPUT_SIDE) // 2, (rgb.height - INPUT_SIDE) // 2
    rgb = rgb.crop((left, top, left + INPUT_SIDE, top + INPUT_SIDE))
    pixels = np.asarray(rgb, dtype=np.float32) / 255.0
    pixels = (pixels - np.array(MEAN, dtype=np.float32)) / np.array(STD, dtype=np.float32)
    return pixels.transpose(2, 0, 1)


class Embedder:
    """The model in an ONNX Runtime session, on THREADS CPU threads."""

    def __init__(self, path: Optional[str] = None, threads: int = THREADS):
        import onnxruntime as ort

        path = path or MODEL_PATH
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(path, sess_options=options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        outputs = [o.name for o in self.session.get_outputs()]
        self.output = "pooler_output" if "pooler_output" in outputs else outputs[0]
        self.threads = threads

    def embed(self, images: Sequence[bytes]) -> List[Optional[List[float]]]:
        """One unit-length vector per image, in order; None for bytes that
        are not an image."""
        import numpy as np

        prepared: List[Optional[object]] = []
        for data in images:
            try:
                prepared.append(prepare(data))
            except Exception:
                prepared.append(None)
        vectors: List[Optional[List[float]]] = [None] * len(images)
        ready = [i for i, p in enumerate(prepared) if p is not None]
        for start in range(0, len(ready), BATCH):
            batch = ready[start:start + BATCH]
            out = self.session.run([self.output], {self.input: np.stack([prepared[i] for i in batch])})[0]
            if out.ndim == 3:                       # last_hidden_state: the class token comes first
                out = out[:, 0, :]
            if out.shape[1] != DIMENSIONS:
                raise ValueError(f"The model gives {out.shape[1]} dimensions, not {DIMENSIONS}")
            out = out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)
            for i, vector in zip(batch, out):
                vectors[i] = [float(x) for x in vector]
        return vectors
