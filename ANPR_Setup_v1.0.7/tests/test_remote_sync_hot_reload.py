from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from anpr.api.routes import detection_logs
from anpr.config import Settings, get_settings


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class RemoteSyncHotReloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.app_root = Path(self._temp_dir.name)
        self.env_path = self.app_root / ".env"
        self.database_path = self.app_root / "anpr.db"
        self._old_environment = {
            name: os.environ.get(name)
            for name in (
                "ANPR_APP_ROOT",
                "ANPR_DATABASE_URL",
                "ANPR_PLATE_HMAC_PEPPER",
                "ANPR_REMOTE_SYNC_URL",
                "ANPR_REMOTE_SYNC_TOKEN",
            )
        }
        os.environ["ANPR_APP_ROOT"] = str(self.app_root)
        os.environ["ANPR_DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{self.database_path.as_posix()}"
        )
        os.environ["ANPR_PLATE_HMAC_PEPPER"] = "a" * 64
        os.environ["ANPR_REMOTE_SYNC_URL"] = ""
        os.environ["ANPR_REMOTE_SYNC_TOKEN"] = ""

        self._write_runtime_env()
        detection_logs.get_database_path.cache_clear()
        get_settings.cache_clear()
        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()
        detection_logs.reset_cooldown_state()

    def tearDown(self) -> None:
        detection_logs._TABLE_READY = False
        detection_logs.get_database_path.cache_clear()
        get_settings.cache_clear()
        for name, old_value in self._old_environment.items():
            if old_value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old_value
        self._temp_dir.cleanup()

    def _base_settings(
        self,
        *,
        url: str = "https://base.example/events",
        token: str = "base-token",
    ) -> Settings:
        return Settings(
            _env_file=None,
            database_url=f"sqlite+aiosqlite:///{self.database_path.as_posix()}",
            plate_hmac_pepper=SecretStr("a" * 64),
            plate_cooldown_seconds=45,
            remote_sync_url=url,
            remote_sync_token=SecretStr(token),
            remote_sync_timeout_seconds=1,
            remote_sync_batch_size=10,
            remote_sync_poll_seconds=0.5,
            remote_sync_max_backoff_seconds=5,
            remote_sync_lease_seconds=10,
            remote_sync_verify_tls=True,
        )

    def _write_runtime_env(self, *, url: str = "", token: str = "") -> None:
        self.env_path.write_text(
            "\n".join(
                (
                    "# Runtime remote sync settings",
                    f"ANPR_REMOTE_SYNC_URL={url}",
                    f"ANPR_REMOTE_SYNC_TOKEN={token}",
                    "",
                )
            ),
            encoding="utf-8",
        )

    def _outbox_state(self, event_id: str) -> str:
        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                "SELECT state FROM detection_sync_outbox WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        finally:
            connection.close()
        assert row is not None
        return str(row[0])

    async def _wait_until(self, predicate: object, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if callable(predicate) and predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("Timed out waiting for runtime sync state change")

    async def _stop_task(self, task: asyncio.Task[None]) -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def test_loader_treats_explicit_blank_values_as_local_only(self) -> None:
        base = self._base_settings()

        runtime = detection_logs.load_runtime_sync_settings(base, self.env_path)

        assert runtime.remote_sync_url == ""
        assert runtime.remote_sync_token.get_secret_value() == ""
        assert runtime.remote_sync_batch_size == base.remote_sync_batch_size
        assert runtime.database_url == base.database_url

    def test_loader_reads_url_and_token_after_file_is_edited(self) -> None:
        base = self._base_settings(url="", token="")
        secret = "runtime-secret-that-must-not-leak"

        self._write_runtime_env(
            url="https://receiver.example/api/detections",
            token=secret,
        )
        runtime = detection_logs.load_runtime_sync_settings(base, self.env_path)

        assert runtime.remote_sync_url == "https://receiver.example/api/detections"
        assert runtime.remote_sync_token.get_secret_value() == secret
        assert secret not in repr(runtime)

    async def test_blank_url_never_starts_a_remote_worker(self) -> None:
        started = 0

        async def forbidden_worker(_settings: Settings) -> None:
            nonlocal started
            started += 1
            raise AssertionError("A blank URL must remain local-only")

        with patch.object(detection_logs, "remote_sync_worker", forbidden_worker):
            supervisor = asyncio.create_task(
                detection_logs.remote_sync_supervisor(
                    self._base_settings(),
                    env_path=self.env_path,
                    refresh_seconds=0.01,
                )
            )
            try:
                await asyncio.sleep(0.08)
                assert started == 0
                assert not supervisor.done()
            finally:
                await self._stop_task(supervisor)

    async def test_adding_and_clearing_url_starts_then_cancels_worker(self) -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()
        seen_urls: list[str] = []
        seen_tokens: list[str] = []

        async def observed_worker(settings: Settings) -> None:
            seen_urls.append(str(settings.remote_sync_url))
            seen_tokens.append(settings.remote_sync_token.get_secret_value())
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(detection_logs, "remote_sync_worker", observed_worker):
            supervisor = asyncio.create_task(
                detection_logs.remote_sync_supervisor(
                    self._base_settings(),
                    env_path=self.env_path,
                    refresh_seconds=0.01,
                )
            )
            try:
                await asyncio.sleep(0.05)
                assert not started.is_set()

                self._write_runtime_env(
                    url="https://receiver.example/api/detections",
                    token="new-runtime-token",
                )
                await asyncio.wait_for(started.wait(), timeout=2)
                assert seen_urls == ["https://receiver.example/api/detections"]
                assert seen_tokens == ["new-runtime-token"]

                self._write_runtime_env()
                await asyncio.wait_for(cancelled.wait(), timeout=2)
            finally:
                await self._stop_task(supervisor)

    async def test_enabling_url_drains_existing_local_backlog(self) -> None:
        event_id = str(uuid.uuid4())
        result = detection_logs.create_detection_log(
            detection_logs.DetectionLogCreate(
                event_id=event_id,
                camera_id="camera-hot-reload",
                camera_name="Hot Reload Kamera",
                plate_text="34 HOT 045",
            )
        )
        assert result["outcome"] == "created"
        assert self._outbox_state(event_id) == "pending"

        received: list[dict[str, object]] = []
        drained = asyncio.Event()

        def receive(request: httpx.Request) -> httpx.Response:
            received.append(json.loads(request.content))
            return httpx.Response(201)

        async def injected_worker(settings: Settings) -> None:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(receive)
            ) as client:
                await detection_logs.sync_pending_once(settings, client=client)
            drained.set()
            await asyncio.Event().wait()

        with patch.object(detection_logs, "remote_sync_worker", injected_worker):
            supervisor = asyncio.create_task(
                detection_logs.remote_sync_supervisor(
                    self._base_settings(url="", token=""),
                    env_path=self.env_path,
                    refresh_seconds=0.01,
                )
            )
            try:
                await asyncio.sleep(0.05)
                assert self._outbox_state(event_id) == "pending"
                assert received == []

                self._write_runtime_env(
                    url="https://receiver.example/api/detections",
                    token="sync-token",
                )
                await asyncio.wait_for(drained.wait(), timeout=2)
                await self._wait_until(
                    lambda: self._outbox_state(event_id) == "synced"
                )
            finally:
                await self._stop_task(supervisor)

        assert [item["event_id"] for item in received] == [event_id]

    def test_sync_status_uses_live_file_without_exposing_token(self) -> None:
        secret = "status-secret-must-not-appear"

        # Prime the process-wide Settings cache while the URL is blank. The
        # route must still observe subsequent .env edits without a restart.
        first = detection_logs.get_sync_status()
        assert not first["remote_enabled"]

        self._write_runtime_env(
            url="https://receiver.example/api/detections",
            token=secret,
        )
        enabled = detection_logs.get_sync_status()
        assert enabled["remote_enabled"]
        assert "token" not in enabled
        assert secret not in json.dumps(enabled)

        self._write_runtime_env()
        disabled = detection_logs.get_sync_status()
        assert not disabled["remote_enabled"]

    async def test_runtime_token_is_not_written_to_logs(self) -> None:
        secret = "log-secret-must-not-appear"
        started = asyncio.Event()
        handler = _LogCapture()
        detection_logs._LOG.addHandler(handler)

        async def idle_worker(_settings: Settings) -> None:
            started.set()
            await asyncio.Event().wait()

        try:
            with patch.object(detection_logs, "remote_sync_worker", idle_worker):
                supervisor = asyncio.create_task(
                    detection_logs.remote_sync_supervisor(
                        self._base_settings(url="", token=""),
                        env_path=self.env_path,
                        refresh_seconds=0.01,
                    )
                )
                try:
                    self._write_runtime_env(
                        url="https://receiver.example/api/detections",
                        token=secret,
                    )
                    await asyncio.wait_for(started.wait(), timeout=2)
                    self._write_runtime_env()
                    await asyncio.sleep(0.05)
                finally:
                    await self._stop_task(supervisor)
        finally:
            detection_logs._LOG.removeHandler(handler)

        assert secret not in "\n".join(handler.messages)


if __name__ == "__main__":
    unittest.main()
