from __future__ import annotations

import cv2
import numpy as np

from anpr.detector.fast_alpr import _find_rectangular_plate_candidates


def test_rectangular_fallback_finds_plate_shaped_region() -> None:
    image = np.full((540, 960, 3), 230, dtype=np.uint8)
    cv2.rectangle(image, (220, 180), (740, 310), (20, 20, 20), 8)
    cv2.putText(
        image,
        "33 CR 1234",
        (260, 270),
        cv2.FONT_HERSHEY_SIMPLEX,
        2.0,
        (20, 20, 20),
        5,
        cv2.LINE_AA,
    )

    candidates = _find_rectangular_plate_candidates(image)

    assert candidates
    best = candidates[0].bbox
    assert best.x1 <= 240
    assert best.y1 <= 200
    assert best.x2 >= 720
    assert best.y2 >= 290


def test_rectangular_fallback_ignores_blank_frame() -> None:
    image = np.full((540, 960, 3), 127, dtype=np.uint8)

    assert _find_rectangular_plate_candidates(image) == []
