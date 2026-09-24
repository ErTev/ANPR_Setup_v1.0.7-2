"""WebSocket /ws/stream — receives binary JPEG frames, emits JSON read events.

Producer/consumer pattern with a small bounded queue. The producer reads
frames off the WebSocket; the consumer is the streaming `Pipeline`. Frames
are dropped on queue overflow to keep latency bounded.

When a read is confirmed by the temporal voter the HMAC-hashed plate is
persisted to the configured database (raw plate text is never stored — see
`anpr.storage.hashing` for the KVKK/GDPR rationale).
"""

# WebSocket ile gelen görüntü akışını plaka tespit hattına aktarır.
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Annotated, Any

import cv2
import numpy as np
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from anpr.api.deps import (
    app_settings,
    get_detector,
    get_inference_lock,
    get_reader,
    get_repo,
)
from anpr.config import Settings
from anpr.detector.base import Detector
from anpr.logging import get_logger
from anpr.observability import ACTIVE_STREAMS, CONFIRMED_PLATES, DETECTIONS
from anpr.ocr.base import PlateReader
from anpr.pipeline import Pipeline
from anpr.runtime_configuration import get_runtime_configuration
from anpr.storage.hashing import hash_plate
from anpr.storage.models import Detection
from anpr.storage.repository import DetectionRepository

router = APIRouter()
log = get_logger(__name__)


@router.websocket("/ws/stream")
# canlı görüntü WebSocket akışı için bu işlemi yürütür.
async def stream_ws(
    websocket: WebSocket,
    settings: Annotated[Settings, Depends(app_settings)],
    detector: Annotated[Detector, Depends(get_detector)],
    reader: Annotated[PlateReader, Depends(get_reader)],
    repo: Annotated[DetectionRepository, Depends(get_repo)],
    inference_lock: Annotated[asyncio.Lock, Depends(get_inference_lock)],
) -> None:
    await websocket.accept()
    ACTIVE_STREAMS.inc()
    log.info("stream.connect")

    queue: asyncio.Queue[np.ndarray | None] = asyncio.Queue(maxsize=4)
    # Ham plaka verisi yerine yalnızca HMAC üretmek için gizli pepper bellekte tutulur.
    pepper = settings.plate_hmac_pepper.get_secret_value()
    persisted_track_ids: set[int] = set()

    # canlı görüntü WebSocket akışı için bu işlemi yürütür.
    async def producer() -> None:
        try:
            while True:
                blob = await websocket.receive_bytes()
                arr = np.frombuffer(blob, dtype=np.uint8)
                frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if frame is None:
                    continue
                if queue.full():
                    # Canlı yayında gecikme büyümesin diye en eski kareyi düşürür.
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                await queue.put(frame)
        except WebSocketDisconnect:
            await queue.put(None)

    # canlı görüntü WebSocket akışı için bu işlemi yürütür.
    async def frames() -> AsyncIterator[np.ndarray]:
        # None değeri üretici bağlantısının kapandığını tüketiciye bildirir.
        while True:
            f = await queue.get()
            if f is None:
                return
            yield f

    runtime_configuration = get_runtime_configuration()
    temporal = runtime_configuration.temporal_snapshot()

    def current_temporal_settings() -> tuple[int, int, int]:
        current = runtime_configuration.temporal_snapshot()
        return current.window, current.min_dwell, current.top_k

    def current_detect_every_n() -> int:
        return runtime_configuration.temporal_snapshot().detect_every_n

    pipeline = Pipeline(
        detector,
        reader,
        detect_every_n=temporal.detect_every_n,
        temporal_window=temporal.window,
        min_track_dwell=temporal.min_dwell,
        temporal_top_k=temporal.top_k,
        temporal_settings_provider=current_temporal_settings,
        detect_every_n_provider=current_detect_every_n,
        min_ocr_confidence=max(0.90, float(settings.ocr_fallback_threshold)),
        sr_min_plate_width=settings.sr_min_plate_width,
        inference_lock=inference_lock,
    )

    prod_task = asyncio.create_task(producer())

    try:
        async for event in pipeline.process(frames()):
            payload: dict[str, Any] = {
                "frame_idx": event.frame_idx,
                "track_id": event.track_id,
                "bbox": list(event.plate.detection.bbox.as_xyxy()),
                "detection_confidence": event.plate.detection.confidence,
                "raw_text": event.plate.raw_text,
                "normalized_text": event.plate.normalized_text,
                "parsed": (
                    {
                        "canonical": event.plate.parsed.canonical,
                        "province_code": event.plate.parsed.province_code,
                        "province_name": event.plate.parsed.province_name,
                    }
                    if event.plate.parsed
                    else None
                ),
                "confirmed": event.confirmed,
            }
            await websocket.send_json(payload)

            DETECTIONS.labels(
                route="stream",
                parsed="valid" if event.plate.parsed else "invalid",
            ).inc()

            if (
                event.confirmed is not None
                and event.plate.parsed is not None
                and event.track_id not in persisted_track_ids
            ):
                # Aynı takip kimliğini yalnızca ilk doğrulanmış okumada veritabanına yazar.
                CONFIRMED_PLATES.labels(province_code=event.plate.parsed.province_code).inc()
                await repo.save(
                    Detection(
                        track_id=event.track_id,
                        plate_hmac=hash_plate(event.confirmed, pepper),
                        province_code=event.plate.parsed.province_code,
                        confidence=event.plate.detection.confidence,
                        bbox_x1=event.plate.detection.bbox.x1,
                        bbox_y1=event.plate.detection.bbox.y1,
                        bbox_x2=event.plate.detection.bbox.x2,
                        bbox_y2=event.plate.detection.bbox.y2,
                        confirmed=True,
                    )
                )
                persisted_track_ids.add(event.track_id)
                log.info(
                    "stream.persisted",
                    track_id=event.track_id,
                    province=event.plate.parsed.province_code,
                )
    except WebSocketDisconnect:
        log.info("stream.client_disconnect")
    except Exception:
        log.exception("stream.error")
        raise
    finally:
        # Bağlantı hata ile bitse de üretici görevini iptal edip metrik sayacını dengeler.
        prod_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await prod_task
        ACTIVE_STREAMS.dec()
        log.info("stream.disconnect")
