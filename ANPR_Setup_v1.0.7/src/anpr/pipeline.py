"""End-to-end inference.

- `infer_image()` — synchronous one-shot used by the CLI and tests.
- `Pipeline` — async streaming class with frame-skip + tracking + temporal voting.
"""

# Görüntüyü tespit, takip, OCR ve plaka doğrulama adımlarından geçirir.
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from anpr.detector.base import Detection, Detector
from anpr.ocr.base import OcrResult, PlateReader
from anpr.postprocess.confusion import correct_confusions
from anpr.postprocess.dewarp import dewarp
from anpr.postprocess.temporal import TemporalVoter
from anpr.postprocess.turkish import TurkishPlate, parse_turkish_plate
from anpr.tracker.iou import IoUTracker


@dataclass(slots=True, frozen=True)
# plaka işleme hattı içinde kullanılan PlateRead veri veya işlem bileşenidir.
class PlateRead:
    detection: Detection
    ocr: OcrResult | None
    raw_text: str | None
    normalized_text: str | None
    parsed: TurkishPlate | None

    @property
    # plaka işleme hattı için bu işlemi yürütür.
    def is_valid_turkish_plate(self) -> bool:
        return self.parsed is not None


@dataclass(slots=True, frozen=True)
# plaka işleme hattı içinde kullanılan StreamReadEvent veri veya işlem bileşenidir.
class StreamReadEvent:
    """A single read emitted by the streaming pipeline."""

    frame_idx: int
    track_id: int
    plate: PlateRead
    confirmed: str | None  # Zamansal oylama gerekli kare sayısına ulaştığında atanır.


# plaka işleme hattı için bu işlemi yürütür.
def read_image(path: str | Path) -> np.ndarray:
    # Diskteki görüntüyü OpenCV biçiminde yükler; okunamazsa anlamlı hata üretir.
    img = cv2.imread(str(path))
    if img is None:
        raise FileNotFoundError(f"could not read image: {path}")
    return img


# plaka işleme hattı içindeki bu yardımcı adımı yürütür.
def _build_plate_read(det: Detection, ocr: OcrResult | None) -> PlateRead:
    if ocr is None:
        return PlateRead(det, None, None, None, None)
    normalized = "".join(ocr.text.split()).upper()
    parsed = parse_turkish_plate(normalized)
    if parsed is None:
        for candidate in correct_confusions(normalized):
            parsed = parse_turkish_plate(candidate)
            if parsed is not None:
                normalized = candidate
                break
    return PlateRead(
        detection=det,
        ocr=ocr,
        raw_text=ocr.text,
        normalized_text=normalized,
        parsed=parsed,
    )


def _enhance_plate_crop(crop: np.ndarray) -> np.ndarray:
    """Create a cheap contrast/sharpness variant for the agreement OCR pass."""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    contrasted = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    blurred = cv2.GaussianBlur(contrasted, (3, 3), 0)
    sharpened = cv2.addWeighted(contrasted, 1.5, blurred, -0.5, 0)
    return cv2.cvtColor(sharpened, cv2.COLOR_GRAY2BGR)


def _verify_plate_crop(
    det: Detection,
    crop: np.ndarray,
    reader: PlateReader,
    first_ocr: OcrResult | None,
    *,
    min_ocr_confidence: float,
) -> PlateRead | None:
    """Accept only two confident OCR reads that resolve to the same plate."""
    first = _build_plate_read(det, first_ocr)
    if (
        first.parsed is None
        or first.ocr is None
        or first.ocr.confidence < min_ocr_confidence
    ):
        return None

    second_ocr = reader.read(_enhance_plate_crop(crop))
    second = _build_plate_read(det, second_ocr)
    if (
        second.parsed is None
        or second.ocr is None
        or second.ocr.confidence < min_ocr_confidence
        or second.parsed.canonical != first.parsed.canonical
    ):
        return None

    verified_ocr = OcrResult(
        text=first.ocr.text,
        confidence=min(first.ocr.confidence, second.ocr.confidence),
        char_confidences=first.ocr.char_confidences,
    )
    return _build_plate_read(det, verified_ocr)


