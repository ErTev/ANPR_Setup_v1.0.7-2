"""fast-alpr 0.4.0+ detector adapter."""

# fast-alpr model çıktısını ANPR'nin standart tespit biçimine dönüştürür.
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import cv2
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
        self._conf_threshold = float(conf_threshold)
        output_shape = self._impl.model.get_outputs()[0].shape
        self._uses_raw_output = (
            len(output_shape) == 3
            and output_shape[0] == 1
            and (output_shape[1] == 5 or output_shape[2] == 5)
        )

    @property
    # FastALPR tespit modeli için bu işlemi yürütür.
    def model_name(self) -> str:
        return self._model_name

    # FastALPR tespit modeli için bu işlemi yürütür.
    def detect(self, image: np.ndarray) -> list[Detection]:
        """Run detection. `image` is HxWx3 BGR uint8 (OpenCV convention)."""
        if self._uses_raw_output:
            detections = self._detect_raw_output(image)
        else:
            raw = self._impl.predict(image)
            # predict() tek görüntüde düz liste, toplu çağrıda iç içe liste döndürür.
            # Bu uygulama her çağrıda yalnızca tek görüntü gönderir.
            if raw and isinstance(raw[0], list):
                raw = raw[0]
            h, w = image.shape[:2]
            detections = [_to_detection(r, w, h) for r in raw]
        if detections:
            return detections

        # YOLO, özellikle ekranda veya kâğıtta gösterilen yakın plakalarda araç
        # bağlamı bulunmadığında net bir plaka dikdörtgenini kaçırabiliyor.
        # Yalnız ana model hiç sonuç üretmediğinde hafif geometrik adaylar
        # döndürülür. Yanlış adaylar sonraki OCR + Türk plaka doğrulamasında elenir.
        return _find_rectangular_plate_candidates(image)

    def _detect_raw_output(self, image: np.ndarray) -> list[Detection]:
        """Decode Ultralytics raw ``[1, 4 + classes, anchors]`` output."""
        from open_image_models.detection.core.yolo_v9.preprocess import preprocess

        inputs, ratio, (pad_x, pad_y) = preprocess(image, self._impl.img_size)
        predictions = np.asarray(
            self._impl.model.run(
                [self._impl.output_name],
                {self._impl.input_name: inputs},
            )[0]
        )
        rows = _prediction_rows(predictions)
        if rows.size == 0 or rows.shape[1] < 5:
            return []

        scores = rows[:, 4:].max(axis=1)
        candidate_indices = np.flatnonzero(scores >= self._conf_threshold)
        if candidate_indices.size == 0:
            return []

        candidate_scores = scores[candidate_indices]
        candidate_boxes = _xywh_to_xyxy(rows[candidate_indices, :4])
        kept_indices = _non_max_suppression(
            candidate_boxes,
            candidate_scores,
            iou_threshold=0.45,
        )

        height, width = image.shape[:2]
        ratio_x, ratio_y = ratio
        detections: list[Detection] = []
        for index in kept_indices:
            x1, y1, x2, y2 = candidate_boxes[index]
            bbox = BBox(
                math.floor((x1 - pad_x) / ratio_x),
                math.floor((y1 - pad_y) / ratio_y),
                math.ceil((x2 - pad_x) / ratio_x),
                math.ceil((y2 - pad_y) / ratio_y),
            ).clip(width, height)
            if bbox.x2 > bbox.x1 and bbox.y2 > bbox.y1:
                detections.append(
                    Detection(
                        bbox=bbox,
                        confidence=float(candidate_scores[index]),
                    )
                )
        return detections


def _prediction_rows(output: np.ndarray) -> np.ndarray:
    if output.ndim != 3 or output.shape[0] != 1:
        raise ValueError(f"Desteklenmeyen ham YOLO çıktı şekli: {output.shape}")
    predictions = output[0]
    if predictions.shape[0] < predictions.shape[1]:
        predictions = predictions.T
    return predictions


