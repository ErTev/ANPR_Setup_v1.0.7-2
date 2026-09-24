# Yerel tespit kaydı, cooldown ve uzak sunucuya dayanıklı senkronizasyon kuyruğunu yönetir.
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, SecretStr

from anpr.config import Settings, get_settings
from anpr.postprocess.turkish import parse_turkish_plate

router = APIRouter(prefix="/api/v1/detection-logs", tags=["detection-logs"])

_TABLE_READY = False
_TABLE_LOCK = threading.Lock()
_SYNC_LOOP: asyncio.AbstractEventLoop | None = None
_SYNC_WAKE_EVENT: asyncio.Event | None = None

_UNREADABLE_PLATE = "PLAKA OKUNAMADI"
_OUTBOX_PENDING = "pending"
_OUTBOX_SENDING = "sending"
_OUTBOX_SYNCED = "synced"
_LOG = logging.getLogger(__name__)
_RUNTIME_REMOTE_KEYS = {"ANPR_REMOTE_SYNC_URL", "ANPR_REMOTE_SYNC_TOKEN"}


@lru_cache(maxsize=1)
# yerel tespit kaydı ve uzak senkronizasyon için istenen güncel bilgiyi veya kaynağı döndürür.
def get_database_path() -> Path:
    database_url = os.getenv("ANPR_DATABASE_URL", "sqlite+aiosqlite:///./data/anpr.db")

    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            database_url = database_url[len(prefix) :]
            break

    # Windows mutlak yol düzeltmesi: /C:/Users/... -> C:/Users/...
    if re.match(r"^/[A-Za-z]:/", database_url):
        database_url = database_url[1:]

    db_path = Path(database_url)

    if not db_path.is_absolute():
        # Göreli SQLite yolları paket dosyasına göre çözümlenemez. Uygulama wheel
        # olarak kurulduğunda __file__ .venv/site-packages altındadır ve Linux
        # servisi yanlışlıkla orada data klasörü oluşturmaya çalışır. Kurucular
        # ANPR_APP_ROOT değerini verir; geliştirme çalıştırmalarında cwd kullanılır.
        app_root = Path(os.getenv("ANPR_APP_ROOT", Path.cwd()))
        db_path = app_root / db_path

    db_path = db_path.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


