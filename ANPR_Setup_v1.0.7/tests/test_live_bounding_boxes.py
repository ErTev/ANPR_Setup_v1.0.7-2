from __future__ import annotations

import numpy as np
from anpr.detector.base import BBox, Detection
from anpr.pipeline import infer_image


class OneBoxDetector:
    model_name = "one-box"

    def detect(self, _image: np.ndarray) -> list[Detection]:
        return [Detection(BBox(10, 20, 110, 60), 0.87)]


class RejectingReader:
    model_name = "rejecting-reader"

    def read(self, _crop: np.ndarray) -> None:
        return None

    def read_batch(self, crops: list[np.ndarray]) -> list[None]:
        return [None for _ in crops]


def test_default_pipeline_still_rejects_unverified_ocr() -> None:
    image = np.zeros((100, 200, 3), dtype=np.uint8)
    assert infer_image(image, OneBoxDetector(), RejectingReader()) == []


def test_live_inference_keeps_bbox_but_strips_unverified_ocr() -> None:
    image = np.zeros((100, 200, 3), dtype=np.uint8)
    results = infer_image(
        image,
        OneBoxDetector(),
        RejectingReader(),
        include_unverified_detections=True,
    )

    assert len(results) == 1
    assert results[0].detection.bbox.as_xyxy() == (10, 20, 110, 60)
    assert results[0].detection.confidence == 0.87
    assert results[0].ocr is None
    assert results[0].raw_text is None
    assert results[0].normalized_text is None
    assert results[0].parsed is None
