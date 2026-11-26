"""
A tiny ONNX model in the shape of DINOv2 ViT-S/14's export, for the
embedding tests (utils/image_embedding.py): input pixel_values, N x 3 x
224 x 224; output pooler_output, N x 384. It averages each colour channel
over three bands of the image (top, middle, bottom) and projects those 9
numbers to 384 with fixed weights, so one photo and a copy of it at
another size or quality give nearly the same vector, and photos of other
colours do not. With last_hidden_state=True it gives N x 2 x 384 under
that name instead, the class token first, as the model's other output.
"""
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

DIMENSIONS = 384


def build(path: Path, dimensions: int = DIMENSIONS, last_hidden_state: bool = False) -> Path:
    weights = np.random.default_rng(7).standard_normal((9, dimensions)).astype(np.float32)
    nodes = [
        helper.make_node("AveragePool", ["pixel_values"], ["bands"], kernel_shape=[74, 224], strides=[75, 224]),
        helper.make_node("Flatten", ["bands"], ["features"], axis=1),      # N x 9 (3 channels x 3 bands)
        helper.make_node("MatMul", ["features", "weights"], ["projected"]),
    ]
    if last_hidden_state:
        nodes += [
            helper.make_node("Unsqueeze", ["projected", "axis1"], ["token"]),
            helper.make_node("Concat", ["token", "token"], ["last_hidden_state"], axis=1),
        ]
        output = helper.make_tensor_value_info("last_hidden_state", TensorProto.FLOAT, ["N", 2, dimensions])
        initializers = [numpy_helper.from_array(weights, "weights"),
                        numpy_helper.from_array(np.array([1], dtype=np.int64), "axis1")]
    else:
        nodes.append(helper.make_node("Identity", ["projected"], ["pooler_output"]))
        output = helper.make_tensor_value_info("pooler_output", TensorProto.FLOAT, ["N", dimensions])
        initializers = [numpy_helper.from_array(weights, "weights")]
    graph = helper.make_graph(
        nodes, "tiny_dinov2",
        [helper.make_tensor_value_info("pixel_values", TensorProto.FLOAT, ["N", 3, 224, 224])],
        [output], initializer=initializers,
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(path))
    return path
