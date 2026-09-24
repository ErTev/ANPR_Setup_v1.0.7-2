"""Kamera kaynaklarını okuyan modül.

USB kameralar tarayıcı veya işletim sistemi üzerinden algılanır.
RTSP/IP kamera kaynakları ise config/camera_sources.json dosyasından okunur.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Kamera kaynak ayarlarını dosyadan okur, doğrular ve etkin olanları seçer.

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_CAMERA_SOURCES_FILE = _PROJECT_ROOT / "config" / "camera_sources.json"


@dataclass(slots=True, frozen=True)
# kamera kaynakları içinde kullanılan RtspCameraSource veri veya işlem bileşenidir.
class RtspCameraSource:
    """RTSP/IP kamera kaynak bilgisi."""

    id: str
    number: int
    name: str
    label: str
    url: str
    enabled: bool


# kamera kaynakları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_camera_sources_file() -> Path:
    """Kamera kaynak dosyasının yolunu döndürür.

    Final Linux kurulumunda gerekirse ANPR_CAMERA_SOURCES_FILE ile farklı yol verilebilir.
    """
    custom_path = os.getenv("ANPR_CAMERA_SOURCES_FILE")

    if custom_path:
        return Path(custom_path)

    return _DEFAULT_CAMERA_SOURCES_FILE


# kamera kaynakları içindeki bu yardımcı adımı yürütür.
def _as_bool(value: Any) -> bool:
    """JSON içinden gelen enabled değerini güvenli bool yapar."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


# kamera kaynakları içindeki bu yardımcı adımı yürütür.
def _as_int(value: Any, default: int = 0) -> int:
    """Eksik veya bozuk kamera numarasının uygulama açılışını durdurmasını önler."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# kamera kaynakları verisini kalıcı yapılandırmadan yükler ve doğrular.
def load_rtsp_sources() -> list[RtspCameraSource]:
    """Config dosyasından aktif/pasif tüm RTSP kamera kaynaklarını okur."""
    path = get_camera_sources_file()

    if not path.exists():
        return []

    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return []

    items = raw.get("rtsp_sources", [])
    if not isinstance(items, list):
        return []

    sources: list[RtspCameraSource] = []

    for item in items:
        if not isinstance(item, dict):
            continue

        url = str(item.get("url", "")).strip()

        sources.append(
            RtspCameraSource(
                id=str(item.get("id", "")).strip(),
                number=_as_int(item.get("number", 0)),
                name=str(item.get("name", "")).strip(),
                label=str(item.get("label", "")).strip(),
                url=url,
                enabled=_as_bool(item.get("enabled", False)),
            )
        )

    return sources


# kamera kaynakları verisini kalıcı yapılandırmadan yükler ve doğrular.
def load_enabled_rtsp_sources() -> list[RtspCameraSource]:
    """Sadece enabled=true olan RTSP/IP kameraları döndürür."""
    return [
        source
        for source in load_rtsp_sources()
        if source.enabled and source.url and "<KAMERA_SIFRESI>" not in source.url
    ]
