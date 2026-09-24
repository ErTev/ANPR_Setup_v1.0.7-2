from __future__ import annotations

import inspect
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import FastAPI

from anpr.api.routes import detection_logs
from anpr.config import get_settings


class _SecretToken(str):
    """Behaves like both a plain token and pydantic's ``SecretStr``."""

    def get_secret_value(self) -> str:
        return str(self)


def _as_dict(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump()
    raise AssertionError(f"Expected a dictionary response, got {type(value)!r}")


class DetectionSyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self._temp_dir.name) / "anpr.db"
        self._old_environment = {
            name: os.environ.get(name)
            for name in (
                "ANPR_DATABASE_URL",
                "ANPR_APP_ROOT",
                "ANPR_PLATE_COOLDOWN_SECONDS",
                "ANPR_PLATE_HMAC_PEPPER",
                "ANPR_REMOTE_SYNC_URL",
                "ANPR_REMOTE_SYNC_TOKEN",
            )
        }
        os.environ["ANPR_DATABASE_URL"] = (
            f"sqlite+aiosqlite:///{self.database_path.as_posix()}"
        )
        os.environ["ANPR_APP_ROOT"] = self._temp_dir.name
        os.environ["ANPR_PLATE_COOLDOWN_SECONDS"] = "45"
        os.environ["ANPR_PLATE_HMAC_PEPPER"] = "a" * 64
        os.environ["ANPR_REMOTE_SYNC_URL"] = ""
        os.environ["ANPR_REMOTE_SYNC_TOKEN"] = ""

        detection_logs.get_database_path.cache_clear()
        get_settings.cache_clear()
        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()
        reset_cooldown = getattr(detection_logs, "reset_cooldown_state", None)
        if callable(reset_cooldown):
            reset_cooldown()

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

    def _settings(self, *, url: str = "https://receiver.example/events") -> object:
        # Keep aliases for the two natural field spellings so this remains a
        # focused contract test instead of depending on a Settings constructor.
        return SimpleNamespace(
            plate_cooldown_seconds=45.0,
            remote_sync_url=url,
            remote_sync_token=_SecretToken("test-token"),
            remote_sync_timeout_seconds=2.0,
            remote_sync_batch_size=50,
            remote_sync_poll_seconds=0.01,
            remote_sync_max_backoff_seconds=300,
            remote_sync_backoff_max_seconds=300,
            remote_sync_lease_seconds=60,
            remote_sync_verify_tls=True,
        )

    def _payload(
        self,
        plate: str = "34 ABC 123",
        *,
        event_id: str | None = None,
        camera_id: str = "camera-entry",
        province: str | None = "İstanbul",
        raw_text: str | None = "34 ABC 123",
    ) -> object:
        data = {
            "event_id": event_id or str(uuid.uuid4()),
            "camera_id": camera_id,
            "camera_number": 1,
            "camera_name": "Giriş Kamerası",
            "plate_text": plate,
            "province": province,
            "confidence": 0.934,
            "confidence_text": "%93,4",
            "status": "PLAKA BULUNDU",
            "raw_text": raw_text,
            "source_type": "rtsp",
        }
        return detection_logs.DetectionLogCreate(**data)

    def _create(self, payload: object) -> dict[str, object]:
        function = detection_logs.create_detection_log
        parameters = inspect.signature(function).parameters
        kwargs: dict[str, object] = {}
        if "settings" in parameters:
            kwargs["settings"] = self._settings(url="")
        return _as_dict(function(payload, **kwargs))

    def _rows(self, query: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(query, params).fetchall()
        finally:
            connection.close()

    def _counts(self) -> tuple[int, int]:
        log_count = int(self._rows("SELECT COUNT(*) AS n FROM detection_logs")[0]["n"])
        outbox_count = int(
            self._rows("SELECT COUNT(*) AS n FROM detection_sync_outbox")[0]["n"]
        )
        return log_count, outbox_count

    def test_local_record_and_outbox_are_persisted_together(self) -> None:
        event_id = str(uuid.uuid4())
        result = self._create(self._payload(event_id=event_id))

        self.assertEqual(result["outcome"], "created")
        self.assertEqual(result["sync_status"], "pending")
        self.assertEqual(self._counts(), (1, 1))

        record = result["record"]
        self.assertIsInstance(record, dict)
        rows = self._rows(
            "SELECT event_id, detection_log_id, state, payload_json "
            "FROM detection_sync_outbox"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_id"], event_id)
        self.assertEqual(rows[0]["detection_log_id"], record["id"])
        self.assertEqual(rows[0]["state"], "pending")
        self.assertEqual(json.loads(rows[0]["payload_json"])["event_id"], event_id)

        # A process restart must not discard work waiting for the remote server.
        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()
        self.assertEqual(self._counts(), (1, 1))

    async def test_http_api_exposes_the_local_commit_contract(self) -> None:
        app = FastAPI()
        app.include_router(detection_logs.router)
        event_id = str(uuid.uuid4())

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://anpr.test",
        ) as client:
            response = await client.post(
                "/api/v1/detection-logs",
                json={
                    "event_id": event_id,
                    "camera_id": "camera-http",
                    "camera_name": "HTTP Kamera",
                    "plate_text": "07 API 007",
                },
            )
            recent_response = await client.get("/api/v1/detection-logs/recent?limit=1")

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["outcome"], "created")
        self.assertEqual(result["event_id"], event_id)
        self.assertEqual(result["record"]["plate_text"], "07 API 007")
        self.assertEqual(recent_response.status_code, 200)
        self.assertEqual(recent_response.json()[0]["event_id"], event_id)

    def test_same_event_id_is_an_idempotent_replay(self) -> None:
        event_id = str(uuid.uuid4())
        payload = self._payload(event_id=event_id)

        first = self._create(payload)
        replay = self._create(payload)

        self.assertEqual(first["outcome"], "created")
        self.assertEqual(replay["outcome"], "idempotent_replay")
        self.assertEqual(first["record"]["id"], replay["record"]["id"])
        self.assertEqual(self._counts(), (1, 1))

    def test_detection_and_outbox_insert_are_one_atomic_transaction(self) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                """
                CREATE TRIGGER reject_test_outbox_insert
                BEFORE INSERT ON detection_sync_outbox
                BEGIN
                    SELECT RAISE(ABORT, 'simulated outbox failure');
                END
                """
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaises(Exception):
            self._create(self._payload())

        self.assertEqual(self._counts(), (0, 0))

    def test_cooldown_suppresses_only_consecutive_same_plate(self) -> None:
        first_a = self._create(self._payload("34 ABC 123"))
        second_a = self._create(self._payload("34-abc-123"))

        self.assertEqual(first_a["outcome"], "created")
        self.assertEqual(second_a["outcome"], "cooldown_suppressed")
        self.assertGreater(int(second_a["retry_after_ms"]), 0)
        self.assertEqual(self._counts(), (1, 1))

        b = self._create(self._payload("06 XYZ 999"))
        third_a = self._create(self._payload("34 ABC 123"))

        self.assertEqual(b["outcome"], "created")
        self.assertEqual(third_a["outcome"], "created")
        self.assertEqual(self._counts(), (3, 3))

    def test_raw_invalid_ocr_text_is_ignored_without_database_write(self) -> None:
        ignored = self._create(
            self._payload("33 C? 123", province=None, raw_text="33 C? 123")
        )

        self.assertEqual(ignored["outcome"], "ignored_unreadable")
        self.assertIsNone(ignored["record"])
        self.assertEqual(ignored["sync_status"], "not_applicable")
        self.assertEqual(self._counts(), (0, 0))

    def test_two_cameras_have_independent_cooldowns(self) -> None:
        barrier = threading.Barrier(2)

        def submit(camera_id: str) -> dict[str, object]:
            barrier.wait(timeout=5)
            return self._create(self._payload("34 RAC 34", camera_id=camera_id))

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(submit, ("camera-entry", "camera-exit")))

        self.assertEqual(
            [str(result["outcome"]) for result in results].count("created"),
            2,
        )
        self.assertEqual(self._counts(), (2, 2))

    def test_cooldown_can_start_fresh_after_application_restart(self) -> None:
        first = self._create(self._payload("06 RST 06"))
        blocked = self._create(self._payload("06 RST 06"))

        detection_logs.reset_cooldown_state()
        after_restart = self._create(self._payload("06 RST 06"))

        self.assertEqual(first["outcome"], "created")
        self.assertEqual(blocked["outcome"], "cooldown_suppressed")
        self.assertEqual(after_restart["outcome"], "created")
        self.assertEqual(self._counts(), (2, 2))

    async def test_remote_success_sends_exact_payload_and_idempotency_headers(self) -> None:
        event_id = str(uuid.uuid4())
        created = self._create(
            self._payload(
                "34 UG 123",
                event_id=event_id,
                province="İstanbul",
                raw_text=None,
            )
        )
        captured: list[tuple[dict[str, object], httpx.Headers]] = []

        def handle(request: httpx.Request) -> httpx.Response:
            captured.append((json.loads(request.content), request.headers))
            return httpx.Response(201, json={"accepted": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await detection_logs.sync_pending_once(self._settings(), client=client)

        self.assertEqual(len(captured), 1)
        body, headers = captured[0]
        self.assertEqual(body["schema_version"], 1)
        self.assertEqual(body["event_id"], event_id)
        self.assertTrue(body["device_id"])
        self.assertEqual(body["local_detection_id"], created["record"]["id"])
        self.assertEqual(body["created_at"], created["record"]["created_at"])
        self.assertIsNotNone(datetime.fromisoformat(str(body["created_at"])).utcoffset())
        self.assertEqual(body["plate_text"], "34 UG 123")
        self.assertEqual(body["province"], "İstanbul")
        self.assertIsNone(body["raw_text"])
        self.assertEqual(headers["Idempotency-Key"], event_id)
        self.assertEqual(headers["Authorization"], "Bearer test-token")

        row = self._rows(
            "SELECT state, synced_at_ms, last_http_status "
            "FROM detection_sync_outbox WHERE event_id = ?",
            (event_id,),
        )[0]
        self.assertEqual(row["state"], "synced")
        self.assertIsNotNone(row["synced_at_ms"])
        self.assertEqual(row["last_http_status"], 201)

    async def test_remote_failure_leaves_local_record_pending_for_retry(self) -> None:
        event_id = str(uuid.uuid4())
        self._create(self._payload(event_id=event_id))

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(503))
        ) as client:
            await detection_logs.sync_pending_once(self._settings(), client=client)

        self.assertEqual(self._counts(), (1, 1))
        row = self._rows(
            "SELECT state, attempt_count, last_http_status, last_error "
            "FROM detection_sync_outbox WHERE event_id = ?",
            (event_id,),
        )[0]
        self.assertEqual(row["state"], "pending")
        self.assertGreaterEqual(row["attempt_count"], 1)
        self.assertEqual(row["last_http_status"], 503)
        self.assertTrue(row["last_error"])

    async def test_failed_remote_post_retries_the_same_event_until_success(self) -> None:
        event_id = str(uuid.uuid4())
        self._create(self._payload(event_id=event_id))
        received_event_ids: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            received_event_ids.append(str(json.loads(request.content)["event_id"]))
            status = 503 if len(received_event_ids) == 1 else 204
            return httpx.Response(status)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await detection_logs.sync_pending_once(self._settings(), client=client)
            connection = sqlite3.connect(self.database_path)
            try:
                connection.execute(
                    "UPDATE detection_sync_outbox SET next_attempt_at_ms = 0 "
                    "WHERE event_id = ?",
                    (event_id,),
                )
                connection.commit()
            finally:
                connection.close()
            await detection_logs.sync_pending_once(self._settings(), client=client)

        self.assertEqual(received_event_ids, [event_id, event_id])
        row = self._rows(
            "SELECT state, attempt_count, last_error, last_http_status "
            "FROM detection_sync_outbox WHERE event_id = ?",
            (event_id,),
        )[0]
        self.assertEqual(row["state"], "synced")
        self.assertEqual(row["attempt_count"], 2)
        self.assertIsNone(row["last_error"])
        self.assertEqual(row["last_http_status"], 204)

    async def test_blank_remote_url_is_safe_and_does_not_consume_pending_work(self) -> None:
        event_id = str(uuid.uuid4())
        self._create(self._payload(event_id=event_id))

        def must_not_send(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("blank remote URL must not perform an HTTP request")

        async with httpx.AsyncClient(transport=httpx.MockTransport(must_not_send)) as client:
            await detection_logs.sync_pending_once(
                self._settings(url=""), client=client
            )

        row = self._rows(
            "SELECT state, attempt_count FROM detection_sync_outbox WHERE event_id = ?",
            (event_id,),
        )[0]
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["attempt_count"], 0)

    def test_backfill_is_idempotent_for_legacy_detection_rows(self) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            cursor = connection.execute(
                """
                INSERT INTO detection_logs (
                    created_at, camera_id, camera_number, camera_name, plate_text,
                    province, confidence, confidence_text, status, raw_text, source_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2026-07-21T12:34:56+03:00",
                    "legacy-camera",
                    None,
                    "Eski Kamera",
                    "35 TEST 35",
                    None,
                    None,
                    None,
                    "PLAKA BULUNDU",
                    None,
                    "rtsp",
                ),
            )
            legacy_id = int(cursor.lastrowid)
            connection.commit()
        finally:
            connection.close()

        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()
        first = self._rows(
            "SELECT event_id, payload_json FROM detection_sync_outbox "
            "WHERE detection_log_id = ?",
            (legacy_id,),
        )
        self.assertEqual(len(first), 1)

        detection_logs._TABLE_READY = False
        detection_logs.ensure_table()
        second = self._rows(
            "SELECT event_id, payload_json FROM detection_sync_outbox "
            "WHERE detection_log_id = ?",
            (legacy_id,),
        )
        self.assertEqual(len(second), 1)
        self.assertEqual(first[0]["event_id"], second[0]["event_id"])
        self.assertEqual(
            json.loads(second[0]["payload_json"])["created_at"],
            "2026-07-21T12:34:56+03:00",
        )


if __name__ == "__main__":
    unittest.main()
