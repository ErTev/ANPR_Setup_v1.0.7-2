"""Detector abstraction.

Concrete detector adapters implement `Detector`. The pipeline only depends on
this Protocol, so swapping fast-alpr for a fine-tuned YOLO26 or RF-DETR is a
one-line change.
"""

# Tüm plaka tespit modellerinin ortak veri tiplerini ve sözleşmesini tanımlar.
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np


@dataclass(slots=True, frozen=True)
# plaka tespit modeli içinde kullanılan BBox veri veya işlem bileşenidir.
class BBox:
    """Axis-aligned bounding box; integer pixel coords; (x2, y2) exclusive."""

    x1: int
    y1: int
    x2: int
    y2: int

    @property
    # plaka tespit modeli için bu işlemi yürütür.
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    # plaka tespit modeli için bu işlemi yürütür.
    def height(self) -> int:
        return self.y2 - self.y1

    @property
    # plaka tespit modeli için bu işlemi yürütür.
    def area(self) -> int:
        return self.width * self.height

    # plaka tespit modeli için bu işlemi yürütür.
    def crop(self, image: np.ndarray) -> np.ndarray:
        return image[self.y1 : self.y2, self.x1 : self.x2]

    # plaka tespit modeli için bu işlemi yürütür.
    def as_xyxy(self) -> tuple[int, int, int, int]:
        return self.x1, self.y1, self.x2, self.y2

    # plaka tespit modeli için bu işlemi yürütür.
    def as_xywh(self) -> tuple[int, int, int, int]:
        return self.x1, self.y1, self.width, self.height

    # plaka tespit modeli için bu işlemi yürütür.
    def clip(self, max_w: int, max_h: int) -> BBox:
        return BBox(
            max(0, min(self.x1, max_w)),
            max(0, min(self.y1, max_h)),
            max(0, min(self.x2, max_w)),
            max(0, min(self.y2, max_h)),
        )


@dataclass(slots=True, frozen=True)
# plaka tespit modeli içinde kullanılan Detection veri veya işlem bileşenidir.
class Detection:
    bbox: BBox
    confidence: float
    class_id: int = 0


@runtime_checkable
# plaka tespit modeli içinde kullanılan Detector veri veya işlem bileşenidir.
class Detector(Protocol):
    # plaka tespit modeli için bu işlemi yürütür.
    def detect(self, image: np.ndarray) -> list[Detection]: ...
