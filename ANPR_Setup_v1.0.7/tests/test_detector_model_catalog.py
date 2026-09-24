from __future__ import annotations

import numpy as np
from anpr.detector.fast_alpr import _non_max_suppression, _prediction_rows
from anpr.detector_catalog import DETECTOR_MODELS


def test_catalog_preserves_two_models_and_adds_three_models() -> None:
    assert [model.model_id for model in DETECTOR_MODELS] == [
        "original-384",
        "trained-960",
        "v1-best-960",
        "v2-best-960",
        "v2-loss-best-960",
    ]


def test_raw_yolo_output_is_transposed_to_prediction_rows() -> None:
    output = np.zeros((1, 5, 18_900), dtype=np.float32)
    assert _prediction_rows(output).shape == (18_900, 5)


def test_raw_yolo_nms_removes_lower_confidence_overlap() -> None:
    boxes = np.asarray(
        [[10, 10, 100, 50], [12, 11, 98, 49], [200, 50, 260, 90]],
        dtype=np.float32,
    )
    scores = np.asarray([0.95, 0.80, 0.70], dtype=np.float32)
    assert _non_max_suppression(
        boxes,
        scores,
        iou_threshold=0.45,
    ) == [0, 2]