@contextmanager
# yerel tespit kaydı ve uzak senkronizasyon için bu işlemi yürütür.
def connect_db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(get_database_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table_name})")}


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _get_or_create_device_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM sync_meta WHERE key = 'device_id'").fetchone()
    if row is not None:
        return str(row["value"])

    device_id = str(uuid4())
    conn.execute(
        "INSERT INTO sync_meta (key, value) VALUES ('device_id', ?)",
        (device_id,),
    )
    return device_id


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _build_sync_payload(record: dict[str, Any], device_id: str) -> dict[str, Any]:
    # Yerel kayıt alanlarını uzak sunucu sözleşmesindeki JSON gövdesine dönüştürür.
    return {
        "schema_version": 1,
        "event_id": record["event_id"],
        "device_id": device_id,
        "local_detection_id": record["id"],
        "created_at": record["created_at"],
        "camera_id": record["camera_id"],
        "camera_number": record["camera_number"],
        "camera_name": record["camera_name"],
        "plate_text": record["plate_text"],
        "province": record["province"],
        "confidence": record["confidence"],
        "confidence_text": record["confidence_text"],
        "status": record["status"],
        "raw_text": record["raw_text"],
        "source_type": record["source_type"],
    }


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _serialize_sync_payload(record: dict[str, Any], device_id: str) -> str:
    return json.dumps(
        _build_sync_payload(record, device_id),
        ensure_ascii=False,
        separators=(",", ":"),
    )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _backfill_outbox(conn: sqlite3.Connection, device_id: str) -> None:
    namespace = uuid5(NAMESPACE_URL, f"anpr-device:{device_id}")
    # Normal başlangıçta bu sorgu boştur. Yalnızca eski veya eksik satırlar
    # işlenir; büyük geçmiş kayıtları her başlangıcı yavaşlatmaz.
    rows = conn.execute(
        """
        SELECT d.*
        FROM detection_logs AS d
        LEFT JOIN detection_sync_outbox AS o ON o.detection_log_id = d.id
        LEFT JOIN detection_ingest_events AS e ON e.event_id = d.event_id
        WHERE d.event_id IS NULL OR o.event_id IS NULL OR e.event_id IS NULL
        ORDER BY d.id
        """
    ).fetchall()

    for row in rows:
        record = dict(row)
        event_id = record.get("event_id")
        if not event_id:
            event_id = str(uuid5(namespace, f"detection-log:{record['id']}"))
            conn.execute(
                "UPDATE detection_logs SET event_id = ? WHERE id = ?",
                (event_id, record["id"]),
            )
            record["event_id"] = event_id

        conn.execute(
            """
            INSERT OR IGNORE INTO detection_sync_outbox (
                event_id,
                detection_log_id,
                payload_json,
                state,
                next_attempt_at_ms
            )
            VALUES (?, ?, ?, 'pending', 0)
            """,
            (
                event_id,
                record["id"],
                _serialize_sync_payload(record, device_id),
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO detection_ingest_events (
                event_id,
                outcome,
                detection_log_id,
                received_at_ms,
                retry_until_ms
            )
            VALUES (?, 'created', ?, 0, NULL)
            """,
            (event_id, record["id"]),
        )


# yerel tespit kaydı ve uzak senkronizasyon için gereken dosya, tablo veya çalışma koşulunu hazırlar.
def ensure_table() -> None:
    # SQLite tablolarını, eski sürüm geçişlerini ve eksik kuyruk kayıtlarını hazırlar.
    """Create/migrate local history and its durable remote-sync outbox."""
    global _TABLE_READY
    if _TABLE_READY:
        return

    with _TABLE_LOCK:
        if _TABLE_READY:
            return

        with connect_db() as conn:
            # WAL, kısa kuyruk işlemleri kaydedilirken kamera/API okumalarının
            # devam etmesini sağlar.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT,
                    created_at TEXT NOT NULL,
                    camera_id TEXT NOT NULL,
                    camera_number INTEGER,
                    camera_name TEXT NOT NULL,
                    plate_text TEXT NOT NULL,
                    province TEXT,
                    confidence REAL,
                    confidence_text TEXT,
                    status TEXT NOT NULL,
                    raw_text TEXT,
                    source_type TEXT
                )
                """
            )

            if "event_id" not in _table_columns(conn, "detection_logs"):
                conn.execute("ALTER TABLE detection_logs ADD COLUMN event_id TEXT")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_sync_outbox (
                    event_id TEXT PRIMARY KEY,
                    detection_log_id INTEGER NOT NULL UNIQUE,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending'
                        CHECK (state IN ('pending', 'sending', 'synced')),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at_ms INTEGER NOT NULL DEFAULT 0,
                    locked_until_ms INTEGER,
                    lock_token TEXT,
                    last_attempt_at_ms INTEGER,
                    synced_at_ms INTEGER,
                    last_http_status INTEGER,
                    last_error TEXT,
                    FOREIGN KEY (detection_log_id) REFERENCES detection_logs(id)
                        ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_ingest_events (
                    event_id TEXT PRIMARY KEY,
                    outcome TEXT NOT NULL
                        CHECK (outcome IN ('created', 'cooldown_suppressed')),
                    detection_log_id INTEGER,
                    received_at_ms INTEGER NOT NULL,
                    retry_until_ms INTEGER,
                    FOREIGN KEY (detection_log_id) REFERENCES detection_logs(id)
                        ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_cooldown_state (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    plate_key TEXT NOT NULL,
                    accepted_at_ms INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_camera_cooldown_state (
                    camera_id TEXT PRIMARY KEY,
                    plate_key TEXT NOT NULL,
                    accepted_at_ms INTEGER NOT NULL
                )
                """
            )

            device_id = _get_or_create_device_id(conn)
            _backfill_outbox(conn, device_id)

            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS ux_detection_logs_event_id
                ON detection_logs(event_id)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS ix_detection_logs_created_at
                ON detection_logs(created_at)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS ix_detection_logs_plate_text
                ON detection_logs(plate_text)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS ix_detection_logs_camera_id
                ON detection_logs(camera_id)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS ix_detection_sync_outbox_due
                ON detection_sync_outbox(state, next_attempt_at_ms, detection_log_id)
                """
            )

        _TABLE_READY = True


# yerel tespit kaydı ve uzak senkronizasyon ile ilgili geçici çalışma durumunu sıfırlar.
def reset_cooldown_state() -> None:
    # Uygulama yeniden başlarken yalnızca son plaka cooldown bilgisini temizler.
    """Reset the volatile, global last-plate cooldown during app startup."""
    ensure_table()
    with connect_db() as conn:
        conn.execute("DELETE FROM detection_cooldown_state")
        conn.execute("DELETE FROM detection_camera_cooldown_state")


# yerel tespit kaydı ve uzak senkronizasyon ile ilgili geçici çalışma durumunu sıfırlar.
def reset_interrupted_sync_claims() -> None:
    # Önceki kapanışta gönderimde kalmış kayıtları tekrar gönderilebilir duruma alır.
    """Make crash-interrupted remote claims immediately retryable at startup."""
    ensure_table()
    with connect_db() as conn:
        conn.execute(
            """
            UPDATE detection_sync_outbox
            SET
                state = 'pending',
                next_attempt_at_ms = 0,
                lock_token = NULL,
                locked_until_ms = NULL
            WHERE state = 'sending'
            """
        )


# Gelen değeri doğrulayıp uygulamanın kullanacağı yapılandırılmış biçime dönüştürür.
def parse_confidence(confidence: float | None, confidence_text: str | None) -> float | None:
    if confidence is not None:
        try:
            return float(confidence)
        except (TypeError, ValueError):
            return None

    if not confidence_text:
        return None

    text = confidence_text.strip().replace("%", "").replace(",", ".")

    try:
        value = float(text)
    except ValueError:
        return None

    if value > 1:
        return value / 100

    return value


# yerel tespit kaydı ve uzak senkronizasyon için bu işlemi yürütür.
def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _normalize_plate_key(plate_text: str) -> str:
    return re.sub(r"[\s-]+", "", plate_text.strip().upper())


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _is_readable_plate(plate_text: str) -> bool:
    return bool(plate_text) and _normalize_plate_key(plate_text) != _normalize_plate_key(
        _UNREADABLE_PLATE
    )


# yerel tespit kaydı ve uzak senkronizasyon içinde kullanılan DetectionLogCreate veri veya işlem bileşenidir.
class DetectionLogCreate(BaseModel):
    event_id: UUID | None = Field(default=None)
    camera_id: str = Field(default="")
    camera_number: int | None = Field(default=None)
    camera_name: str = Field(default="")
    plate_text: str = Field(default="")
    province: str | None = Field(default=None)
    confidence: float | None = Field(default=None)
    confidence_text: str | None = Field(default=None)
    status: str = Field(default="PLAKA BULUNDU")
    raw_text: str | None = Field(default=None)
    source_type: str | None = Field(default=None)


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _record_with_sync_state(
    conn: sqlite3.Connection, event_id: str
) -> tuple[dict[str, Any], str] | None:
    row = conn.execute(
        """
        SELECT d.*, o.state AS outbox_state
        FROM detection_logs AS d
        LEFT JOIN detection_sync_outbox AS o ON o.event_id = d.event_id
        WHERE d.event_id = ?
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        return None

    record = dict(row)
    outbox_state = record.pop("outbox_state", _OUTBOX_PENDING)
    sync_status = _OUTBOX_SYNCED if outbox_state == _OUTBOX_SYNCED else _OUTBOX_PENDING
    return record, sync_status


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _existing_event_response(
    conn: sqlite3.Connection, event_id: str, now_ms: int
) -> dict[str, Any] | None:
    existing_record = _record_with_sync_state(conn, event_id)
    if existing_record is not None:
        record, sync_status = existing_record
        return {
            "outcome": "idempotent_replay",
            "event_id": event_id,
            "sync_status": sync_status,
            "record": record,
            "retry_after_ms": 0,
        }

    suppressed = conn.execute(
        """
        SELECT retry_until_ms
        FROM detection_ingest_events
        WHERE event_id = ? AND outcome = 'cooldown_suppressed'
        """,
        (event_id,),
    ).fetchone()
    if suppressed is None:
        return None

    retry_until_ms = int(suppressed["retry_until_ms"] or now_ms)
    return {
        "outcome": "cooldown_suppressed",
        "event_id": event_id,
        "sync_status": _OUTBOX_PENDING,
        "record": None,
        "retry_after_ms": max(0, retry_until_ms - now_ms),
    }


@router.post("")
# yerel tespit kaydı ve uzak senkronizasyon için yeni kaydı veya çalışma bileşenini oluşturur.
def create_detection_log(payload: DetectionLogCreate) -> dict[str, Any]:
    """Commit locally and enqueue atomically; remote availability never blocks this call."""
    event_id = str(payload.event_id or uuid4())
    parsed_plate = parse_turkish_plate(_normalize_plate_key(payload.plate_text))
    if parsed_plate is None:
        return {
            "outcome": "ignored_unreadable",
            "event_id": event_id,
            "sync_status": "not_applicable",
            "record": None,
            "retry_after_ms": 0,
        }

    # Cooldown kontrolü, yerel kayıt ve uzak kuyruk ekleme tek SQLite işlemi içinde yapılır.
    ensure_table()
    plate_text = parsed_plate.canonical
    plate_key = _normalize_plate_key(plate_text)
    camera_id = payload.camera_id.strip() or "unknown"
    confidence = parse_confidence(payload.confidence, payload.confidence_text)
    created_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
    now_ms = int(time.time() * 1000)
    from anpr.runtime_configuration import get_runtime_configuration

    cooldown_seconds = (
        get_runtime_configuration().temporal_snapshot().camera_cooldown_seconds
    )
    cooldown_ms = max(0, int(cooldown_seconds * 1000))

    result: dict[str, Any]
    created = False

    with connect_db() as conn:
        # Yazma kilidi, iki kamera/sekme aynı anda gönderse bile genel "son
        # kabul edilen plaka" kontrolünü atomik yapar.
        conn.execute("BEGIN IMMEDIATE")

        existing = _existing_event_response(conn, event_id, now_ms)
        if existing is not None:
            return existing

        if cooldown_ms > 0 and _is_readable_plate(plate_text):
            cooldown_row = conn.execute(
                """
                SELECT plate_key, accepted_at_ms
                FROM detection_camera_cooldown_state
                WHERE camera_id = ?
                """,
                (camera_id,),
            ).fetchone()
            if cooldown_row is not None and str(cooldown_row["plate_key"]) == plate_key:
                retry_until_ms = int(cooldown_row["accepted_at_ms"]) + cooldown_ms
                if now_ms < retry_until_ms:
                    conn.execute(
                        """
                        INSERT INTO detection_ingest_events (
                            event_id,
                            outcome,
                            detection_log_id,
                            received_at_ms,
                            retry_until_ms
                        )
                        VALUES (?, 'cooldown_suppressed', NULL, ?, ?)
                        """,
                        (event_id, now_ms, retry_until_ms),
                    )
                    return {
                        "outcome": "cooldown_suppressed",
                        "event_id": event_id,
                        "sync_status": _OUTBOX_PENDING,
                        "record": None,
                        "retry_after_ms": retry_until_ms - now_ms,
                    }

        cursor = conn.execute(
            """
            INSERT INTO detection_logs (
                event_id,
                created_at,
                camera_id,
                camera_number,
                camera_name,
                plate_text,
                province,
                confidence,
                confidence_text,
                status,
                raw_text,
                source_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                created_at,
                camera_id,
                payload.camera_number,
                payload.camera_name.strip() or "Bilinmeyen Kamera",
                plate_text,
                payload.province or parsed_plate.province_name,
                confidence,
                payload.confidence_text,
                payload.status or "PLAKA BULUNDU",
                None,
                payload.source_type,
            ),
        )
        log_id = int(cursor.lastrowid or 0)
        row = conn.execute(
            "SELECT * FROM detection_logs WHERE id = ?",
            (log_id,),
        ).fetchone()
        if row is None:  # pragma: no cover - SQLite guarantees RETURN row after insert
            raise RuntimeError("Yerel plaka kaydı oluşturulamadı.")

        record = row_to_dict(row)
        device_id = _get_or_create_device_id(conn)
        conn.execute(
            """
            INSERT INTO detection_sync_outbox (
                event_id,
                detection_log_id,
                payload_json,
                state,
                next_attempt_at_ms
            )
            VALUES (?, ?, ?, 'pending', 0)
            """,
            (event_id, log_id, _serialize_sync_payload(record, device_id)),
        )
        conn.execute(
            """
            INSERT INTO detection_ingest_events (
                event_id,
                outcome,
                detection_log_id,
                received_at_ms,
                retry_until_ms
            )
            VALUES (?, 'created', ?, ?, NULL)
            """,
            (event_id, log_id, now_ms),
        )

        if _is_readable_plate(plate_text):
            conn.execute(
                """
                INSERT INTO detection_camera_cooldown_state (
                    camera_id,
                    plate_key,
                    accepted_at_ms
                )
                VALUES (?, ?, ?)
                ON CONFLICT(camera_id) DO UPDATE SET
                    plate_key = excluded.plate_key,
                    accepted_at_ms = excluded.accepted_at_ms
                """,
                (camera_id, plate_key, now_ms),
            )

        result = {
            "outcome": "created",
            "event_id": event_id,
            "sync_status": _OUTBOX_PENDING,
            "record": record,
            "retry_after_ms": 0,
        }
        created = True

    if created:
        notify_sync_worker()
    return result


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _claim_due_outbox_rows(batch_size: int, lease_seconds: int) -> tuple[str, list[dict[str, Any]]]:
    # Aynı kaydın iki işçi tarafından gönderilmesini önlemek için sıradaki kayıtları kilitler.
    ensure_table()
    now_ms = int(time.time() * 1000)
    lock_token = str(uuid4())
    lease_until_ms = now_ms + (lease_seconds * 1000)

    with connect_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT event_id, detection_log_id, payload_json, attempt_count
            FROM detection_sync_outbox
            WHERE
                (state = 'pending' AND next_attempt_at_ms <= ?)
                OR
                (state = 'sending' AND COALESCE(locked_until_ms, 0) <= ?)
            ORDER BY detection_log_id
            LIMIT ?
            """,
            (now_ms, now_ms, batch_size),
        ).fetchall()

        claimed = [dict(row) for row in rows]
        if claimed:
            conn.executemany(
                """
                UPDATE detection_sync_outbox
                SET
                    state = 'sending',
                    lock_token = ?,
                    locked_until_ms = ?,
                    last_attempt_at_ms = ?
                WHERE event_id = ?
                """,
                [(lock_token, lease_until_ms, now_ms, str(row["event_id"])) for row in claimed],
            )

    return lock_token, claimed


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _mark_outbox_synced(event_id: str, lock_token: str, http_status: int) -> None:
    # 2xx yanıt alınan kaydı kuyrukta gönderildi olarak işaretler.
    now_ms = int(time.time() * 1000)
    with connect_db() as conn:
        conn.execute(
            """
            UPDATE detection_sync_outbox
            SET
                state = 'synced',
                attempt_count = attempt_count + 1,
                synced_at_ms = ?,
                last_http_status = ?,
                last_error = NULL,
                lock_token = NULL,
                locked_until_ms = NULL
            WHERE event_id = ? AND state = 'sending' AND lock_token = ?
            """,
            (now_ms, http_status, event_id, lock_token),
        )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _retry_delay_ms(event_id: str, attempt_number: int, max_backoff_seconds: int) -> int:
    exponent = min(max(0, attempt_number - 1), 20)
    base_seconds = min(max_backoff_seconds, 5 * (2**exponent))
    digest = hashlib.sha256(f"{event_id}:{attempt_number}".encode()).digest()
    jitter_ratio = int.from_bytes(digest[:2], "big") / 65535 * 0.10
    return int(min(max_backoff_seconds, base_seconds * (1 + jitter_ratio)) * 1000)


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _mark_outbox_failed(
    event_id: str,
    lock_token: str,
    attempt_count: int,
    max_backoff_seconds: int,
    error: str,
    http_status: int | None,
) -> None:
    # Başarısız POST'u silmez; artan bekleme süresiyle yeniden denemeye bırakır.
    now_ms = int(time.time() * 1000)
    attempt_number = attempt_count + 1
    next_attempt_at_ms = now_ms + _retry_delay_ms(
        event_id,
        attempt_number,
        max_backoff_seconds,
    )
    with connect_db() as conn:
        conn.execute(
            """
            UPDATE detection_sync_outbox
            SET
                state = 'pending',
                attempt_count = ?,
                next_attempt_at_ms = ?,
                last_http_status = ?,
                last_error = ?,
                lock_token = NULL,
                locked_until_ms = NULL
            WHERE event_id = ? AND state = 'sending' AND lock_token = ?
            """,
            (
                attempt_number,
                next_attempt_at_ms,
                http_status,
                error[:500],
                event_id,
                lock_token,
            ),
        )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _release_unprocessed_claims(event_ids: list[str], lock_token: str) -> None:
    if not event_ids:
        return

    with connect_db() as conn:
        conn.executemany(
            """
            UPDATE detection_sync_outbox
            SET
                state = 'pending',
                lock_token = NULL,
                locked_until_ms = NULL
            WHERE event_id = ? AND state = 'sending' AND lock_token = ?
            """,
            [(event_id, lock_token) for event_id in event_ids],
        )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _make_pending_sync_due_now() -> None:
    """Clear retry backoff after a runtime endpoint/token change."""
    ensure_table()
    with connect_db() as conn:
        conn.execute(
            """
            UPDATE detection_sync_outbox
            SET next_attempt_at_ms = 0
            WHERE state = 'pending' AND next_attempt_at_ms > 0
            """
        )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
async def _claim_due_outbox_rows_safely(
    batch_size: int,
    lease_seconds: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Claim rows without letting task cancellation strand their SQLite lease."""
    claim_task = asyncio.create_task(
        asyncio.to_thread(
            _claim_due_outbox_rows,
            batch_size,
            lease_seconds,
        )
    )
    try:
        return await asyncio.shield(claim_task)
    except asyncio.CancelledError:
        # SQLite kayıt kilitlemesi başladıktan sonra iş parçacığı iptal edilemez.
        # Sonucunu bekler ve kapanışı yaymadan önce kilitlenen tüm satırları bırakır.
        try:
            lock_token, rows = await asyncio.shield(claim_task)
        except Exception:
            pass
        else:
            event_ids = [str(row["event_id"]) for row in rows]
            with suppress(Exception):
                await asyncio.shield(
                    asyncio.to_thread(
                        _release_unprocessed_claims,
                        event_ids,
                        lock_token,
                    )
                )
        raise


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _sync_batch_limits(settings: Settings) -> tuple[int, int]:
    batch_size = int(settings.remote_sync_batch_size)
    # En kötü durumdaki sıralı paketi kapsar; bu işçi önceki kayıtları gönderirken
    # ikinci bir sürecin sonraki satırları tekrar kilitlemesini önler.
    lease_seconds = max(
        int(settings.remote_sync_lease_seconds),
        int(float(settings.remote_sync_timeout_seconds) * batch_size * 2) + 10,
    )
    return batch_size, lease_seconds


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _secret_text(value: Any) -> str:
    get_secret_value = getattr(value, "get_secret_value", None)
    if callable(get_secret_value):
        return str(get_secret_value())
    return str(value or "")


# yerel tespit kaydı ve uzak senkronizasyon için istenen güncel bilgiyi veya kaynağı döndürür.
def get_runtime_env_path(settings: Settings | None = None) -> Path:
    """Return the absolute installed .env path watched for sync changes."""
    app_root = os.getenv("ANPR_APP_ROOT", "").strip()
    if not app_root and settings is not None:
        app_root = str(settings.app_root).strip()

    root = Path(app_root) if app_root else Path.cwd()
    if not root.is_absolute():
        root = Path.cwd() / root
    return root.resolve() / ".env"


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _read_runtime_remote_values(env_path: Path) -> dict[str, str]:
    """Read only the two hot-reloadable keys without exposing their values."""
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return {}

    values: dict[str, str] = {}
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()

        key, separator, raw_value = line.partition("=")
        normalized_key = key.strip().upper()
        if not separator or normalized_key not in _RUNTIME_REMOTE_KEYS:
            continue

        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[normalized_key] = value

    return values


# yerel tespit kaydı ve uzak senkronizasyon verisini kalıcı yapılandırmadan yükler ve doğrular.
def load_runtime_sync_settings(
    base_settings: Settings,
    env_path: Path | None = None,
) -> Settings:
    """Read authoritative live URL/token values while keeping other settings fixed.

    Missing, unreadable, partially written, or invalidly encoded files fail closed:
    no previous URL or token is reused, while local recording remains available.
    """
    values = _read_runtime_remote_values(env_path or get_runtime_env_path(base_settings))
    return base_settings.model_copy(
        update={
            "remote_sync_url": values.get("ANPR_REMOTE_SYNC_URL", "").strip(),
            "remote_sync_token": SecretStr(values.get("ANPR_REMOTE_SYNC_TOKEN", "")),
        }
    )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _valid_remote_url(value: str) -> str:
    url = value.strip()
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    try:
        hostname = parsed.hostname
    # Port alanına erişmek ':sayı-değil' gibi bozuk değerleri doğrular.
        _validated_port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or bool(parsed.fragment)
    ):
        return ""
    return url


# yerel tespit kaydı ve uzak senkronizasyon bekleyen verilerini işleyip uzak senkronizasyonu yönetir.
async def sync_pending_once(
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    # Bekleyen kayıtları sırayla POST eder; hata halinde kalanları güvenle serbest bırakır.
    """Try one ordered outbox batch without ever holding SQLite across HTTP."""
    remote_url = _valid_remote_url(str(settings.remote_sync_url))
    if not remote_url:
        return {"claimed": 0, "synced": 0, "failed": 0}

    batch_size, effective_lease_seconds = _sync_batch_limits(settings)
    lock_token, rows = await _claim_due_outbox_rows_safely(
        batch_size,
        effective_lease_seconds,
    )
    if not rows:
        return {"claimed": 0, "synced": 0, "failed": 0}

    owned_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(float(settings.remote_sync_timeout_seconds)),
            verify=bool(settings.remote_sync_verify_tls),
            trust_env=False,
        )

    synced = 0
    failed = 0
    next_unsynced_index = 0
    try:
        for index, row in enumerate(rows):
            next_unsynced_index = index
            event_id = str(row["event_id"])
            http_status: int | None = None
            error = ""
            try:
                remote_payload = json.loads(str(row["payload_json"]))
                headers = {"Idempotency-Key": event_id}
                token = _secret_text(settings.remote_sync_token).strip()
                if token:
                    headers["Authorization"] = f"Bearer {token}"

                response = await client.post(remote_url, json=remote_payload, headers=headers)
                http_status = response.status_code
                if 200 <= response.status_code < 300:
                    await asyncio.to_thread(
                        _mark_outbox_synced,
                        event_id,
                        lock_token,
                        response.status_code,
                    )
                    synced += 1
                    next_unsynced_index = index + 1
                    continue
                error = f"HTTP {response.status_code}"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # Ağ/JSON hataları yeniden deneme için kalıcı tutulur.
                # Hata mesajı hedef URL'yi (sorgu dizisiyle birlikte) içerebilir.
                # Gizli bilgi DB'ye girmesin diye yalnızca hata sınıfı saklanır.
                error = f"Remote sync error: {type(exc).__name__}"

            await asyncio.to_thread(
                _mark_outbox_failed,
                event_id,
                lock_token,
                int(row["attempt_count"]),
                int(settings.remote_sync_max_backoff_seconds),
                error or "Bilinmeyen uzak sunucu hatası",
                http_status,
            )
            failed += 1

            # En eski kaydın hatası çoğunlukla sunucu/ağın kapalı olduğunu gösterir.
            # Kalanları kilit arkasında bekletmemek için hemen serbest bırakır.
            remaining = [str(item["event_id"]) for item in rows[index + 1 :]]
            await asyncio.to_thread(_release_unprocessed_claims, remaining, lock_token)
            break
    except asyncio.CancelledError:
        # URL/token değişikliği etkin işçiyi istek ortasında değiştirebilir. Henüz
        # onaylanmamış tüm satırları bırakır; event_id sayesinde belirsiz kabul
        # yanıtı yeni hedefte güvenle tekrar denenebilir.
        remaining = [str(item["event_id"]) for item in rows[next_unsynced_index:]]
        with suppress(Exception):
            await asyncio.to_thread(_release_unprocessed_claims, remaining, lock_token)
        raise
    finally:
        if owned_client:
            await client.aclose()

    return {"claimed": len(rows), "synced": synced, "failed": failed}


# yerel tespit kaydı ve uzak senkronizasyon için bu işlemi yürütür.
def notify_sync_worker() -> None:
    """Wake the async worker safely from FastAPI's sync endpoint thread."""
    loop = _SYNC_LOOP
    wake_event = _SYNC_WAKE_EVENT
    if loop is None or wake_event is None or loop.is_closed():
        return
    loop.call_soon_threadsafe(wake_event.set)


# yerel tespit kaydı ve uzak senkronizasyon bekleyen verilerini işleyip uzak senkronizasyonu yönetir.
async def remote_sync_worker(settings: Settings) -> None:
    """Continuously drain the durable queue while the configured server is reachable."""
    global _SYNC_LOOP, _SYNC_WAKE_EVENT

    if not str(settings.remote_sync_url).strip():
        return

    loop = asyncio.get_running_loop()
    wake_event = asyncio.Event()
    _SYNC_LOOP = loop
    _SYNC_WAKE_EVENT = wake_event

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(float(settings.remote_sync_timeout_seconds)),
            verify=bool(settings.remote_sync_verify_tls),
            trust_env=False,
        ) as client:
            while True:
                wake_event.clear()
                try:
                    await sync_pending_once(settings, client=client)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # Geçici yerel hata sonrası işçiyi çalışır tutar.
                    _LOG.warning(
                        "Remote detection sync iteration failed (%s)",
                        type(exc).__name__,
                    )

                with suppress(TimeoutError):
                    await asyncio.wait_for(
                        wake_event.wait(),
                        timeout=float(settings.remote_sync_poll_seconds),
                    )
    finally:
        if _SYNC_WAKE_EVENT is wake_event:
            _SYNC_WAKE_EVENT = None
            _SYNC_LOOP = None


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
def _runtime_sync_signature(settings: Settings) -> tuple[Any, ...]:
    token_digest = hashlib.sha256(_secret_text(settings.remote_sync_token).encode()).digest()
    return (
        str(settings.remote_sync_url).strip(),
        token_digest,
        float(settings.remote_sync_timeout_seconds),
        int(settings.remote_sync_batch_size),
        float(settings.remote_sync_poll_seconds),
        int(settings.remote_sync_max_backoff_seconds),
        int(settings.remote_sync_lease_seconds),
        bool(settings.remote_sync_verify_tls),
    )


# yerel tespit kaydı ve uzak senkronizasyon içindeki bu yardımcı adımı yürütür.
async def _cancel_remote_sync_task(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError, Exception):
        await task


# yerel tespit kaydı ve uzak senkronizasyon bekleyen verilerini işleyip uzak senkronizasyonu yönetir.
async def remote_sync_supervisor(
    settings: Settings,
    env_path: Path | None = None,
    refresh_seconds: float = 1.0,
) -> None:
    # .env URL/token değişikliklerini izleyerek uzak senkronizasyon işçisini yönetir.
    """Hot-reload remote URL/token while local recording remains independent."""
    active_task: asyncio.Task[None] | None = None
    active_signature: tuple[Any, ...] | None = None
    active_settings = settings
    refresh_seconds = max(0.1, float(refresh_seconds))

    try:
        while True:
            runtime_settings = load_runtime_sync_settings(settings, env_path=env_path)
            signature = _runtime_sync_signature(runtime_settings)
            raw_url = str(runtime_settings.remote_sync_url).strip()
            valid_url = _valid_remote_url(raw_url)

            if signature != active_signature:
                await _cancel_remote_sync_task(active_task)
                active_task = None
                active_signature = signature
                active_settings = runtime_settings

                if raw_url and not valid_url:
                    _LOG.warning(
                        "Remote detection sync URL is invalid; local recording remains active"
                    )
                elif valid_url:
                    await asyncio.to_thread(_make_pending_sync_due_now)
                    _LOG.info("Remote detection sync enabled from runtime configuration")
                    if (
                        urlsplit(valid_url).scheme.lower() == "http"
                        and _secret_text(runtime_settings.remote_sync_token).strip()
                    ):
                        _LOG.warning(
                            "Remote detection sync uses an unencrypted HTTP URL with a token"
                        )
                    active_task = asyncio.create_task(remote_sync_worker(runtime_settings))
                else:
                    _LOG.info("Remote detection sync disabled; local-only mode is active")
            elif active_task is not None and active_task.done():
                # İşçi düzeyi hata yerel kaydı kapatmamalı veya süreç yeniden
                # başlatmayı gerektirmemeli; hatayı alır ve temiz işçi başlatır.
                with suppress(asyncio.CancelledError, Exception):
                    await active_task
                active_task = None
                if _valid_remote_url(str(active_settings.remote_sync_url)):
                    active_task = asyncio.create_task(remote_sync_worker(active_settings))

            await asyncio.sleep(refresh_seconds)
    finally:
        await _cancel_remote_sync_task(active_task)


@router.get("/sync-status")
# yerel tespit kaydı ve uzak senkronizasyon için istenen güncel bilgiyi veya kaynağı döndürür.
def get_sync_status() -> dict[str, Any]:
    ensure_table()
    settings = load_runtime_sync_settings(get_settings())
    raw_remote_url = str(settings.remote_sync_url).strip()
    valid_remote_url = _valid_remote_url(raw_remote_url)
    with connect_db() as conn:
        rows = conn.execute(
            """
            SELECT state, COUNT(*) AS count
            FROM detection_sync_outbox
            GROUP BY state
            """
        ).fetchall()

    counts = {_OUTBOX_PENDING: 0, _OUTBOX_SENDING: 0, _OUTBOX_SYNCED: 0}
    counts.update({str(row["state"]): int(row["count"]) for row in rows})
    return {
        "remote_enabled": bool(valid_remote_url),
        "remote_configured": bool(raw_remote_url),
        "remote_config_valid": not raw_remote_url or bool(valid_remote_url),
        "pending": counts[_OUTBOX_PENDING] + counts[_OUTBOX_SENDING],
        "synced": counts[_OUTBOX_SYNCED],
        "total": sum(counts.values()),
    }


@router.get("/recent")
# yerel tespit kaydı ve uzak senkronizasyon için istenen güncel bilgiyi veya kaynağı döndürür.
def get_recent_detection_logs(
    limit: int = Query(default=50, ge=1, le=100),
    camera_id: str = Query(default=""),
    detection_date: Annotated[date | None, Query(alias="date")] = None,
) -> list[dict[str, Any]]:
    ensure_table()

    conditions = []
    params: list[Any] = []

    if camera_id.strip():
        conditions.append("camera_id = ?")
        params.append(camera_id.strip())

    if detection_date is not None:
        next_date = detection_date + timedelta(days=1)
        conditions.append("created_at >= ? AND created_at < ?")
        params.extend([detection_date.isoformat(), next_date.isoformat()])

    where_sql = ""

    if conditions:
        where_sql = "WHERE " + " AND ".join(conditions)

    params.append(limit)

    with connect_db() as conn:
        rows = conn.execute(
            f"""
            SELECT *
            FROM detection_logs
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

    return [row_to_dict(row) for row in rows]


@router.get("/search")
# yerel tespit kaydı ve uzak senkronizasyon için bu işlemi yürütür.
def search_detection_logs(
    plate: str = Query(default=""),
    camera_id: str = Query(default=""),
    detection_date: Annotated[date | None, Query(alias="date")] = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    ensure_table()

    conditions = []
    params: list[Any] = []

    if plate.strip():
        normalized_plate = plate.strip().upper().replace(" ", "").replace("-", "")

        conditions.append("REPLACE(REPLACE(UPPER(plate_text), ' ', ''), '-', '') LIKE ?")
        params.append(f"%{normalized_plate}%")

    if camera_id.strip():
        conditions.append("camera_id = ?")
        params.append(camera_id.strip())

    if detection_date is not None:
        next_date = detection_date + timedelta(days=1)
        conditions.append("created_at >= ? AND created_at < ?")
        params.extend(
            [
                detection_date.isoformat(),
                next_date.isoformat(),
            ]
        )

    where_sql = ""

    if conditions:
        where_sql = "WHERE " + " AND ".join(conditions)

    params.append(limit)

    with connect_db() as conn:
        rows = conn.execute(
            f"""
            SELECT *
            FROM detection_logs
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

    return [row_to_dict(row) for row in rows]
