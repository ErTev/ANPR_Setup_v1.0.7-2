# USB kameraları bulur, kareleri arka planda okur ve tarayıcıya yayınlar.
from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1/usb-cameras", tags=["usb-cameras"])


# USB kamera akışı içinde kullanılan UsbCameraSourceOut veri veya işlem bileşenidir.
class UsbCameraSourceOut(BaseModel):
    id: str
    index: int
    number: int
    label: str
    type: str = "usb"
    enabled: bool = True
    captureMode: str = "backend"


_CAPTURE_PROFILES: tuple[tuple[str, str | None, int | None, int | None], ...] = (
    ("MJPEG 1280x720", "MJPG", 1280, 720),
    ("MJPEG 640x480", "MJPG", 640, 480),
    ("640x480", None, 640, 480),
    ("sürücü varsayılanı", None, None, None),
)


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _capture_backends() -> list[tuple[str, int]]:
    if os.name == "nt":
        candidates = [
            ("DirectShow", cv2.CAP_DSHOW),
            ("Media Foundation", cv2.CAP_MSMF),
            ("Windows varsayılan", cv2.CAP_ANY),
        ]
    else:
        candidates = [
            ("V4L2", getattr(cv2, "CAP_V4L2", cv2.CAP_ANY)),
            ("Sistem varsayılan", cv2.CAP_ANY),
        ]

    unique: list[tuple[str, int]] = []
    seen: set[int] = set()
    for name, backend in candidates:
        if backend in seen:
            continue
        seen.add(backend)
        unique.append((name, backend))
    return unique


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _configure_capture(
    cap: cv2.VideoCapture,
    fourcc: str | None,
    width: int | None,
    height: int | None,
) -> None:
    if fourcc:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    if width:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    if height:
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, 30)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _frame_has_signal(frame: Any) -> bool:
    if frame is None or not getattr(frame, "size", 0):
        return False

    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mean, stddev = cv2.meanStdDev(gray)
        return float(mean[0][0]) > 1.0 or float(stddev[0][0]) > 1.0
    except (TypeError, ValueError, cv2.error):
        return False


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _read_first_usable_frame(cap: cv2.VideoCapture, attempts: int = 20) -> Any | None:
    for _ in range(attempts):
        ok, frame = cap.read()
        if ok and _frame_has_signal(frame):
            return frame
        time.sleep(0.03)
    return None


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _open_capture(index: int) -> tuple[cv2.VideoCapture | None, Any | None, str]:
    # İşletim sisteminin uygun kamera sürücüsünü deneyerek kullanılabilir USB kamerayı açar.
    """Kamera için çalışan backend ve görüntü profilini otomatik seçer."""
    for backend_name, backend in _capture_backends():
        for profile_name, fourcc, width, height in _CAPTURE_PROFILES:
            cap = cv2.VideoCapture(index, backend)

            if not cap.isOpened():
                cap.release()
                break

            _configure_capture(cap, fourcc, width, height)
            frame = _read_first_usable_frame(cap)

            if frame is not None:
                return cap, frame, f"{backend_name} / {profile_name}"

            cap.release()

    return None, None, ""


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _encode_frame(frame: Any, jpeg_quality: int) -> bytes | None:
    ok, buffer = cv2.imencode(
        ".jpg",
        frame,
        [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality],
    )

    if not ok:
        return None

    return buffer.tobytes()


