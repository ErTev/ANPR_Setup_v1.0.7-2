"""anpr — Automatic Number Plate Recognition pipeline."""

from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path

_RELEASE_VERSION = "1.0.7"

# Paket sürümünü hem kaynak koddan hem kurulu dağıtımdan güvenle okur.


# paket bilgisi içindeki bu yardımcı adımı yürütür.
def _read_installed_release_version() -> str:
    """Kurulu sistemin gerçek paket sürümünü döndürür.

    Eski kurulumlarda Python metadata cache'i yüzünden /version endpoint'i
    eski paket sürümü gibi hatalı değer gösterebiliyordu. Öncelik kurulum paketindeki
    installer/common/version.json dosyasındadır; bulunamazsa sabit release
    değeri kullanılır.
    """
    candidates = []
    current = Path(__file__).resolve()

    for parent in current.parents:
        candidates.append(parent / "installer" / "common" / "version.json")

    for candidate in candidates:
        try:
            if candidate.exists():
                data = json.loads(candidate.read_text(encoding="utf-8"))
                value = str(data.get("version") or "").strip()
                if value:
                    return value
        except Exception:
            continue

    if _RELEASE_VERSION:
        return _RELEASE_VERSION

    try:
        return package_version("anpr-pipeline")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = _read_installed_release_version()

__all__ = ["__version__"]
