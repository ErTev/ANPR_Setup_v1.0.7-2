"""fast-alpr 0.4.0+ detector adapter."""

# fast-alpr model çıktısını ANPR'nin standart tespit biçimine dönüştürür.
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from anpr.detector.base import BBox, Detection

_BUNDLED_MODEL = (
    Path(__file__).resolve().parents[3]
    / "assets"
    / "models"
    / "yolo-v9-t-384-license-plates-end2end.onnx"
)


# FastALPR tespit modeli içinde kullanılan FastAlprDetector veri veya işlem bileşenidir.
class FastAlprDetector:
    """Wraps the release-bundled YOLOv9-t 384 detector without network access."""

    # FastALPR tespit modeli bileşeninin başlangıç ayarlarını ve çalışma durumunu oluşturur.
    def __init__(
        self,
        model_name: str = "yolo-v9-t-384-license-plate-end2end",
        conf_threshold: float = 0.4,
        model_path: str | Path | None = None,
    ) -> None:
        from open_image_models.detection.core.yolo_v9.inference import (
            YoloV9ObjectDetector,
        )

        resolved_model = Path(model_path or _BUNDLED_MODEL).expanduser().resolve()
        if not resolved_model.is_file():
            raise FileNotFoundError(
                f"Bundled ANPR detector model was not found: {resolved_model}"
            )

        self._impl = YoloV9ObjectDetector(
            model_path=resolved_model,
            conf_thresh=conf_threshold,
            class_labels=["License Plate"],
        )
        self._model_name = model_name

    @property
    # FastALPR tespit modeli için bu işlemi yürütür.
    def model_name(self) -> str:
        return self._model_name

    # FastALPR tespit modeli için bu işlemi yürütür.
    def detect(self, image: np.ndarray) -> list[Detection]:
        """Run detection. `image` is HxWx3 BGR uint8 (OpenCV convention)."""
        raw = self._impl.predict(image)
        # predict() tek görüntüde düz liste, toplu çağrıda iç içe liste döndürür.
        # Bu uygulama her çağrıda yalnızca tek görüntü gönderir.
        if raw and isinstance(raw[0], list):
            raw = raw[0]
        h, w = image.shape[:2]
        return [_to_detection(r, w, h) for r in raw]


# FastALPR tespit modeli içindeki bu yardımcı adımı yürütür.
def _to_detection(raw: Any, max_w: int, max_h: int) -> Detection:
    bbox_obj = raw.bounding_box
    confidence = raw.confidence
    bbox = BBox(
        int(bbox_obj.x1),
        int(bbox_obj.y1),
        int(bbox_obj.x2),
        int(bbox_obj.y2),
    ).clip(max_w, max_h)
    return Detection(bbox=bbox, confidence=float(confidence))