@dataclass(slots=True)
# USB kamera akışı içinde kullanılan UsbFrameHub veri veya işlem bileşenidir.
class UsbFrameHub:
    """Tek USB kamera için son görüntüyü arka planda bellekte tutar.

    Tarayıcı tarafındaki getUserMedia izni/autoplay sorunları yüzünden webcam bazen
    pencereye yerleşiyor ama görüntü başlamıyordu. Bu hub görüntüyü backend tarafında
    OpenCV ile okur. Arayüz canlı görüntüyü MJPEG olarak izler, tespit ise snapshot
    endpoint'inden alınan JPEG kare ile yapılır.
    """

    camera_id: str
    index: int
    jpeg_quality: int = 75

    # slots=True yalnızca dataclass alanı olarak tanımlı özniteliklere izin verir.
    # Çalışma zamanı durumunu __init__ dışında tutar, ancak tüm iç slotları tanımlar.
    _lock: threading.Lock = field(init=False, repr=False)
    _stop_event: threading.Event = field(init=False, repr=False)
    _thread: threading.Thread | None = field(init=False, default=None, repr=False)
    _last_jpeg: bytes | None = field(init=False, default=None, repr=False)
    _last_error: str = field(init=False, default="", repr=False)
    _last_update: float = field(init=False, default=0.0, repr=False)

    # USB kamera akışı bileşeni oluşturulduktan sonra gerekli çalışma alanlarını hazırlar.
    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()

    # USB kamera akışı için arka plan çalışmasını başlatır.
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._reader_loop,
            name=f"anpr-usb-{self.index}",
            daemon=True,
        )
        self._thread.start()

    # USB kamera akışı için arka plan çalışmasını güvenli biçimde durdurur.
    def stop(self, wait: bool = False) -> None:
        self._stop_event.set()
        thread = self._thread
        if wait and thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=10)

    # USB kamera akışı için bu işlemi yürütür.
    def wait_for_jpeg(self, timeout_seconds: float = 5.0) -> bytes | None:
        deadline = time.time() + timeout_seconds

        while time.time() < deadline:
            with self._lock:
                if self._last_jpeg:
                    return self._last_jpeg
            time.sleep(0.05)

        return None

    # USB kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
    def get_error(self) -> str:
        with self._lock:
            return self._last_error

    # USB kamera akışı içindeki bu yardımcı adımı yürütür.
    def _set_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message

    # USB kamera akışı içindeki bu yardımcı adımı yürütür.
    def _clear_frame(self) -> None:
        with self._lock:
            self._last_jpeg = None
            self._last_update = 0.0

    # USB kamera akışı içindeki bu yardımcı adımı yürütür.
    def _set_jpeg(self, data: bytes) -> None:
        with self._lock:
            self._last_jpeg = data
            self._last_update = time.time()
            self._last_error = ""

    # USB kamera akışı içindeki bu yardımcı adımı yürütür.
    def _reader_loop(self) -> None:
        # USB kameradan kareleri arka planda okuyup web akışı için son JPEG'i günceller.
        while not self._stop_event.is_set():
            cap, first_frame, capture_mode = _open_capture(self.index)

            if cap is None or first_frame is None:
                self._clear_frame()
                self._set_error(
                    "USB kamera açıldı ancak kullanılabilir görüntü alınamadı. "
                    "Kamera başka uygulamada olabilir veya görüntü formatı desteklenmiyor."
                )
                time.sleep(1)
                continue

            first_jpeg = _encode_frame(first_frame, self.jpeg_quality)
            if first_jpeg:
                self._set_jpeg(first_jpeg)

            try:
                unusable_frames = 0
                while not self._stop_event.is_set():
                    ok, frame = cap.read()

                    if not ok or not _frame_has_signal(frame):
                        unusable_frames += 1
                        self._set_error(
                            f"USB kamera karesi okunamadı veya siyah geldi ({capture_mode})."
                        )
                        if unusable_frames >= 30:
                            self._clear_frame()
                            break
                        time.sleep(0.1)
                        continue

                    unusable_frames = 0
                    jpeg = _encode_frame(frame, self.jpeg_quality)

                    if jpeg:
                        self._set_jpeg(jpeg)

                    time.sleep(0.03)
            finally:
                cap.release()

            time.sleep(0.5)


_HUBS: dict[str, UsbFrameHub] = {}
_HUBS_LOCK = threading.Lock()


# USB kamera akışı için arka plan çalışmasını güvenli biçimde durdurur.
def stop_all_usb_camera_hubs() -> None:
    # Tüm USB okuyucularını paralel durdurma sinyaliyle kapatır; kapanış süresini uzatmaz.
    """Release every USB device during application shutdown."""
    with _HUBS_LOCK:
        hubs = list(_HUBS.values())
        _HUBS.clear()

    # Tüm aygıtlar durma sinyalini birlikte alır. Her kamerayı sırayla on saniye
    # beklemek yerine tek bir genel kapanış süresi kullanılır.
    for hub in hubs:
        hub.stop()

    deadline = time.monotonic() + 10.0
    for hub in hubs:
        thread = getattr(hub, "_thread", None)
        if (
            not thread
            or not thread.is_alive()
            or thread is threading.current_thread()
        ):
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        thread.join(timeout=remaining)


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _camera_id_from_index(index: int) -> str:
    return f"usb_{index}"


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _index_from_camera_id(camera_id: str) -> int:
    text = camera_id.strip().lower()

    if text.startswith("usb_"):
        text = text.split("_", 1)[1]

    try:
        index = int(text)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="USB kamera ID geçersiz.") from exc

    if index < 0 or index > 20:
        raise HTTPException(status_code=404, detail="USB kamera ID geçersiz.")

    return index


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _probe_usb_camera(index: int) -> bool:
    cap, frame, _capture_mode = _open_capture(index)

    try:
        return cap is not None and frame is not None
    finally:
        if cap is not None:
            cap.release()


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _linux_video_device_groups() -> list[list[int]]:
    """Aynı fiziksel kameraya ait birden çok /dev/video düğümünü grupla."""
    groups: dict[str, list[int]] = {}

    for device in sorted(Path("/dev").glob("video*"), key=lambda item: item.name):
        suffix = device.name.removeprefix("video")
        if not suffix.isdigit():
            continue

        index = int(suffix)
        sys_device = Path("/sys/class/video4linux") / device.name / "device"
        try:
            hardware_key = str(sys_device.resolve(strict=True))
        except OSError:
            hardware_key = str(device)
        groups.setdefault(hardware_key, []).append(index)

    return list(groups.values())


