from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect

from anpr.api.app import create_app
from anpr.api.routes import detection_logs, health, system_control
from anpr.api.window_lifecycle import (
    WINDOW_COOKIE_NAME,
    WindowLifecycleManager,
    clear_window_lifecycle,
    configure_window_lifecycle,
    get_window_lifecycle,
)
from anpr.cli import _is_loopback_bind_host
from anpr.config import get_settings

_TOKEN = "ab" * 32


def _lifecycle_value_error(
    token: str,
    launch_id: str,
    callback: Callable[[], None],
) -> str:
    try:
        WindowLifecycleManager(token, launch_id, callback)
    except ValueError as exc:
        return str(exc)
    raise AssertionError("Invalid lifecycle credentials were accepted")


class WindowLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await self._clear_global_manager()

    async def asyncTearDown(self) -> None:
        await self._clear_global_manager()

    @staticmethod
    async def _clear_global_manager() -> None:
        manager = get_window_lifecycle()
        if manager is not None:
            await manager.stop()
            clear_window_lifecycle(manager)

    @staticmethod
    def _manager(callback: Callable[[], None]) -> WindowLifecycleManager:
        return WindowLifecycleManager(_TOKEN, str(uuid4()), callback)

    def test_window_lifecycle_requires_256_bit_hex_token_and_uuid_launch_id(self) -> None:
        def callback() -> None:
            pass

        invalid_tokens = ("a" * 63, "a" * 65, "g" * 64)
        for token in invalid_tokens:
            with self.subTest(token_length=len(token)):
                message = _lifecycle_value_error(token, str(uuid4()), callback)
                assert "256-bit hexadecimal" in message

        message = _lifecycle_value_error(_TOKEN, "not-a-launch-id", callback)
        assert "UUID" in message

        launch_id = uuid4()
        manager = WindowLifecycleManager(_TOKEN.upper(), str(launch_id).upper(), callback)

        assert manager.launch_id == str(launch_id)
        assert manager.accepts_token(_TOKEN.upper())
        assert not manager.accepts_token(None)
        assert not manager.accepts_token(_TOKEN)

    async def test_startup_grace_requests_shutdown_when_no_window_connects(self) -> None:
        shutdown_requested = asyncio.Event()
        manager = self._manager(shutdown_requested.set)
        manager._startup_grace_seconds = 0.01

        manager.start()
        try:
            await asyncio.wait_for(shutdown_requested.wait(), timeout=0.5)
            assert manager.shutdown_requested
            assert manager.active_windows == 0
        finally:
            await manager.stop()

    async def test_multiple_windows_and_reconnect_grace_delay_shutdown(self) -> None:
        shutdown_requested = asyncio.Event()
        manager = self._manager(shutdown_requested.set)
        manager._disconnect_grace_seconds = 0.01

        try:
            manager.register_window()
            manager.register_window()
            assert manager.active_windows == 2

            manager.unregister_window()
            await asyncio.sleep(0.02)
            assert manager.active_windows == 1
            assert not shutdown_requested.is_set()

            manager.unregister_window()
            assert manager.active_windows == 0
            manager.register_window()
            await asyncio.sleep(0.02)
            assert manager.active_windows == 1
            assert not shutdown_requested.is_set()

            manager.unregister_window()
            await asyncio.wait_for(shutdown_requested.wait(), timeout=0.5)
            assert manager.active_windows == 0
        finally:
            await manager.stop()

    def test_shutdown_callback_is_idempotent(self) -> None:
        calls: list[str] = []
        manager = self._manager(lambda: calls.append("shutdown"))

        manager.request_shutdown()
        manager.request_shutdown()
        manager.request_shutdown()
        manager.register_window()

        assert calls == ["shutdown"]
        assert manager.shutdown_requested
        assert manager.active_windows == 0

    async def test_stop_cancels_and_clears_lifecycle_tasks(self) -> None:
        calls: list[str] = []
        manager = self._manager(lambda: calls.append("shutdown"))
        manager._startup_grace_seconds = 60
        manager._disconnect_grace_seconds = 60

        manager.start()
        manager.register_window()
        manager.unregister_window()
        await asyncio.sleep(0)
        tasks = list(manager._tasks)

        assert len(tasks) == 2
        assert all(not task.done() for task in tasks)

        await manager.stop()

        assert not manager._tasks
        assert all(task.cancelled() for task in tasks)
        assert calls == []

    def test_system_control_loopback_helper(self) -> None:
        cases = (
            ("127.0.0.1", True),
            ("127.99.1.4", True),
            ("::1", True),
            ("::1%12", True),
            ("localhost", False),
            ("0.0.0.0", False),
            ("192.0.2.10", False),
            (None, False),
        )
        for host, expected in cases:
            with self.subTest(host=host):
                assert system_control._is_loopback_host(host) is expected

    def test_window_server_bind_host_must_be_loopback(self) -> None:
        cases = (
            ("localhost", True),
            ("LOCALHOST", True),
            ("127.0.0.1", True),
            ("::1", True),
            ("0.0.0.0", False),
            ("anpr.example", False),
        )
        for host, expected in cases:
            with self.subTest(host=host):
                assert _is_loopback_bind_host(host) is expected

    def test_same_origin_helper(self) -> None:
        cases = (
            ("http://127.0.0.1:8000", "127.0.0.1:8000", True),
            ("https://localhost:8443/", "localhost:8443", True),
            ("http://localhost:8000", "127.0.0.1:8000", False),
            ("https://evil.example", "127.0.0.1:8000", False),
            ("", "127.0.0.1:8000", False),
            ("http://127.0.0.1:8000", "", False),
        )
        for origin, host, expected in cases:
            with self.subTest(origin=origin, host=host):
                websocket = SimpleNamespace(
                    headers=Headers({"origin": origin, "host": host})
                )
                assert system_control._is_same_origin(websocket) is expected

    async def test_window_presence_accepts_only_authenticated_same_origin_socket(
        self,
    ) -> None:
        manager = configure_window_lifecycle(_TOKEN, str(uuid4()), lambda: None)
        manager._disconnect_grace_seconds = 60

        class FakeWebSocket:
            def __init__(self, *, token: str, origin: str) -> None:
                self.client = SimpleNamespace(host="127.0.0.1")
                self.cookies = {WINDOW_COOKIE_NAME: token}
                self.headers = Headers(
                    {"host": "127.0.0.1:8000", "origin": origin}
                )
                self.accepted = False
                self.close_code: int | None = None

            async def accept(self) -> None:
                self.accepted = True

            async def close(self, code: int) -> None:
                self.close_code = code

            async def receive_text(self) -> str:
                raise WebSocketDisconnect(code=1000)

        accepted = FakeWebSocket(
            token=_TOKEN,
            origin="http://127.0.0.1:8000",
        )
        await system_control.window_presence(accepted)  # type: ignore[arg-type]
        assert accepted.accepted
        assert accepted.close_code is None
        assert manager.active_windows == 0
        assert manager._ever_connected

        rejected = FakeWebSocket(
            token=_TOKEN,
            origin="https://evil.example",
        )
        await system_control.window_presence(rejected)  # type: ignore[arg-type]
        assert not rejected.accepted
        assert rejected.close_code == 1008

    async def test_shutdown_endpoint_rejects_bad_or_remote_requests(self) -> None:
        calls: list[str] = []
        manager = configure_window_lifecycle(
            _TOKEN,
            str(uuid4()),
            lambda: calls.append("shutdown"),
        )
        app = FastAPI()
        app.include_router(system_control.router)

        loopback_transport = httpx.ASGITransport(
            app=app,
            client=("127.0.0.1", 43100),
        )
        async with httpx.AsyncClient(
            transport=loopback_transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            missing = await client.post("/api/v1/system/shutdown")
            wrong = await client.post(
                "/api/v1/system/shutdown",
                headers={"X-ANPR-Shutdown-Token": "wrong-token"},
            )

        remote_transport = httpx.ASGITransport(
            app=app,
            client=("192.0.2.10", 43100),
        )
        async with httpx.AsyncClient(
            transport=remote_transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            remote = await client.post(
                "/api/v1/system/shutdown",
                headers={"X-ANPR-Shutdown-Token": _TOKEN},
            )

        assert missing.status_code == 403
        assert wrong.status_code == 403
        assert remote.status_code == 403
        assert calls == []
        assert not manager.shutdown_requested

    async def test_shutdown_endpoint_accepts_token_and_remains_idempotent(self) -> None:
        calls: list[str] = []
        manager = configure_window_lifecycle(
            _TOKEN,
            str(uuid4()),
            lambda: calls.append("shutdown"),
        )
        app = FastAPI()
        app.include_router(system_control.router)
        transport = httpx.ASGITransport(app=app, client=("::1", 43100))

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://[::1]:8000",
        ) as client:
            first = await client.post(
                "/api/v1/system/shutdown",
                headers={"X-ANPR-Shutdown-Token": _TOKEN},
            )
            second = await client.post(
                "/api/v1/system/shutdown",
                headers={"X-ANPR-Shutdown-Token": _TOKEN},
            )

        assert first.status_code == 202
        assert first.json() == {"status": "shutting_down"}
        assert second.status_code == 202
        assert calls == ["shutdown"]
        assert manager.shutdown_requested

    async def test_health_reports_exact_instance_and_active_window_count(self) -> None:
        launch_id = str(uuid4())
        manager = configure_window_lifecycle(_TOKEN, launch_id, lambda: None)
        manager.register_window()
        manager.register_window()
        app = FastAPI()
        app.include_router(health.router)
        transport = httpx.ASGITransport(
            app=app,
            client=("127.0.0.1", 43100),
        )

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            response = await client.get("/health")
            manager.request_shutdown()
            shutting_down_response = await client.get("/health")

        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "version": "1.0.7",
            "service": "anpr",
            "window_bound": True,
            "instance_id": launch_id,
            "active_windows": 2,
            "shutting_down": False,
        }
        assert shutting_down_response.json()["shutting_down"] is True

    async def test_dashboard_cookie_is_http_only_and_secret_stays_out_of_html(self) -> None:
        manager = configure_window_lifecycle(_TOKEN, str(uuid4()), lambda: None)
        with patch.dict(os.environ, {"ANPR_PLATE_HMAC_PEPPER": "a" * 64}):
            get_settings.cache_clear()
            try:
                app = create_app()
            finally:
                get_settings.cache_clear()

        transport = httpx.ASGITransport(
            app=app,
            client=("127.0.0.1", 43100),
        )
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            response = await client.get("/")

        cookie = response.headers["set-cookie"]
        assert response.status_code == 200
        assert cookie.startswith(f"{WINDOW_COOKIE_NAME}={_TOKEN};")
        assert "httponly" in cookie.lower()
        assert "samesite=strict" in cookie.lower()
        assert "path=/api/v1/system" in cookie.lower()
        assert _TOKEN not in response.text
        assert manager.session_cookie_value() == _TOKEN


class ResetInterruptedSyncClaimsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self._temp_dir.name) / "window-lifecycle.db"
        self._old_database_url = os.environ.get("ANPR_DATABASE_URL")
        self._old_pepper = os.environ.get("ANPR_PLATE_HMAC_PEPPER")
        os.environ["ANPR_DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{self.database_path.as_posix()}"
        )
        os.environ["ANPR_PLATE_HMAC_PEPPER"] = "a" * 64
        detection_logs.get_database_path.cache_clear()
        get_settings.cache_clear()
        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()

    def tearDown(self) -> None:
        detection_logs._TABLE_READY = False
        detection_logs.get_database_path.cache_clear()
        get_settings.cache_clear()
        if self._old_database_url is None:
            os.environ.pop("ANPR_DATABASE_URL", None)
        else:
            os.environ["ANPR_DATABASE_URL"] = self._old_database_url
        if self._old_pepper is None:
            os.environ.pop("ANPR_PLATE_HMAC_PEPPER", None)
        else:
            os.environ["ANPR_PLATE_HMAC_PEPPER"] = self._old_pepper
        self._temp_dir.cleanup()

    def test_reset_interrupted_claims_requeues_and_unlocks_sending_row(self) -> None:
        event_id = str(uuid4())
        result = detection_logs.create_detection_log(
            detection_logs.DetectionLogCreate(
                event_id=event_id,
                camera_id="window-lifecycle-test-camera",
                camera_name="Window Lifecycle Test Camera",
                plate_text="34 TST 34",
            )
        )
        assert result["outcome"] == "created"

        with detection_logs.connect_db() as connection:
            connection.execute(
                """
                UPDATE detection_sync_outbox
                SET state = 'sending', next_attempt_at_ms = 987654321,
                    lock_token = 'interrupted-claim', locked_until_ms = 123456789,
                    attempt_count = 4
                WHERE event_id = ?
                """,
                (event_id,),
            )

        detection_logs.reset_interrupted_sync_claims()

        with detection_logs.connect_db() as connection:
            row = connection.execute(
                """
                SELECT state, next_attempt_at_ms, lock_token, locked_until_ms, attempt_count
                FROM detection_sync_outbox
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()

        assert self.database_path.exists()
        assert row is not None
        assert row["state"] == "pending"
        assert row["next_attempt_at_ms"] == 0
        assert row["lock_token"] is None
        assert row["locked_until_ms"] is None
        assert row["attempt_count"] == 4
