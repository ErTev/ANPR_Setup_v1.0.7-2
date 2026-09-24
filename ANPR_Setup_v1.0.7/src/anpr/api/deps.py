"""Dependency-injected singletons for the API.

Heavy resources (detector, OCR reader, DB engine) are loaded once in the
lifespan event and cached in module globals. FastAPI dependencies read from
these globals so each request reuses the same instance — model files are
huge, reloading per request is unacceptable.
"""

# API'nin ortak model, veritabanı ve kilit bağımlılıklarını tek yerde saklar.
from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import TYPE_CHECKING

from anpr.config import Settings, get_settings

if TYPE_CHECKING:
    from anpr.detector.base import Detector
    from anpr.ocr.base import PlateReader
    from anpr.storage.repository import DetectionRepository


@lru_cache(maxsize=1)
# API ortak bağımlılıkları içindeki bu yardımcı adımı yürütür.
def _settings_singleton() -> Settings:
    return get_settings()


# API ortak bağımlılıkları için bu işlemi yürütür.
def app_settings() -> Settings:
    return _settings_singleton()


_DETECTOR: Detector | None = None
_READER: PlateReader | None = None
_REPO: DetectionRepository | None = None
_INFERENCE_LOCK: asyncio.Lock | None = None


# API ortak bağımlılıkları için kullanılan ortak bağımlılığı günceller.
def set_detector(d: Detector) -> None:
    global _DETECTOR
    _DETECTOR = d


# API ortak bağımlılıkları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_detector() -> Detector:
    if _DETECTOR is None:
        raise RuntimeError("Detector not initialized — lifespan event missing?")
    return _DETECTOR


# API ortak bağımlılıkları için kullanılan ortak bağımlılığı günceller.
def set_reader(r: PlateReader) -> None:
    global _READER
    _READER = r


# API ortak bağımlılıkları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_reader() -> PlateReader:
    if _READER is None:
        raise RuntimeError("Reader not initialized — lifespan event missing?")
    return _READER


# API ortak bağımlılıkları için kullanılan ortak bağımlılığı günceller.
def set_repo(r: DetectionRepository) -> None:
    global _REPO
    _REPO = r


# API ortak bağımlılıkları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_repo() -> DetectionRepository:
    if _REPO is None:
        raise RuntimeError("DetectionRepository not initialized — lifespan event missing?")
    return _REPO


# API ortak bağımlılıkları için kullanılan ortak bağımlılığı günceller.
def set_inference_lock(lock: asyncio.Lock) -> None:
    global _INFERENCE_LOCK
    _INFERENCE_LOCK = lock


# API ortak bağımlılıkları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_inference_lock() -> asyncio.Lock:
    if _INFERENCE_LOCK is None:
        raise RuntimeError("Inference lock not initialized — lifespan event missing?")
    return _INFERENCE_LOCK