def _xywh_to_xyxy(boxes: np.ndarray) -> np.ndarray:
    converted = np.empty_like(boxes, dtype=np.float32)
    converted[:, 0] = boxes[:, 0] - boxes[:, 2] / 2
    converted[:, 1] = boxes[:, 1] - boxes[:, 3] / 2
    converted[:, 2] = boxes[:, 0] + boxes[:, 2] / 2
    converted[:, 3] = boxes[:, 1] + boxes[:, 3] / 2
    return converted


def _non_max_suppression(
    boxes: np.ndarray,
    scores: np.ndarray,
    *,
    iou_threshold: float,
    max_detections: int = 300,
) -> list[int]:
    order = scores.argsort()[::-1]
    if order.size > 3_000:
        order = order[:3_000]
    keep: list[int] = []
    while order.size and len(keep) < max_detections:
        current = int(order[0])
        keep.append(current)
        if order.size == 1:
            break
        remaining = order[1:]
        x1 = np.maximum(boxes[current, 0], boxes[remaining, 0])
        y1 = np.maximum(boxes[current, 1], boxes[remaining, 1])
        x2 = np.minimum(boxes[current, 2], boxes[remaining, 2])
        y2 = np.minimum(boxes[current, 3], boxes[remaining, 3])
        intersection = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
        current_area = max(0.0, float(boxes[current, 2] - boxes[current, 0])) * max(
            0.0,
            float(boxes[current, 3] - boxes[current, 1]),
        )
        remaining_area = np.maximum(0.0, boxes[remaining, 2] - boxes[remaining, 0]) * np.maximum(
            0.0,
            boxes[remaining, 3] - boxes[remaining, 1],
        )
        union = current_area + remaining_area - intersection
        iou = np.divide(
            intersection,
            union,
            out=np.zeros_like(intersection),
            where=union > 0,
        )
        order = remaining[iou <= iou_threshold]
    return keep


def _find_rectangular_plate_candidates(
    image: np.ndarray,
    *,
    max_candidates: int = 4,
) -> list[Detection]:
    """Find a few plate-shaped rectangles as a detector-empty fallback."""
    if image.ndim != 3 or image.shape[0] < 40 or image.shape[1] < 100:
        return []

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 50, 150)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 3))
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    height, width = gray.shape
    frame_area = float(height * width)
    ranked: list[tuple[float, BBox]] = []

    for contour in contours:
        x, y, box_width, box_height = cv2.boundingRect(contour)
        box_area = float(box_width * box_height)
        aspect_ratio = box_width / max(box_height, 1)
        if (
            box_area < frame_area * 0.002
            or box_area > frame_area * 0.35
            or box_width < 100
            or box_height < 20
            or not 2.0 <= aspect_ratio <= 7.5
        ):
            continue

        contour_fill = float(cv2.contourArea(contour)) / max(box_area, 1.0)
        if contour_fill < 0.05:
            continue

        ratio_score = 1.0 - min(abs(aspect_ratio - 4.5) / 4.5, 1.0)
        score = ratio_score + min(contour_fill, 1.0) * 0.2
        ranked.append((score, BBox(x, y, x + box_width, y + box_height)))

    ranked.sort(key=lambda item: item[0], reverse=True)
    selected: list[tuple[float, BBox]] = []
    for score, bbox in ranked:
        if any(_mostly_overlaps(bbox, existing) for _, existing in selected):
            continue
        selected.append((score, bbox))
        if len(selected) >= max_candidates:
            break

    return [
        Detection(
            bbox=bbox.clip(width, height),
            confidence=min(0.55, max(0.40, score / 2.0)),
        )
        for score, bbox in selected
    ]


def _mostly_overlaps(left: BBox, right: BBox) -> bool:
    intersection_width = max(0, min(left.x2, right.x2) - max(left.x1, right.x1))
    intersection_height = max(0, min(left.y2, right.y2) - max(left.y1, right.y1))
    intersection = intersection_width * intersection_height
    left_area = max(1, (left.x2 - left.x1) * (left.y2 - left.y1))
    right_area = max(1, (right.x2 - right.x1) * (right.y2 - right.y1))
    return intersection / min(left_area, right_area) >= 0.80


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
