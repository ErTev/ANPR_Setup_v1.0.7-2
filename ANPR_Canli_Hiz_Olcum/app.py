from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np


APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = APP_DIR / "settings.json"


@dataclass
class LiveMetrics:
    started_at: float = field(default_factory=time.perf_counter)
    detector_calls: int = 0
    detection_count: int = 0
    ocr_calls: int = 0
    successful_ocr: int = 0
    detector_seconds: float = 0.0
    ocr_seconds: float = 0.0
    detector_latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    ocr_latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    detector_call_times: deque[float] = field(default_factory=deque)
    detection_times: deque[float] = field(default_factory=deque)
    ocr_call_times: deque[float] = field(default_factory=deque)
    successful_ocr_times: deque[float] = field(default_factory=deque)

    @staticmethod
    def _mark(queue: deque[float], now: float, count: int = 1) -> None:
        queue.extend([now] * count)

    @staticmethod
    def _rate(queue: deque[float], now: float, window: float = 5.0) -> float:
        cutoff = now - window
        while queue and queue[0] < cutoff:
            queue.popleft()
        if not queue:
            return 0.0
        observed = min(window, max(now - queue[0], 1.0))
        return len(queue) / observed

    @staticmethod
    def _avg(values: deque[float]) -> float:
        return statistics.fmean(values) if values else 0.0

    @staticmethod
    def _p95(values: deque[float]) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]

    def record_detector(self, seconds: float, detections: int, now: float) -> None:
        self.detector_calls += 1
        self.detection_count += detections
        self.detector_seconds += seconds
        self.detector_latencies_ms.append(seconds * 1000.0)
        self._mark(self.detector_call_times, now)
        self._mark(self.detection_times, now, detections)

    def record_ocr(self, seconds: float, successful: bool, now: float) -> None:
        self.ocr_calls += 1
        self.successful_ocr += int(successful)
        self.ocr_seconds += seconds
        self.ocr_latencies_ms.append(seconds * 1000.0)
        self._mark(self.ocr_call_times, now)
        if successful:
            self._mark(self.successful_ocr_times, now)

    def lines(self, now: float) -> list[str]:
        elapsed = max(now - self.started_at, 1e-9)
        detector_capacity = self.detector_calls / max(self.detector_seconds, 1e-9)
        ocr_capacity = self.ocr_calls / max(self.ocr_seconds, 1e-9)
        return [
            (
                "TESPIT | canli %.1f kare/sn | model %.1f kare/sn | %.1f tespit/sn"
                % (
                    self._rate(self.detector_call_times, now),
                    detector_capacity,
                    self._rate(self.detection_times, now),
                )
            ),
            (
                "       | gecikme ort %.1f ms | P95 %.1f ms | toplam %d kare / %d tespit"
                % (
                    self._avg(self.detector_latencies_ms),
                    self._p95(self.detector_latencies_ms),
                    self.detector_calls,
                    self.detection_count,
                )
            ),
            (
                "OCR    | canli %.1f kirpim/sn | model %.1f kirpim/sn | %.1f basarili/sn"
                % (
                    self._rate(self.ocr_call_times, now),
                    ocr_capacity,
                    self._rate(self.successful_ocr_times, now),
                )
            ),
            (
                "       | gecikme ort %.1f ms | P95 %.1f ms | toplam %d / basarili %d"
                % (
                    self._avg(self.ocr_latencies_ms),
                    self._p95(self.ocr_latencies_ms),
                    self.ocr_calls,
                    self.successful_ocr,
                )
            ),
            "SURE   | %.1f sn | Q veya ESC: cikis | R: sayaclari sifirla" % elapsed,
        ]

    def snapshot(self, now: float) -> dict[str, float | int]:
        return {
            "elapsed": max(now - self.started_at, 0.0),
            "detector_live_fps": self._rate(self.detector_call_times, now),
            "detector_model_fps": self.detector_calls / max(self.detector_seconds, 1e-9),
            "detections_per_second": self._rate(self.detection_times, now),
            "detector_avg_ms": self._avg(self.detector_latencies_ms),
            "detector_p95_ms": self._p95(self.detector_latencies_ms),
            "detector_calls": self.detector_calls,
            "detection_count": self.detection_count,
            "ocr_live_fps": self._rate(self.ocr_call_times, now),
            "ocr_model_fps": self.ocr_calls / max(self.ocr_seconds, 1e-9),
            "successful_ocr_per_second": self._rate(self.successful_ocr_times, now),
            "ocr_avg_ms": self._avg(self.ocr_latencies_ms),
            "ocr_p95_ms": self._p95(self.ocr_latencies_ms),
            "ocr_calls": self.ocr_calls,
            "successful_ocr": self.successful_ocr,
        }


