# RTSP kamera kayıtlarının oluşturma, güncelleme ve silme API'sini sağlar.
from __future__ import annotations

import json
import os
import tempfile
import threading
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from anpr.camera.sources import get_camera_sources_file

router = APIRouter(prefix="/api/v1/camera-sources", tags=["camera-sources"])

CAMERA_FILE = get_camera_sources_file()
CAMERA_DATA_LOCK = threading.RLock()


# RTSP kamera yönetimi içinde kullanılan CameraSourceOut veri veya işlem bileşenidir.
class CameraSourceOut(BaseModel):
    id: str
    number: int | None = None
    name: str
    label: str
    type: str = "rtsp"
    enabled: bool = True


# Yönetim ekranına dönen kamera bilgisidir; liste görünümünden farklı olarak maskelenmiş RTSP adresini de içerir.
class CameraSourceDetailOut(CameraSourceOut):
    url: str = ""


# RTSP kamera yönetimi içinde kullanılan CameraSourceCreate veri veya işlem bileşenidir.
class CameraSourceCreate(BaseModel):
    id: str = Field(min_length=2)
    number: int | None = None
    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    url: str = Field(min_length=1)
    enabled: bool = True


# RTSP kamera yönetimi içinde kullanılan CameraSourceUpdate veri veya işlem bileşenidir.
class CameraSourceUpdate(BaseModel):
    number: int | None = None
    name: str | None = None
    label: str | None = None
    url: str | None = None
    enabled: bool | None = None


# RTSP kamera yönetimi için gereken dosya, tablo veya çalışma koşulunu hazırlar.
def ensure_camera_file() -> None:
    CAMERA_FILE.parent.mkdir(parents=True, exist_ok=True)

    if not CAMERA_FILE.exists():
        CAMERA_FILE.write_text(
            json.dumps({"rtsp_sources": []}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


# RTSP kamera yönetimi verisini kalıcı yapılandırmadan yükler ve doğrular.
def load_camera_data() -> dict[str, Any]:
    ensure_camera_file()

    try:
        data = json.loads(CAMERA_FILE.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Kamera config dosyası okunamadı: {exc}",
        ) from exc

    if not isinstance(data, dict):
        data = {}

    if not isinstance(data.get("rtsp_sources"), list):
        data["rtsp_sources"] = []

    return data


# RTSP kamera yönetimi verisini kalıcı yapılandırmaya güvenli biçimde kaydeder.
def save_camera_data(data: dict[str, Any]) -> None:
    CAMERA_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=CAMERA_FILE.parent,
            prefix=f".{CAMERA_FILE.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = temporary_file.name
            json.dump(data, temporary_file, ensure_ascii=False, indent=2)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())

        os.replace(temporary_path, CAMERA_FILE)
    except OSError as exc:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
        raise HTTPException(
            status_code=500,
            detail=(
                "Kamera ayarları kaydedilemedi. Config klasörü yazma iznini "
                "ve boş disk alanını kontrol edin."
            ),
        ) from exc


# Gelen veriyi karşılaştırma ve saklama için standart biçime getirir.
def normalize_source(source: dict[str, Any]) -> dict[str, Any]:
    camera_id = str(source.get("id", "")).strip()
    name = str(source.get("name", "")).strip()
    label = str(source.get("label", "")).strip()

    if not label and name:
        label = name

    if not name and label:
        name = label

    return {
        "id": camera_id,
        "number": source.get("number"),
        "name": name,
        "label": label,
        "type": "rtsp",
        "enabled": bool(source.get("enabled", False)),
        "url": str(source.get("url", "")).strip(),
    }


# RTSP kamera yönetimi için bu işlemi yürütür.
def public_source(source: dict[str, Any]) -> CameraSourceOut:
    item = normalize_source(source)

    return CameraSourceOut(
        id=item["id"],
        number=item["number"],
        name=item["name"],
        label=item["label"],
        type="rtsp",
        enabled=item["enabled"],
    )


# RTSP kamera yönetimi için bu işlemi yürütür.
def mask_rtsp_url(url: str) -> str:
    if "://" not in url or "@" not in url:
        return url

    scheme, rest = url.split("://", 1)

    if "@" not in rest:
        return url

    user_part, host_part = rest.split("@", 1)

    if ":" not in user_part:
        return f"{scheme}://{user_part}:********@{host_part}"

    username = user_part.split(":", 1)[0]
    return f"{scheme}://{username}:********@{host_part}"


def restore_masked_rtsp_password(submitted_url: str, existing_url: str) -> str:
    """Keep the stored password while applying edits to the rest of an RTSP URL."""
    if "********" not in submitted_url:
        return submitted_url

    try:
        submitted_scheme, submitted_rest = submitted_url.split("://", 1)
        submitted_user_part, submitted_host_part = submitted_rest.rsplit("@", 1)
        submitted_username, submitted_password = submitted_user_part.split(":", 1)

        _, existing_rest = existing_url.split("://", 1)
        existing_user_part, _ = existing_rest.rsplit("@", 1)
        _, existing_password = existing_user_part.split(":", 1)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                "Maskeli RTSP adresi doğrulanamadı. Adresi kameranın gerçek "
                "kullanıcı adı ve şifresiyle yeniden girin."
            ),
        ) from exc

    if (
        submitted_scheme.lower() != "rtsp"
        or submitted_password != "********"
        or not submitted_username
        or not submitted_host_part
        or not existing_password
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "Maskeli RTSP adresi doğrulanamadı. Adresi kameranın gerçek "
                "kullanıcı adı ve şifresiyle yeniden girin."
            ),
        )

    return (
        f"{submitted_scheme}://{submitted_username}:"
        f"{existing_password}@{submitted_host_part}"
    )


