# RTSP kameradan kare okuyup JPEG/MJPEG olarak sunan arka plan hub'larını yönetir.
from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import cv2
from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from anpr.camera.sources import load_rtsp_sources

# TCP, UDP paket kaybını önler ve bazı IP kameralar/NVR'lar için zorunludur.
# OpenCV 4.10+ iki işletim sisteminde de güncel FFmpeg içerir; RTSP soket zaman
# aşımı seçeneği `timeout`tur. Eski Windows'a özgü `stimeout` yeni kaydedilen
# kameraların "bağlanıyor" durumunda kalmasına yol açıyordu.
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"


router = APIRouter(prefix="/api/v1/rtsp-cameras", tags=["rtsp-cameras"])


@dataclass(slots=True)
# RTSP kamera akışı içinde kullanılan RtspFrameHub veri veya işlem bileşenidir.
class RtspFrameHub:
    """Tek IP kamera için arka planda sürekli son görüntüyü tutar.

    Neden gerekli?
    - Eski sistem her snapshot isteğinde RTSP bağlantısını tekrar açıyordu.
    - Çok kamerada bu davranış kamerayı kilitleyebilir veya görüntüyü yavaşlatabilir.
    - Bu sınıf tek bağlantı açar, son JPEG karesini bellekte tutar.
    - Canlı MJPEG ekranı ve tespit snapshot'ı aynı son kareyi kullanır.
    """

    camera_id: str
    rtsp_url: str
    jpeg_quality: int = 75

    # slots=True yalnızca dataclass alanı olarak tanımlı özniteliklere izin verir.
    # Bu çalışma zamanı alanları içseldir; bu nedenle __init__ dışında tutulur.
    _lock: threading.Lock = field(init=False, repr=False)
    _stop_event: threading.Event = field(init=False, repr=False)
    _thread: threading.Thread | None = field(init=False, default=None, repr=False)
    _last_jpeg: bytes | None = field(init=False, default=None, repr=False)
    _last_error: str = field(init=False, default="", repr=False)
    _last_update: float = field(init=False, default=0.0, repr=False)

    # RTSP kamera akışı bileşeni oluşturulduktan sonra gerekli çalışma alanlarını hazırlar.
    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()

    # RTSP kamera akışı için arka plan çalışmasını başlatır.
    def start(self) -> None:
        # Aynı RTSP kamera için tek okuyucu iş parçacığı başlatır.
        """Okuma thread'i çalışmıyorsa başlatır."""
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._reader_loop,
            name=f"anpr-rtsp-{self.camera_id}",
            daemon=True,
        )
        self._thread.start()

    # RTSP kamera akışı için arka plan çalışmasını güvenli biçimde durdurur.
    def stop(self, wait: bool = False) -> None:
        # Okuyucuya durma sinyali verir; istenirse iş parçacığının bitmesini bekler.
        """Kamera bağlantısını kapatmak için thread'e dur sinyali gönderir."""
        self._stop_event.set()
        thread = self._thread
        if wait and thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=6)

    # RTSP kamera akışı için bu işlemi yürütür.
    def wait_for_jpeg(
        self,
        timeout_seconds: float = 5.0,
        max_age_seconds: float = 10.0,
    ) -> bytes | None:
        """Belirli süre içinde son JPEG karesini döndürür."""
        deadline = time.time() + timeout_seconds

        while time.time() < deadline:
            with self._lock:
                if self._last_jpeg and time.time() - self._last_update <= max_age_seconds:
                    return self._last_jpeg
            time.sleep(0.05)

        return None

    # RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
    def get_error(self) -> str:
        with self._lock:
            return self._last_error

    # RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
    def get_status(self) -> dict[str, object]:
        """Return connection state without waiting for an RTSP frame."""
        with self._lock:
            age = time.time() - self._last_update if self._last_update else None
            return {
                "camera_id": self.camera_id,
                "ready": bool(self._last_jpeg and age is not None and age <= 10.0),
                "error": self._last_error,
                "frame_age_seconds": round(age, 3) if age is not None else None,
            }

    # RTSP kamera akışı içindeki bu yardımcı adımı yürütür.
    def _set_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message

    # RTSP kamera akışı içindeki bu yardımcı adımı yürütür.
    def _clear_frame(self) -> None:
        with self._lock:
            self._last_jpeg = None
            self._last_update = 0.0

    # RTSP kamera akışı içindeki bu yardımcı adımı yürütür.
    def _set_jpeg(self, data: bytes) -> None:
        with self._lock:
            self._last_jpeg = data
            self._last_update = time.time()
            self._last_error = ""

    # RTSP kamera akışı içindeki bu yardımcı adımı yürütür.
    def _reader_loop(self) -> None:
        # RTSP bağlantısından sürekli kare alır, JPEG'e çevirir ve son geçerli kareyi saklar.
        """RTSP akışını okur; bağlantı koparsa kısa bekleyip yeniden dener."""
        while not self._stop_event.is_set():
            cap = cv2.VideoCapture()
            open_params: list[int] = []
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                open_params.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000])
            if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                open_params.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])

            try:
                if open_params:
                    cap.open(self.rtsp_url, cv2.CAP_FFMPEG, open_params)
                else:
                    cap.open(self.rtsp_url, cv2.CAP_FFMPEG)
            except (cv2.error, TypeError):
                # Eski OpenCV sürümleri params aşırı yükünü kabul etmez. Yukarıdaki
                # FFmpeg ortam zaman aşımı bu geri dönüş yolunu yine sınırlar.
                cap.release()
                cap = cv2.VideoCapture()
                cap.open(self.rtsp_url, cv2.CAP_FFMPEG)

            if not cap.isOpened():
                self._clear_frame()
                self._set_error("RTSP bağlantısı açılamadı.")
                cap.release()
                time.sleep(2)
                continue

            last_encode_at = 0.0
            try:
                while not self._stop_event.is_set():
                    ok, frame = cap.read()

                    if not ok or frame is None:
                        self._clear_frame()
                        self._set_error("RTSP karesi okunamadı.")
                        break

                    # Sürekli okuma RTSP tamponunun büyümesini önler; ancak her
                    # kareyi kodlamak CPU harcar. Dashboard için 10 FPS akıcıdır
                    # ve ANPR için işlem gücü bırakır.
                    now = time.monotonic()
                    if now - last_encode_at < 0.066:
                        continue
                    last_encode_at = now

                    ok, buffer = cv2.imencode(
                        ".jpg",
                        frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality],
                    )

                    if ok:
                        self._set_jpeg(buffer.tobytes())
            finally:
                cap.release()

            time.sleep(1)


