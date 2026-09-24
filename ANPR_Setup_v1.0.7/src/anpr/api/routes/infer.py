"""POST /api/v1/infer — upload an image, get plate detections + OCR."""

# Yüklenen tek bir görsel üzerinde plaka tespiti ve OCR çalıştıran endpoint'i sağlar.
from __future__ import annotations

import asyncio
import time
from typing import Annotated

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from anpr.api.deps import app_settings, get_detector, get_inference_lock, get_reader
from anpr.config import Settings
from anpr.detector.base import Detector
from anpr.observability import DETECTIONS, INFERENCE_LATENCY
from anpr.ocr.base import PlateReader
from anpr.pipeline import infer_image

router = APIRouter(prefix="/api/v1", tags=["inference"])


# tek görüntü plaka analizi içinde kullanılan BBoxOut veri veya işlem bileşenidir.
class BBoxOut(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int


# tek görüntü plaka analizi içinde kullanılan ParsedOut veri veya işlem bileşenidir.
class ParsedOut(BaseModel):
    province_code: str
    province_name: str
    letters: str
    digits: str
    canonical: str


# Tek görüntü analizi endpoint'inin her plaka için döndürdüğü kutu, güven ve OCR sonucunu taşır.
class InferenceResult(BaseModel):
    bbox: BBoxOut
    detection_confidence: float
    ocr_confidence: float | None = None
    raw_text: str | None = None
    normalized_text: str | None = None
    parsed: ParsedOut | None = None


@router.post("/infer", response_model=list[InferenceResult])
# tek görüntü plaka analizi için bu işlemi yürütür.
async def infer_endpoint(
    file: Annotated[UploadFile, File()],
    settings: Annotated[Settings, Depends(app_settings)],
    detector: Annotated[Detector, Depends(get_detector)],
    reader: Annotated[PlateReader, Depends(get_reader)],
    inference_lock: Annotated[asyncio.Lock, Depends(get_inference_lock)],
) -> list[InferenceResult]:
    # Dosyanın tamamını önce belleğe alır; boyut sınırı modeli gereksiz büyük isteklerden korur.
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="empty upload")
    if len(raw) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail="upload too large")
    try:
        # Sıkıştırılmış yüklemeyi OpenCV'nin BGR görüntü dizisine çözer.
        bgr = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("unsupported or corrupt image")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"cannot decode image: {e}") from e

    start = time.perf_counter()
    # Modeller tekil paylaşılan nesneler olduğu için aynı anda iki çıkarımı sıraya alır.
    async with inference_lock:
        reads = await asyncio.to_thread(
            infer_image,
            bgr,
            detector,
            reader,
            min_ocr_confidence=max(
                0.90,
                float(getattr(settings, "ocr_fallback_threshold", 0.90)),
            ),
            include_unverified_detections=True,
        )
    INFERENCE_LATENCY.labels(route="infer").observe(time.perf_counter() - start)
    for r in reads:
        # Başarılı ve geçersiz okumaları ayrı metrik olarak sayar.
        DETECTIONS.labels(route="infer", parsed="valid" if r.parsed else "invalid").inc()
    return [
        InferenceResult(
            bbox=BBoxOut(
                x1=r.detection.bbox.x1,
                y1=r.detection.bbox.y1,
                x2=r.detection.bbox.x2,
                y2=r.detection.bbox.y2,
            ),
            detection_confidence=r.detection.confidence,
            ocr_confidence=r.ocr.confidence if r.ocr is not None else None,
            raw_text=r.raw_text,
            normalized_text=r.normalized_text,
            parsed=(
                ParsedOut(
                    province_code=r.parsed.province_code,
                    province_name=r.parsed.province_name,
                    letters=r.parsed.letters,
                    digits=r.parsed.digits,
                    canonical=r.parsed.canonical,
                )
                if r.parsed
                else None
            ),
        )
        for r in reads
    ]
