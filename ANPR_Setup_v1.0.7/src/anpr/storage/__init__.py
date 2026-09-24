"""Detection storage layer (SQLModel + HMAC plate hashing)."""

# Kalıcı kayıt, veritabanı ve plaka gizliliği bileşenlerini paketler.

from anpr.storage.hashing import hash_plate
from anpr.storage.models import Detection
from anpr.storage.repository import DetectionRepository, init_db

__all__ = ["Detection", "DetectionRepository", "hash_plate", "init_db"]