# plaka işleme hattı için bu işlemi yürütür.
def infer_image(
    image: np.ndarray | str | Path,
    detector: Detector,
    reader: PlateReader,
    *,
    min_ocr_confidence: float = 0.90,
    include_unverified_detections: bool = False,
) -> list[PlateRead]:
    # Dedektörü bir kez, ikinci OCR'ı yalnızca küçük ve geçerli plaka adayında çalıştırır.
    """Run one detection pass and require two agreeing OCR crop reads."""
    if not isinstance(image, np.ndarray):
        image = read_image(image)
    detections = detector.detect(image)
    crops = [d.bbox.crop(image) for d in detections]
    ocr_results = reader.read_batch(crops)
    verified: list[PlateRead] = []
    for detection, crop, first_ocr in zip(
        detections,
        crops,
        ocr_results,
        strict=True,
    ):
        plate = _verify_plate_crop(
            detection,
            crop,
            reader,
            first_ocr,
            min_ocr_confidence=min_ocr_confidence,
        )
        if plate is not None:
            verified.append(plate)
        elif include_unverified_detections:
            # Canli arayuz dedektorun cizdigi kutuyu OCR sonucu gecersiz olsa da
            # gosterebilir. OCR bilgilerini bos birakarak bu adaylarin plaka
            # listesine veya kayit akimina girmesini engelleriz.
            verified.append(PlateRead(detection, None, None, None, None))
    return verified


# plaka işleme hattı içinde kullanılan Pipeline veri veya işlem bileşenidir.
class Pipeline:
    """Async streaming pipeline with frame-skip + tracking + temporal voting.

    Detect every Nth frame; track between using IoU; OCR per detection on the
    detected frames; majority-vote across the per-track read history.
    """

    # plaka işleme hattı bileşeninin başlangıç ayarlarını ve çalışma durumunu oluşturur.
    def __init__(
        self,
        detector: Detector,
        reader: PlateReader,
        *,
        detect_every_n: int = 3,
        temporal_window: int = 8,
        min_track_dwell: int = 5,
        temporal_top_k: int = 3,
        temporal_settings_provider: Callable[[], tuple[int, int, int]] | None = None,
        detect_every_n_provider: Callable[[], int] | None = None,
        min_ocr_confidence: float = 0.90,
        sr_min_plate_width: int = 0,
        inference_lock: asyncio.Lock | None = None,
    ) -> None:
        if detect_every_n < 1:
            raise ValueError("detect_every_n must be >= 1")
        self._detector = detector
        self._reader = reader
        self._detect_every_n = detect_every_n
        self._tracker = IoUTracker()
        self._voter = TemporalVoter(
            window=temporal_window,
            min_dwell=min_track_dwell,
            top_k=temporal_top_k,
        )
        self._temporal_settings_provider = temporal_settings_provider
        self._detect_every_n_provider = detect_every_n_provider
        self._min_ocr_confidence = min_ocr_confidence
        self._sr_min_w = sr_min_plate_width
        self._inference_lock = inference_lock

    # plaka işleme hattı içindeki bu yardımcı adımı yürütür.
    async def _process_detected_frame(
        self,
        frame: np.ndarray,
        frame_idx: int,
    ) -> list[StreamReadEvent]:
        # Bir karedeki tespitleri takip kimliği, OCR ve zamansal oy ile işler.
        if self._temporal_settings_provider is not None:
            window, min_dwell, top_k = self._temporal_settings_provider()
            self._voter.configure(window=window, min_dwell=min_dwell, top_k=top_k)

        loop = asyncio.get_running_loop()
        detections = await loop.run_in_executor(None, self._detector.detect, frame)
        tracked = self._tracker.update(detections)
        events: list[StreamReadEvent] = []

        for track_id, det in tracked:
            crop = det.bbox.crop(frame)
            if crop.size == 0:
                continue
            if self._sr_min_w > 0 and crop.shape[1] < self._sr_min_w:
                pass  # Netleştirme için ayrılan yer; Real-ESRGAN varsa buraya bağlanabilir.
            crop = dewarp(crop)
            first_ocr = await loop.run_in_executor(None, self._reader.read, crop)
            plate = await loop.run_in_executor(
                None,
                lambda: _verify_plate_crop(
                    det,
                    crop,
                    self._reader,
                    first_ocr,
                    min_ocr_confidence=self._min_ocr_confidence,
                ),
            )
            if plate is None:
                continue

            confirmed: str | None = None
            if plate.parsed is not None and plate.ocr is not None:
                confirmed = self._voter.observe(
                    track_id, plate.parsed.canonical, plate.ocr.confidence
                )

            events.append(
                StreamReadEvent(
                    frame_idx=frame_idx,
                    track_id=track_id,
                    plate=plate,
                    confirmed=confirmed,
                )
            )

        return events

    # plaka işleme hattı için bu işlemi yürütür.
    async def process(self, frames: AsyncIterator[np.ndarray]) -> AsyncIterator[StreamReadEvent]:
        # Sürekli kamera akışını, her karede yeniden model çalıştırmadan tüketir.
        idx = 0
        async for frame in frames:
            if self._detect_every_n_provider is not None:
                self._detect_every_n = self._detect_every_n_provider()
            if idx % self._detect_every_n != 0:
                idx += 1
                continue

            if self._inference_lock is None:
                events = await self._process_detected_frame(frame, idx)
            else:
                async with self._inference_lock:
                    events = await self._process_detected_frame(frame, idx)

            for event in events:
                yield event
            idx += 1