# RTSP kamera yönetimi için bu işlemi yürütür.
def detailed_source(source: dict[str, Any]) -> CameraSourceDetailOut:
    item = normalize_source(source)

    return CameraSourceDetailOut(
        id=item["id"],
        number=item["number"],
        name=item["name"],
        label=item["label"],
        type="rtsp",
        enabled=item["enabled"],
        url=mask_rtsp_url(item["url"]),
    )


# RTSP kamera yönetimi için bu işlemi yürütür.
def find_source_index(data: dict[str, Any], camera_id: str) -> int:
    camera_id = camera_id.strip()

    for index, source in enumerate(data["rtsp_sources"]):
        if str(source.get("id", "")).strip() == camera_id:
            return index

    return -1


@router.get("")
# RTSP kamera yönetimi içindeki kullanılabilir kayıtları liste halinde döndürür.
def list_camera_sources() -> list[CameraSourceOut]:
    data = load_camera_data()
    return [public_source(source) for source in data["rtsp_sources"]]


@router.get("/manage")
# RTSP kamera yönetimi içindeki kullanılabilir kayıtları liste halinde döndürür.
def list_camera_sources_for_manage() -> list[CameraSourceDetailOut]:
    data = load_camera_data()
    return [detailed_source(source) for source in data["rtsp_sources"]]


@router.post("")
# RTSP kamera yönetimi için yeni kaydı veya çalışma bileşenini oluşturur.
def create_camera_source(payload: CameraSourceCreate) -> CameraSourceDetailOut:
    # Dosyadaki kamera listesi eşzamanlı web istekleri arasında kilitlenir.
    with CAMERA_DATA_LOCK:
        data = load_camera_data()

        camera_id = payload.id.strip()
        camera_url = payload.url.strip()

        if find_source_index(data, camera_id) != -1:
            raise HTTPException(status_code=409, detail="Bu kamera ID zaten var.")

        if not camera_url.lower().startswith("rtsp://"):
            raise HTTPException(status_code=422, detail="RTSP adresi rtsp:// ile başlamalıdır.")

        if "********" in camera_url:
            # Arayüzde maskelenmiş görünen parola gerçek RTSP bağlantısı için kullanılamaz.
            raise HTTPException(
                status_code=422,
                detail="Maskeli şifre kullanılamaz. RTSP adresine kameranın gerçek şifresini girin.",
            )

        source = {
            "id": camera_id,
            "number": payload.number,
            "name": payload.name.strip(),
            "label": payload.label.strip(),
            "url": camera_url,
            "enabled": payload.enabled,
        }

        data["rtsp_sources"].append(source)
        save_camera_data(data)

    # Etkin yeni kamera eklendiğinde yeniden başlatma gerekmemesi için RTSP
    # okuyucusunu hemen başlatır.
    from anpr.api.routes.rtsp_cameras import reconcile_camera_hub

    reconcile_camera_hub(camera_id, source["url"], source["enabled"])

    return detailed_source(source)


@router.put("/{camera_id}")
# RTSP kamera yönetimi kaydını yeni değerlerle günceller.
def update_camera_source(
    camera_id: str,
    payload: CameraSourceUpdate,
) -> CameraSourceDetailOut:
    # Yalnızca kullanıcı tarafından gönderilen alanları değiştirir; diğer ayarları korur.
    with CAMERA_DATA_LOCK:
        data = load_camera_data()
        index = find_source_index(data, camera_id)

        if index == -1:
            raise HTTPException(status_code=404, detail="Kamera bulunamadı.")

        source = data["rtsp_sources"][index]

        if payload.number is not None:
            source["number"] = payload.number

        if payload.name is not None:
            source["name"] = payload.name.strip()

        if payload.label is not None:
            source["label"] = payload.label.strip()

        if payload.url is not None:
            # Yönetim ekranındaki maskeli parola korunurken IP, port, kullanıcı
            # adı ve kanal yolu gibi düzenlenen URL bölümleri uygulanır.
            submitted_url = payload.url.strip()
            if not submitted_url.lower().startswith("rtsp://"):
                raise HTTPException(
                    status_code=422,
                    detail="RTSP adresi rtsp:// ile başlamalıdır.",
                )
            source["url"] = restore_masked_rtsp_password(
                submitted_url,
                str(source.get("url", "")).strip(),
            )

        if payload.enabled is not None:
            source["enabled"] = payload.enabled

        data["rtsp_sources"][index] = source
        save_camera_data(data)

    from anpr.api.routes.rtsp_cameras import reconcile_camera_hub

    reconcile_camera_hub(
        str(source.get("id", camera_id)).strip(),
        str(source.get("url", "")).strip(),
        bool(source.get("enabled", False)),
    )
    # Yeni ayar, backend yeniden başlatılmadan çalışan RTSP okuyucuya uygulanır.

    return detailed_source(source)


@router.delete("/{camera_id}")
# RTSP kamera yönetimi içindeki ilgili kaydı veya çalışma bileşenini kaldırır.
def delete_camera_source(camera_id: str) -> dict[str, Any]:
    # Önce kalıcı ayardan siler, sonra bellekteki RTSP okuyucusunu serbest bırakır.
    with CAMERA_DATA_LOCK:
        data = load_camera_data()
        index = find_source_index(data, camera_id)

        if index == -1:
            raise HTTPException(status_code=404, detail="Kamera bulunamadı.")

        removed = data["rtsp_sources"].pop(index)
        save_camera_data(data)

    from anpr.api.routes.rtsp_cameras import remove_camera_hub

    remove_camera_hub(str(removed.get("id", camera_id)).strip())

    return {
        "deleted": True,
        "camera_id": removed.get("id", camera_id),
    }