def load_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "camera_source": 0,
        "detector_model": "yolo-v9-t-384-license-plate-end2end",
        "ocr_model": "cct-s-v2-global-model",
        "ocr_device": "auto",
        "confidence_threshold": 0.4,
        "window_width": 1280,
        "window_height": 720,
    }
    if SETTINGS_FILE.exists():
        loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            defaults.update(loaded)
    return defaults


def parse_source(value: Any) -> int | str:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text) if text.isdigit() else text


def draw_panel(frame: np.ndarray, lines: list[str]) -> None:
    panel_height = 28 + len(lines) * 28
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, 0), (frame.shape[1], panel_height), (10, 10, 10), -1)
    cv2.addWeighted(overlay, 0.76, frame, 0.24, 0, frame)
    for index, line in enumerate(lines):
        color = (80, 230, 255) if index in (0, 2) else (235, 235, 235)
        cv2.putText(
            frame,
            line,
            (18, 31 + index * 28),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            color,
            2,
            cv2.LINE_AA,
        )


def raw_to_box(raw: Any, width: int, height: int) -> tuple[int, int, int, int, float]:
    box = raw.bounding_box
    x1 = max(0, min(int(box.x1), width))
    y1 = max(0, min(int(box.y1), height))
    x2 = max(0, min(int(box.x2), width))
    y2 = max(0, min(int(box.y2), height))
    return x1, y1, x2, y2, float(raw.confidence)


def main() -> int:
    parser = argparse.ArgumentParser(description="Bagimsiz canli ANPR model hiz olcumu")
    parser.add_argument("--source", help="USB kamera numarasi veya RTSP adresi")
    args = parser.parse_args()
    settings = load_settings()
    source = parse_source(args.source if args.source is not None else settings["camera_source"])

    from fast_alpr.default_detector import LicensePlateDetector
    from fast_plate_ocr import LicensePlateRecognizer

    print("Modeller yukleniyor; ilk acilis biraz surebilir...")
    detector = LicensePlateDetector(
        detection_model=settings["detector_model"],
        conf_thresh=float(settings["confidence_threshold"]),
    )
    reader = LicensePlateRecognizer(
        hub_ocr_model=settings["ocr_model"],
        device=settings["ocr_device"],
    )

    capture = cv2.VideoCapture(source)
    capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not capture.isOpened():
        raise RuntimeError(f"Kamera acilamadi: {source!r}")

    title = "ANPR Canli Hiz Olcumu - Cooldown Yok"
    cv2.namedWindow(title, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(title, int(settings["window_width"]), int(settings["window_height"]))
    metrics = LiveMetrics()

    try:
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                print("Kameradan kare alinamadi; yeniden deneniyor...")
                time.sleep(0.05)
                continue

            detector_started = time.perf_counter()
            raw_detections = detector.predict(frame)
            detector_elapsed = time.perf_counter() - detector_started
            if raw_detections and isinstance(raw_detections[0], list):
                raw_detections = raw_detections[0]
            now = time.perf_counter()
            metrics.record_detector(detector_elapsed, len(raw_detections), now)

            height, width = frame.shape[:2]
            for raw in raw_detections:
                x1, y1, x2, y2, confidence = raw_to_box(raw, width, height)
                if x2 <= x1 or y2 <= y1:
                    continue
                crop = frame[y1:y2, x1:x2]
                ocr_started = time.perf_counter()
                results = reader.run(crop, return_confidence=True)
                ocr_elapsed = time.perf_counter() - ocr_started
                text = str(results[0].plate).strip() if results and results[0].plate else ""
                now = time.perf_counter()
                metrics.record_ocr(ocr_elapsed, bool(text), now)

                cv2.rectangle(frame, (x1, y1), (x2, y2), (50, 230, 80), 2)
                label = f"{text or 'OCR yok'}  det:{confidence:.2f}"
                cv2.putText(
                    frame,
                    label,
                    (x1, max(y1 - 9, 18)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (50, 230, 80),
                    2,
                    cv2.LINE_AA,
                )

            now = time.perf_counter()
            draw_panel(frame, metrics.lines(now))
            cv2.imshow(title, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), ord("Q"), 27):
                break
            if key in (ord("r"), ord("R")):
                metrics = LiveMetrics()
    finally:
        capture.release()
        cv2.destroyAllWindows()

    print("\nSON OLCUM")
    for line in metrics.lines(time.perf_counter()):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