# USB kamera akışı içindeki bu yardımcı adımı yürütür.
def _linux_camera_label(index: int, fallback_number: int) -> str:
    name_file = Path(f"/sys/class/video4linux/video{index}/name")
    try:
        name = name_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        name = ""
    return name or f"USB Kamera {fallback_number}"


# USB kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_or_create_hub(camera_id: str, index: int) -> UsbFrameHub:
    with _HUBS_LOCK:
        existing = _HUBS.get(camera_id)

        if existing and existing.index == index:
            existing.start()
            return existing

        if existing:
            existing.stop()

        hub = UsbFrameHub(camera_id=camera_id, index=index)
        _HUBS[camera_id] = hub
        hub.start()
        return hub


# USB kamera akışı için bu işlemi yürütür.
def require_usb_hub(camera_id: str) -> UsbFrameHub:
    index = _index_from_camera_id(camera_id)
    return get_or_create_hub(_camera_id_from_index(index), index)


# USB kamera akışı için bu işlemi yürütür.
def release_usb_hub(camera_id: str) -> None:
    index = _index_from_camera_id(camera_id)
    normalized_id = _camera_id_from_index(index)
    with _HUBS_LOCK:
        hub = _HUBS.pop(normalized_id, None)

    if hub:
        hub.stop(wait=True)


# USB kamera akışı için bu işlemi yürütür.
def mjpeg_generator(hub: UsbFrameHub) -> Iterator[bytes]:
    while True:
        jpeg = hub.wait_for_jpeg(timeout_seconds=5)

        if not jpeg:
            time.sleep(0.2)
            continue

        yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n")
        time.sleep(0.05)


@router.get("")
# USB kamera akışı içindeki kullanılabilir kayıtları liste halinde döndürür.
def list_usb_cameras() -> list[UsbCameraSourceOut]:
    """Bilgisayara takılı USB/webcam kameraları listeler.

    Windows'ta mevcut 0-9 DirectShow davranışı korunur. Linux'ta gerçek
    /dev/video* aygıtları taranır ve aynı fiziksel kameranın birden fazla video
    düğümü tek kaynak olarak gösterilir. Açık bir hub yeniden probe edilmez.
    """
    items: list[UsbCameraSourceOut] = []
    found_indexes: set[int] = set()

    with _HUBS_LOCK:
        active_indexes = sorted({hub.index for hub in _HUBS.values()})

    for index in active_indexes:
        found_indexes.add(index)
        items.append(
            UsbCameraSourceOut(
                id=_camera_id_from_index(index),
                index=index,
                number=len(items) + 1,
                label=f"USB Kamera {len(items) + 1}",
            )
        )

    if os.name == "nt":
        candidate_groups = [[index] for index in range(10)]
    else:
        # Linux'ta yalnızca gerçekten var olan aygıtları kullan; indeks 9'dan
        # büyük kameraları da bul ve aynı UVC cihazının yan düğümlerini birleştir.
        candidate_groups = _linux_video_device_groups()

    for candidate_group in candidate_groups:
        if any(index in found_indexes for index in candidate_group):
            continue

        working_index = next(
            (index for index in candidate_group if _probe_usb_camera(index)),
            None,
        )
        if working_index is None:
            continue

        found_indexes.add(working_index)
        number = len(items) + 1
        label = (
            f"USB Kamera {number}"
            if os.name == "nt"
            else _linux_camera_label(working_index, number)
        )
        items.append(
            UsbCameraSourceOut(
                id=_camera_id_from_index(working_index),
                index=working_index,
                number=number,
                label=label,
            )
        )

    return items


@router.get("/{camera_id}/snapshot")
# USB kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_snapshot(camera_id: str) -> Response:
    """Tespit için son USB kamera karesini JPEG olarak döndürür."""
    hub = require_usb_hub(camera_id)
    jpeg = hub.wait_for_jpeg(timeout_seconds=6)

    if not jpeg:
        detail = hub.get_error() or "USB kameradan görüntü alınamadı."
        raise HTTPException(status_code=502, detail=detail)

    return Response(content=jpeg, media_type="image/jpeg")


@router.post("/{camera_id}/release", status_code=204)
# USB kamera akışı için bu işlemi yürütür.
def release_camera(camera_id: str) -> Response:
    """Backend kamerayı bırakır; tarayıcı fallback'i cihazı açabilir."""
    release_usb_hub(camera_id)
    return Response(status_code=204)


@router.get("/{camera_id}/mjpeg")
# USB kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_mjpeg_stream(camera_id: str) -> StreamingResponse:
    """USB kamera canlı izleme akışını döndürür."""
    hub = require_usb_hub(camera_id)

    return StreamingResponse(
        mjpeg_generator(hub),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
