from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from anpr.api.routes import detection_logs
from anpr.config import Settings, get_settings


class RemoteSyncReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.app_root = Path(self._temp_dir.name)
        self.database_path = self.app_root / "anpr.db"
        self.env_path = self.app_root / ".env"
        self._old_environment = {
            name: os.environ.get(name)
            for name in (
                "ANPR_APP_ROOT",
                "ANPR_DATABASE_URL",
                "ANPR_PLATE_COOLDOWN_SECONDS",
                "ANPR_PLATE_HMAC_PEPPER",
                "ANPR_REMOTE_SYNC_URL",
                "ANPR_REMOTE_SYNC_TOKEN",
            )
        }
        os.environ["ANPR_APP_ROOT"] = str(self.app_root)
        os.environ["ANPR_DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{self.database_path.as_posix()}"
        )
        os.environ["ANPR_PLATE_COOLDOWN_SECONDS"] = "0"
        os.environ["ANPR_PLATE_HMAC_PEPPER"] = "a" * 64
        os.environ["ANPR_REMOTE_SYNC_URL"] = ""
        os.environ["ANPR_REMOTE_SYNC_TOKEN"] = ""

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

    def _settings(
        self,
        *,
        url: str = "https://base.example/events",
        token: str = "base-token",
        batch_size: int = 10,
    ) -> Settings:
        return Settings(
            _env_file=None,
            database_url=f"sqlite+aiosqlite:///{self.database_path.as_posix()}",
            plate_hmac_pepper=SecretStr("a" * 64),
            plate_cooldown_seconds=0,
            remote_sync_url=url,
            remote_sync_token=SecretStr(token),
            remote_sync_timeout_seconds=1,
            remote_sync_batch_size=batch_size,
            remote_sync_poll_seconds=0.5,
            remote_sync_max_backoff_seconds=300,
            remote_sync_lease_seconds=60,
            remote_sync_verify_tls=True,
        )

    @staticmethod
    def _secret(value: object) -> str:
        getter = getattr(value, "get_secret_value", None)
        return str(getter()) if callable(getter) else str(value or "")

    def _write_env(self, *, url: str, token: str) -> None:
        self.env_path.write_text(
            f"ANPR_REMOTE_SYNC_URL={url}\nANPR_REMOTE_SYNC_TOKEN={token}\n",
            encoding="utf-8",
        )

    def _create_event(self) -> str:
        event_id = str(uuid.uuid4())
        plate_digits = f"{int(event_id[-4:], 16) % 10_000:04d}"
        result = detection_logs.create_detection_log(
            detection_logs.DetectionLogCreate(
                event_id=event_id,
                camera_id="reliability-camera",
                camera_name="Reliability Camera",
                plate_text=f"34 TST {plate_digits}",
            )
        )
        assert result["outcome"] == "created"
        return event_id

    def _outbox_row(self, event_id: str) -> sqlite3.Row:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute(
                "SELECT * FROM detection_sync_outbox WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        finally:
            connection.close()
        assert row is not None
        return row

    async def _wait_until(self, predicate: object, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if callable(predicate) and predicate():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("Condition was not met before timeout")

    @staticmethod
    async def _stop_task(task: asyncio.Task[object]) -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def test_missing_runtime_env_fails_closed_instead_of_using_process_values(self) -> None:
        missing_path = self.app_root / "does-not-exist.env"

        loaded = detection_logs.load_runtime_sync_settings(
            self._settings(),
            env_path=missing_path,
        )

        assert str(loaded.remote_sync_url) == ""
        assert self._secret(loaded.remote_sync_token) == ""

    def test_invalid_utf8_runtime_env_fails_closed_without_raising(self) -> None:
        self.env_path.write_bytes(
            b"ANPR_REMOTE_SYNC_URL=https://file.example/events\n"
            b"ANPR_REMOTE_SYNC_TOKEN=valid-prefix-\xff\n"
        )

        loaded = detection_logs.load_runtime_sync_settings(
            self._settings(),
            env_path=self.env_path,
        )

        assert str(loaded.remote_sync_url) == ""
        assert self._secret(loaded.remote_sync_token) == ""

    def test_missing_runtime_keys_never_fall_back_to_process_values(self) -> None:
        cases = (
            ("ANPR_LOG_LEVEL=DEBUG\n", "", ""),
            (
                "ANPR_REMOTE_SYNC_URL=https://file.example/events\n",
                "https://file.example/events",
                "",
            ),
            ("ANPR_REMOTE_SYNC_TOKEN=file-token\n", "", "file-token"),
        )

        for contents, expected_url, expected_token in cases:
            with self.subTest(contents=contents):
                self.env_path.write_text(contents, encoding="utf-8")
                loaded = detection_logs.load_runtime_sync_settings(
                    self._settings(),
                    env_path=self.env_path,
                )
                assert str(loaded.remote_sync_url) == expected_url
                assert self._secret(loaded.remote_sync_token) == expected_token

    async def test_signature_change_resets_pending_retry_backoff(self) -> None:
        event_id = self._create_event()
        self._write_env(url="https://first.example/events", token="first-token")
        first_worker_started = asyncio.Event()
        changed_worker_started = asyncio.Event()
        starts = 0

        async def idle_worker(_settings: Settings) -> None:
            nonlocal starts
            starts += 1
            if starts == 1:
                first_worker_started.set()
            else:
                changed_worker_started.set()
            await asyncio.Event().wait()

        with patch.object(detection_logs, "remote_sync_worker", idle_worker):
            supervisor = asyncio.create_task(
                detection_logs.remote_sync_supervisor(
                    self._settings(),
                    env_path=self.env_path,
                    refresh_seconds=0.01,
                )
            )
            try:
                await asyncio.wait_for(first_worker_started.wait(), timeout=3)
                future_retry_ms = int(time.time() * 1000) + 3_600_000
                with detection_logs.connect_db() as connection:
                    connection.execute(
                        """
                        UPDATE detection_sync_outbox
                        SET state = 'pending', attempt_count = 7,
                            next_attempt_at_ms = ?, last_error = 'old target failed'
                        WHERE event_id = ?
                        """,
                        (future_retry_ms, event_id),
                    )

                self._write_env(
                    url="https://second.example/events",
                    token="second-token",
                )
                await asyncio.wait_for(changed_worker_started.wait(), timeout=3)
                await self._wait_until(
                    lambda: int(self._outbox_row(event_id)["next_attempt_at_ms"])
                    <= int(time.time() * 1000)
                )
            finally:
                await self._stop_task(supervisor)

        row = self._outbox_row(event_id)
        assert row["state"] == "pending"
        assert row["lock_token"] is None
        assert row["locked_until_ms"] is None

    async def test_worker_cancelled_during_threaded_claim_releases_rows_immediately(self) -> None:
        event_id = self._create_event()
        claim_entered = threading.Event()
        allow_claim = threading.Event()
        claim_finished = threading.Event()
        original_claim = detection_logs._claim_due_outbox_rows

        def delayed_claim(batch_size: int, lease_seconds: int):
            claim_entered.set()
            if not allow_claim.wait(timeout=5):
                raise TimeoutError("test did not release delayed claim")
            try:
                return original_claim(batch_size, lease_seconds)
            finally:
                claim_finished.set()

        with patch.object(
            detection_logs,
            "_claim_due_outbox_rows",
            side_effect=delayed_claim,
        ):
            worker = asyncio.create_task(detection_logs.remote_sync_worker(self._settings()))
            entered = await asyncio.wait_for(
                asyncio.to_thread(claim_entered.wait, 3),
                timeout=4,
            )
            assert entered
            worker.cancel()
            allow_claim.set()
            try:
                await worker
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("Cancelled worker did not propagate cancellation")
            finished = await asyncio.wait_for(
                asyncio.to_thread(claim_finished.wait, 3),
                timeout=4,
            )
            assert finished

        row = self._outbox_row(event_id)
        assert row["state"] == "pending"
        assert row["lock_token"] is None
        assert row["locked_until_ms"] is None

    async def test_owned_http_client_ignores_proxy_environment(self) -> None:
        self._create_event()
        constructor_kwargs: list[dict[str, object]] = []

        class RecordingClient:
            def __init__(self, **kwargs: object) -> None:
                constructor_kwargs.append(kwargs)

            async def post(self, *_args: object, **_kwargs: object) -> httpx.Response:
                return httpx.Response(204)

            async def aclose(self) -> None:
                return None

        with patch.object(detection_logs.httpx, "AsyncClient", RecordingClient):
            result = await detection_logs.sync_pending_once(self._settings())

        assert result["synced"] == 1
        assert len(constructor_kwargs) == 1
        assert constructor_kwargs[0].get("trust_env") is False

    async def test_worker_http_client_ignores_proxy_environment(self) -> None:
        constructor_kwargs: list[dict[str, object]] = []
        iteration_started = asyncio.Event()

        class RecordingClient:
            def __init__(self, **kwargs: object) -> None:
                constructor_kwargs.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

        async def one_iteration(_settings: Settings, client: object = None):
            del client
            iteration_started.set()
            await asyncio.Event().wait()

        with (
            patch.object(detection_logs.httpx, "AsyncClient", RecordingClient),
            patch.object(detection_logs, "sync_pending_once", one_iteration),
        ):
            worker = asyncio.create_task(detection_logs.remote_sync_worker(self._settings()))
            try:
                await asyncio.wait_for(iteration_started.wait(), timeout=3)
            finally:
                await self._stop_task(worker)

        assert len(constructor_kwargs) == 1
        assert constructor_kwargs[0].get("trust_env") is False

    async def test_database_error_does_not_leak_url_query_or_token(self) -> None:
        event_id = self._create_event()
        url = "https://receiver.example/private/events?api_key=query-secret"
        token = "bearer-token-secret"

        class LeakingFailureClient:
            async def post(
                self,
                remote_url: str,
                *,
                json: object,
                headers: dict[str, str],
            ) -> httpx.Response:
                del json
                raise httpx.ConnectError(
                    f"cannot POST {remote_url}; authorization={headers.get('Authorization')}",
                    request=httpx.Request("POST", remote_url),
                )

        result = await detection_logs.sync_pending_once(
            self._settings(url=url, token=token),
            client=LeakingFailureClient(),
        )

        assert result["failed"] == 1
        row = self._outbox_row(event_id)
        error = str(row["last_error"] or "")
        assert error
        for sensitive_value in (
            url,
            "receiver.example",
            "query-secret",
            token,
        ):
            with self.subTest(sensitive_value=sensitive_value):
                assert sensitive_value not in error


if __name__ == "__main__":
    unittest.main()