_HUBS: dict[str, RtspFrameHub] = {}
_HUBS_LOCK = threading.Lock()


# RTSP kamera akışı için arka plan çalışmasını başlatır.
def start_enabled_camera_hubs() -> None:
    """Uygulama acilirken aktif IP kameralarin baglantisini onceden baslatir."""
    for source in load_rtsp_sources():
        if source.enabled and source.url:
            get_or_create_hub(source.id, source.url)


# RTSP kamera akışı için arka plan çalışmasını güvenli biçimde durdurur.
def stop_all_camera_hubs() -> None:
    # Tüm RTSP okuyucularına önce birlikte durma sinyali verir, sonra sınırlı süre bekler.
    """Uygulama kapanirken butun RTSP okuyucularini durdurur."""
    with _HUBS_LOCK:
        hubs = list(_HUBS.values())
        _HUBS.clear()

    # Önce tüm okuyuculara sinyal verilir, ardından ortak sınırlı kapanış süresi
    # kullanılır. Her kamerayı sırayla altı saniye beklemek, son dashboard
    # penceresi kapandıktan sonra backend'in dakikalarca açık kalmasına yol açar.
    for hub in hubs:
        hub.stop()

    deadline = time.monotonic() + 6.0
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


# RTSP kamera akışı içindeki ilgili kaydı veya çalışma bileşenini kaldırır.
def remove_camera_hub(camera_id: str) -> None:
    """Stop and forget a reader after a camera is disabled or deleted."""
    with _HUBS_LOCK:
        hub = _HUBS.pop(camera_id, None)

    if hub:
        hub.stop()


