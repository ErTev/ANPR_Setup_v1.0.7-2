from __future__ import annotations

import numpy as np

from anpr.detector.base import BBox, Detection
from anpr.ocr.base import OcrResult
from anpr.pipeline import infer_image


class _SingleDetection:
    def __init__(self) -> None:
        self.calls = 0

    def detect(self, _image: np.ndarray) -> list[Detection]:
        self.calls += 1
        return [Detection(BBox(20, 20, 220, 80), 0.80)]


class _TwoPassReader:
    def __init__(
        self,
        first: OcrResult | None,
        second: OcrResult | None,
    ) -> None:
        self.first = first
        self.second = second
        self.second_pass_calls = 0
        self.second_pass_shapes: list[tuple[int, ...]] = []

    def read_batch(self, crops: list[np.ndarray]) -> list[OcrResult | None]:
        return [self.first for _ in crops]

    def read(self, crop: np.ndarray) -> OcrResult | None:
        self.second_pass_calls += 1
        self.second_pass_shapes.append(crop.shape)
        return self.second


def _ocr(text: str, confidence: float = 0.98) -> OcrResult:
    return OcrResult(text=text, confidence=confidence)


def _frame() -> np.ndarray:
    image = np.zeros((120, 320, 3), dtype=np.uint8)
    image[:, :, 0] = np.arange(320, dtype=np.uint8)
    return image


def test_matching_two_pass_ocr_is_accepted_with_one_detection_pass() -> None:
    detector = _SingleDetection()
    reader = _TwoPassReader(_ocr("33CB1234"), _ocr("33 CB 1234", 0.96))

    reads = infer_image(_frame(), detector, reader, min_ocr_confidence=0.90)

    assert detector.calls == 1
    assert reader.second_pass_calls == 1
    assert reader.second_pass_shapes == [(60, 200, 3)]
    assert len(reads) == 1
    assert reads[0].parsed is not None
    assert reads[0].parsed.canonical == "33 CB 1234"
    assert reads[0].ocr is not None
    assert reads[0].ocr.confidence == 0.96


def test_disagreeing_second_ocr_is_rejected() -> None:
    detector = _SingleDetection()
    reader = _TwoPassReader(_ocr("33CB1234"), _ocr("33CR1234"))

    reads = infer_image(_frame(), detector, reader, min_ocr_confidence=0.90)

    assert detector.calls == 1
    assert reader.second_pass_calls == 1
    assert reads == []


def test_low_confidence_first_ocr_is_rejected_without_second_pass() -> None:
    detector = _SingleDetection()
    reader = _TwoPassReader(_ocr("33CB1234", 0.70), _ocr("33CB1234"))

    reads = infer_image(_frame(), detector, reader, min_ocr_confidence=0.90)

    assert detector.calls == 1
    assert reader.second_pass_calls == 0
    assert reads == []


def test_invalid_first_ocr_is_rejected_without_second_pass() -> None:
    detector = _SingleDetection()
    reader = _TwoPassReader(_ocr("NOT-A-PLATE"), _ocr("33CB1234"))

    reads = infer_image(_frame(), detector, reader, min_ocr_confidence=0.90)

    assert detector.calls == 1
    assert reader.second_pass_calls == 0
    assert reads == []
