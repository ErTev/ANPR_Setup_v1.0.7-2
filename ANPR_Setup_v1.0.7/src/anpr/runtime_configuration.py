"""Thread-safe, persistent settings that can change while ANPR is running."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

from anpr.config import get_settings


@dataclass(frozen=True, slots=True)
class TemporalVotingConfiguration:
    window: int
    min_dwell: int
    top_k: int
    detect_every_n: int
    usb_processing_interval_ms: int
    rtsp_processing_interval_ms: int
    camera_cooldown_seconds: int


class RuntimeConfiguration:
    def __init__(
        self,
        *,
        window: int = 8,
        min_dwell: int = 5,
        top_k: int = 3,
        detect_every_n: int = 3,
        usb_processing_interval_ms: int = 1200,
        rtsp_processing_interval_ms: int = 1600,
        camera_cooldown_seconds: int = 60,
        storage_path: Path | None = None,
    ) -> None:
        self._lock = Lock()
        self._storage_path = storage_path
        self._temporal = self._load_or_default(
            window=window,
            min_dwell=min_dwell,
            top_k=top_k,
            detect_every_n=detect_every_n,
            usb_processing_interval_ms=usb_processing_interval_ms,
            rtsp_processing_interval_ms=rtsp_processing_interval_ms,
            camera_cooldown_seconds=camera_cooldown_seconds,
        )

    @staticmethod
    def _validated(
        *,
        window: int,
        min_dwell: int,
        top_k: int,
        detect_every_n: int,
        usb_processing_interval_ms: int,
        rtsp_processing_interval_ms: int,
        camera_cooldown_seconds: int,
    ) -> TemporalVotingConfiguration:
        if not 1 <= window <= 100:
            raise ValueError("window must be between 1 and 100")
        if not 1 <= min_dwell <= 100:
            raise ValueError("min_dwell must be between 1 and 100")
        if window < min_dwell:
            raise ValueError("window must be greater than or equal to min_dwell")
        if not 1 <= top_k <= min_dwell:
            raise ValueError("top_k must be between 1 and min_dwell")
        if not 1 <= detect_every_n <= 30:
            raise ValueError("detect_every_n must be between 1 and 30")
        if not 100 <= usb_processing_interval_ms <= 60000:
            raise ValueError("usb_processing_interval_ms must be between 100 and 60000")
        if not 100 <= rtsp_processing_interval_ms <= 60000:
            raise ValueError("rtsp_processing_interval_ms must be between 100 and 60000")
        if not 0 <= camera_cooldown_seconds <= 3600:
            raise ValueError("camera_cooldown_seconds must be between 0 and 3600")
        return TemporalVotingConfiguration(
            window=window,
            min_dwell=min_dwell,
            top_k=top_k,
            detect_every_n=detect_every_n,
            usb_processing_interval_ms=usb_processing_interval_ms,
            rtsp_processing_interval_ms=rtsp_processing_interval_ms,
            camera_cooldown_seconds=camera_cooldown_seconds,
        )

    def temporal_snapshot(self) -> TemporalVotingConfiguration:
        with self._lock:
            return self._temporal

    def update_temporal(
        self,
        *,
        window: int | None = None,
        min_dwell: int,
        top_k: int,
        detect_every_n: int | None = None,
        usb_processing_interval_ms: int | None = None,
        rtsp_processing_interval_ms: int | None = None,
        camera_cooldown_seconds: int | None = None,
    ) -> TemporalVotingConfiguration:
        current = self.temporal_snapshot()
        updated = self._validated(
            window=current.window if window is None else window,
            min_dwell=min_dwell,
            top_k=top_k,
            detect_every_n=(
                current.detect_every_n if detect_every_n is None else detect_every_n
            ),
            usb_processing_interval_ms=(
                current.usb_processing_interval_ms
                if usb_processing_interval_ms is None
                else usb_processing_interval_ms
            ),
            rtsp_processing_interval_ms=(
                current.rtsp_processing_interval_ms
                if rtsp_processing_interval_ms is None
                else rtsp_processing_interval_ms
            ),
            camera_cooldown_seconds=(
                current.camera_cooldown_seconds
                if camera_cooldown_seconds is None
                else camera_cooldown_seconds
            ),
        )
        with self._lock:
            self._persist(updated)
            self._temporal = updated
        return updated

    def _load_or_default(
        self,
        *,
        window: int,
        min_dwell: int,
        top_k: int,
        detect_every_n: int,
        usb_processing_interval_ms: int,
        rtsp_processing_interval_ms: int,
        camera_cooldown_seconds: int,
    ) -> TemporalVotingConfiguration:
        default = self._validated(
            window=window,
            min_dwell=min_dwell,
            top_k=top_k,
            detect_every_n=detect_every_n,
            usb_processing_interval_ms=usb_processing_interval_ms,
            rtsp_processing_interval_ms=rtsp_processing_interval_ms,
            camera_cooldown_seconds=camera_cooldown_seconds,
        )
        if self._storage_path is None or not self._storage_path.is_file():
            return default
        try:
            payload = json.loads(self._storage_path.read_text(encoding="utf-8-sig"))
            persisted_min_dwell = int(payload["min_dwell"])
            return self._validated(
                window=int(payload.get("window", max(window, persisted_min_dwell))),
                min_dwell=persisted_min_dwell,
                top_k=int(payload["top_k"]),
                detect_every_n=int(payload.get("detect_every_n", detect_every_n)),
                usb_processing_interval_ms=int(
                    payload.get("usb_processing_interval_ms", usb_processing_interval_ms)
                ),
                rtsp_processing_interval_ms=int(
                    payload.get("rtsp_processing_interval_ms", rtsp_processing_interval_ms)
                ),
                camera_cooldown_seconds=int(
                    payload.get("camera_cooldown_seconds", camera_cooldown_seconds)
                ),
            )
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return default

    def _persist(self, config: TemporalVotingConfiguration) -> None:
        if self._storage_path is None:
            return
        self._storage_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._storage_path.with_suffix(f"{self._storage_path.suffix}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "window": config.window,
                    "min_dwell": config.min_dwell,
                    "top_k": config.top_k,
                    "detect_every_n": config.detect_every_n,
                    "usb_processing_interval_ms": config.usb_processing_interval_ms,
                    "rtsp_processing_interval_ms": config.rtsp_processing_interval_ms,
                    "camera_cooldown_seconds": config.camera_cooldown_seconds,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(self._storage_path)


@lru_cache(maxsize=1)
def get_runtime_configuration() -> RuntimeConfiguration:
    settings = get_settings()
    return RuntimeConfiguration(
        window=settings.temporal_window,
        min_dwell=settings.min_track_dwell,
        top_k=settings.temporal_top_k,
        detect_every_n=settings.detect_every_n_frames,
        usb_processing_interval_ms=settings.usb_processing_interval_ms,
        rtsp_processing_interval_ms=settings.rtsp_processing_interval_ms,
        camera_cooldown_seconds=int(settings.plate_cooldown_seconds),
        storage_path=settings.app_root / "config" / "runtime_configuration.json",
    )