# RTSP kamera akışı için bu işlemi yürütür.
def reconcile_camera_hub(camera_id: str, rtsp_url: str, enabled: bool) -> None:
    """Keep the running reader synchronized with the saved camera config."""
    if enabled and rtsp_url:
        get_or_create_hub(camera_id, rtsp_url)
    else:
        remove_camera_hub(camera_id)


# RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_rtsp_source(camera_id: str):
    """Config içinden istenen kamera ID'sini bulur."""
    for source in load_rtsp_sources():
        if source.id == camera_id:
            return source

    return None


# RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_or_create_hub(camera_id: str, rtsp_url: str) -> RtspFrameHub:
    """Aynı kamera için tek RTSP okuyucu kullanır."""
    with _HUBS_LOCK:
        existing = _HUBS.get(camera_id)

        if existing and existing.rtsp_url == rtsp_url:
            existing.start()
            return existing

        if existing:
            existing.stop()

        hub = RtspFrameHub(camera_id=camera_id, rtsp_url=rtsp_url)
        _HUBS[camera_id] = hub
        hub.start()
        return hub


# RTSP kamera akışı için bu işlemi yürütür.
def require_camera_hub(camera_id: str) -> RtspFrameHub:
    source = get_rtsp_source(camera_id)

    if source is None:
        raise HTTPException(status_code=404, detail="Kamera bulunamadı.")

    if not source.enabled:
        raise HTTPException(status_code=409, detail="Kamera pasif durumda.")

    if not source.url:
        raise HTTPException(status_code=409, detail="Kamera RTSP adresi boş.")

    return get_or_create_hub(camera_id, source.url)


# RTSP kamera akışı için bu işlemi yürütür.
def mjpeg_generator(hub: RtspFrameHub) -> Iterator[bytes]:
    """Tarayıcıya canlı MJPEG akışı gönderir."""
    last_jpeg: bytes | None = None
    while True:
        jpeg = hub.wait_for_jpeg(timeout_seconds=5)

        if not jpeg:
            time.sleep(0.2)
            continue

        if jpeg is last_jpeg:
            time.sleep(0.02)
            continue
        last_jpeg = jpeg

        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n"
            + jpeg
            + b"\r\n"
        )


@router.get("/{camera_id}/status")
# RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_camera_status(camera_id: str) -> dict[str, object]:
    """Return live RTSP state immediately so the UI never blocks on connect."""
    return require_camera_hub(camera_id).get_status()


@router.get("/{camera_id}/snapshot")
# RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_snapshot(
    camera_id: str,
    wait_ms: int = Query(default=6000, ge=0, le=6000),
) -> Response:
    """Tespit için son IP kamera karesini JPEG olarak döndürür."""
    hub = require_camera_hub(camera_id)
    jpeg = hub.wait_for_jpeg(timeout_seconds=wait_ms / 1000)

    if not jpeg:
        detail = hub.get_error() or "Kameradan görüntü alınamadı."
        raise HTTPException(status_code=502, detail=detail)

    return Response(content=jpeg, media_type="image/jpeg")


@router.get("/{camera_id}/mjpeg")
# RTSP kamera akışı için istenen güncel bilgiyi veya kaynağı döndürür.
def get_mjpeg_stream(camera_id: str) -> StreamingResponse:
    """IP kamera canlı izleme akışını döndürür."""
    hub = require_camera_hub(camera_id)

    return StreamingResponse(
        mjpeg_generator(hub),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
