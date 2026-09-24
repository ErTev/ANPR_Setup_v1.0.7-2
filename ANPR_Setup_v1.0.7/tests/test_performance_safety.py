from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from anpr.api.routes import detection_logs, usb_cameras
from anpr.api.routes.infer import infer_endpoint
from anpr.pipeline import Pipeline


class _SlowDetector:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def detect(self, _image: np.ndarray) -> list[object]:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.04)
        with self._lock:
            self.active -= 1
        return []


class _EmptyReader:
    def read(self, _crop: np.ndarray) -> None:
        return None

    def read_batch(self, crops: list[np.ndarray]) -> list[None]:
        return [None] * len(crops)


class _Upload:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def read(self) -> bytes:
        return self._data


async def _one_frame() -> object:
    yield np.zeros((32, 64, 3), dtype=np.uint8)


class PerformanceSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_lock_serializes_pipeline_model_access(self) -> None:
        detector = _SlowDetector()
        reader = _EmptyReader()
        lock = asyncio.Lock()
        pipelines = [
            Pipeline(detector, reader, detect_every_n=1, inference_lock=lock),
            Pipeline(detector, reader, detect_every_n=1, inference_lock=lock),
        ]

        async def consume(pipeline: Pipeline) -> None:
            async for _event in pipeline.process(_one_frame()):
                pass

        await asyncio.gather(*(consume(pipeline) for pipeline in pipelines))
        assert detector.max_active == 1

    async def test_http_inference_cpu_work_does_not_block_event_loop(self) -> None:
        detector = _SlowDetector()
        reader = _EmptyReader()
        ok, encoded = cv2.imencode(".jpg", np.zeros((64, 128, 3), dtype=np.uint8))
        assert ok

        task = asyncio.create_task(
            infer_endpoint(
                file=_Upload(encoded.tobytes()),  # type: ignore[arg-type]
                settings=SimpleNamespace(max_upload_mb=10),  # type: ignore[arg-type]
                detector=detector,  # type: ignore[arg-type]
                reader=reader,  # type: ignore[arg-type]
                inference_lock=asyncio.Lock(),
            )
        )
        started = time.perf_counter()
        await asyncio.sleep(0.005)
        event_loop_delay = time.perf_counter() - started
        await task

        assert event_loop_delay < 0.03


class DatabaseAndShutdownTests(unittest.TestCase):
    def test_relative_detection_database_uses_application_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            old_url = os.environ.get("ANPR_DATABASE_URL")
            old_root = os.environ.get("ANPR_APP_ROOT")
            os.environ["ANPR_DATABASE_URL"] = "sqlite+aiosqlite:///./data/anpr.db"
            os.environ["ANPR_APP_ROOT"] = temp_dir
            detection_logs.get_database_path.cache_clear()
            try:
                expected = (Path(temp_dir) / "data" / "anpr.db").resolve()
                assert detection_logs.get_database_path() == expected
                assert expected.parent.is_dir()
            finally:
                detection_logs.get_database_path.cache_clear()
                if old_url is None:
                    os.environ.pop("ANPR_DATABASE_URL", None)
                else:
                    os.environ["ANPR_DATABASE_URL"] = old_url
                if old_root is None:
                    os.environ.pop("ANPR_APP_ROOT", None)
                else:
                    os.environ["ANPR_APP_ROOT"] = old_root

    def test_detection_log_schema_check_is_cached(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "anpr.db"
            old_url = os.environ.get("ANPR_DATABASE_URL")
            os.environ["ANPR_DATABASE_URL"] = f"sqlite+aiosqlite:///{database.as_posix()}"
            detection_logs.get_database_path.cache_clear()
            detection_logs._TABLE_READY = False
            original_connect = detection_logs.connect_db
            try:
                with patch.object(
                    detection_logs,
                    "connect_db",
                    wraps=original_connect,
                ) as mocked_connect:
                    detection_logs.ensure_table()
                    detection_logs.ensure_table()
                    assert mocked_connect.call_count == 1

                connection = sqlite3.connect(database)
                try:
                    table = connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='detection_logs'"
                    ).fetchone()
                finally:
                    connection.close()
                assert table == ("detection_logs",)
            finally:
                detection_logs._TABLE_READY = False
                detection_logs.get_database_path.cache_clear()
                if old_url is None:
                    os.environ.pop("ANPR_DATABASE_URL", None)
                else:
                    os.environ["ANPR_DATABASE_URL"] = old_url

    def test_usb_shutdown_releases_every_registered_hub(self) -> None:
        joined: list[float] = []

        class FakeHub:
            def __init__(self) -> None:
                self.stopped = False
                self._thread: object | None = None

            def stop(self, wait: bool = False) -> None:
                self.stopped = True

        hubs = [FakeHub(), FakeHub()]

        class FakeThread:
            def is_alive(self) -> bool:
                return True

            def join(self, timeout: float) -> None:
                assert all(hub.stopped for hub in hubs)
                joined.append(timeout)

        for hub in hubs:
            hub._thread = FakeThread()
        with usb_cameras._HUBS_LOCK:
            original = dict(usb_cameras._HUBS)
            usb_cameras._HUBS.clear()
            usb_cameras._HUBS.update({"usb_0": hubs[0], "usb_1": hubs[1]})  # type: ignore[dict-item]
        try:
            usb_cameras.stop_all_usb_camera_hubs()
            assert all(hub.stopped for hub in hubs)
            assert len(joined) == len(hubs)
            assert all(0 < timeout <= 10.0 for timeout in joined)
            assert not usb_cameras._HUBS
        finally:
            with usb_cameras._HUBS_LOCK:
                usb_cameras._HUBS.clear()
                usb_cameras._HUBS.update(original)


if __name__ == "__main__":
    unittest.main()
