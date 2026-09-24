"""Runtime-editable ANPR configuration endpoints."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator

from anpr.runtime_configuration import (
    TemporalVotingConfiguration,
    get_runtime_configuration,
)
from anpr.api.deps import get_inference_lock, set_detector
from anpr.config import get_settings
from anpr.detector_catalog import (
    detector_model_option,
    detector_model_path,
    list_detector_models,
    save_selected_detector_model,
    selected_detector_model_id,
)

router = APIRouter(prefix="/api/v1/configuration", tags=["configuration"])


class TemporalVotingOut(BaseModel):
    window: int
    min_dwell: int
    top_k: int
    detect_every_n: int
    usb_processing_interval_ms: int
    rtsp_processing_interval_ms: int
    camera_cooldown_seconds: int


class TemporalVotingUpdate(BaseModel):
    window: int = Field(default=8, ge=1, le=100)
    min_dwell: int = Field(default=5, ge=1, le=100)
    top_k: int = Field(default=3, ge=1, le=100)
    detect_every_n: int = Field(default=3, ge=1, le=30)
    usb_processing_interval_ms: int = Field(default=1200, ge=100, le=60000)
    rtsp_processing_interval_ms: int = Field(default=1600, ge=100, le=60000)
    camera_cooldown_seconds: int = Field(default=60, ge=0, le=3600)

    @model_validator(mode="after")
    def _validate_top_k(self) -> TemporalVotingUpdate:
        if self.window < self.min_dwell:
            raise ValueError("window, min_dwell değerinden küçük olamaz")
        if self.top_k > self.min_dwell:
            raise ValueError("top_k, min_dwell değerinden büyük olamaz")
        return self


class DetectorModelUpdate(BaseModel):
    model_id: str = Field(min_length=1, max_length=64)


def _response(config: TemporalVotingConfiguration) -> TemporalVotingOut:
    return TemporalVotingOut(
        window=config.window,
        min_dwell=config.min_dwell,
        top_k=config.top_k,
        detect_every_n=config.detect_every_n,
        usb_processing_interval_ms=config.usb_processing_interval_ms,
        rtsp_processing_interval_ms=config.rtsp_processing_interval_ms,
        camera_cooldown_seconds=config.camera_cooldown_seconds,
    )


@router.get("/temporal-voting", response_model=TemporalVotingOut)
async def get_temporal_voting() -> TemporalVotingOut:
    return _response(get_runtime_configuration().temporal_snapshot())


@router.put("/temporal-voting", response_model=TemporalVotingOut)
async def update_temporal_voting(payload: TemporalVotingUpdate) -> TemporalVotingOut:
    updated = get_runtime_configuration().update_temporal(
        window=payload.window,
        min_dwell=payload.min_dwell,
        top_k=payload.top_k,
        detect_every_n=payload.detect_every_n,
        usb_processing_interval_ms=payload.usb_processing_interval_ms,
        rtsp_processing_interval_ms=payload.rtsp_processing_interval_ms,
        camera_cooldown_seconds=payload.camera_cooldown_seconds,
    )
    return _response(updated)


@router.get("/detector-model")
async def get_detector_model() -> dict[str, object]:
    settings = get_settings()
    return {
        "selected_model_id": selected_detector_model_id(settings.app_root),
        "models": list_detector_models(settings.app_root),
    }


@router.put("/detector-model")
async def update_detector_model(payload: DetectorModelUpdate) -> dict[str, object]:
    settings = get_settings()
    option = detector_model_option(payload.model_id)
    model_path = detector_model_path(settings.app_root, payload.model_id)

    from anpr.detector.fast_alpr import FastAlprDetector

    detector = await asyncio.to_thread(
        FastAlprDetector,
        model_name=payload.model_id,
        conf_threshold=settings.detector_conf_threshold,
        model_path=model_path,
    )
    inference_lock = get_inference_lock()
    async with inference_lock:
        save_selected_detector_model(settings.app_root, payload.model_id)
        set_detector(detector)

    return {
        "selected_model_id": payload.model_id,
        "label": option.label,
        "input_size": option.input_size,
    }
