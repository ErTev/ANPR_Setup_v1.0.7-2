"""FastAPI app factory."""

# FastAPI uygulamasını, yaşam döngüsünü ve tüm HTTP yollarını birleştirir.
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from anpr import __version__
from anpr.api.deps import set_detector, set_inference_lock, set_reader, set_repo
from anpr.api.middleware import MetricsMiddleware, RequestContextMiddleware
from anpr.api.routes import (
    camera_sources,
    configuration,
    detection_logs,
    detections,
    health,
    infer,
    rtsp_cameras,
    stream,
    system_control,
    usb_cameras,
)
from anpr.api.window_lifecycle import get_window_lifecycle
from anpr.config import get_settings
from anpr.detector_catalog import detector_model_path, selected_detector_model_id
from anpr.logging import configure_logging, get_logger
from anpr.observability import configure_otel, render_metrics

_HERE = Path(__file__).parent
_TEMPLATES = Jinja2Templates(directory=str(_HERE / "templates"))
_STATIC_DIR = _HERE / "static"


def _branding_directory(app_root: Path) -> Path:
    """Resolve branding from the deployed application root on every platform."""
    return app_root.expanduser().resolve() / "assets" / "branding"


@asynccontextmanager
# FastAPI uygulaması içindeki bu yardımcı adımı yürütür.
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    log = get_logger(__name__)
    log.info(
        "api.startup",
        detector=selected_detector_model_id(settings.app_root),
        ocr=settings.ocr_model,
        database=settings.database_url.split("///")[-1],
    )

    from anpr.detector.fast_alpr import FastAlprDetector
    from anpr.ocr.fast_plate import FastPlateOcr
    from anpr.storage.repository import DetectionRepository, init_db, retention_worker

    # Tespit/OCR modelleri süreç genelinde tek örnektir. CPU işini async olay
    # döngüsü dışında yürütürken eşzamanlı erişimi kilitle sıraya alır.
    set_inference_lock(asyncio.Lock())
    detector_model_id = selected_detector_model_id(settings.app_root)
    set_detector(
        FastAlprDetector(
            model_name=detector_model_id,
            conf_threshold=settings.detector_conf_threshold,
            model_path=detector_model_path(settings.app_root, detector_model_id),
        )
    )
    set_reader(FastPlateOcr(model_name=settings.ocr_model, device=settings.device))

    engine = await init_db(settings.database_url)
    repo = DetectionRepository(engine)
    set_repo(repo)

    # Şema ve indeks kontrolleri her geçmiş isteğinde değil, yalnızca başlangıçta yapılır.
    await asyncio.to_thread(detection_logs.ensure_table)
    # Çökme veya zorunlu güncelleme, SQLite kilidi alındıktan sonra uzak POST'u
    # kesebilir. Yeni backend kaydı tekrar dener; event_id çift kaydı engeller.
    await asyncio.to_thread(detection_logs.reset_interrupted_sync_claims)
    # Tam uygulama yeniden başlatmasında cooldown bilinçli olarak sıfırdan başlar.
    await asyncio.to_thread(detection_logs.reset_cooldown_state)

    # Bu hafif yönetici yerel kaydı isteğe bağlı uzak sunucudan bağımsız tutar
    # ve .env içindeki URL/token değişikliklerini çalışırken fark eder.
    runtime_env_path = detection_logs.get_runtime_env_path(settings)
    runtime_sync_settings = detection_logs.load_runtime_sync_settings(
        settings,
        env_path=runtime_env_path,
    )
    sync_task = asyncio.create_task(
        detection_logs.remote_sync_supervisor(
            settings,
            env_path=runtime_env_path,
        )
    )

    window_lifecycle = get_window_lifecycle()
    if window_lifecycle is not None:
        window_lifecycle.start()

    # Dashboard açılmadan önce RTSP bağlantılarını arka planda başlatır.
    rtsp_cameras.start_enabled_camera_hubs()

    # Otomatik silme varsayılan olarak kapalıdır.
    # Güvenlik sistemi olduğu için tespit kayıtları kullanıcı istemedikçe temizlenmez.
    purge_task: asyncio.Task[None] | None = None
    if settings.retention_enabled:
        purge_task = asyncio.create_task(
            retention_worker(repo, retention_hours=settings.retention_hours)
        )

    log.info(
        "api.ready",
        retention_enabled=settings.retention_enabled,
        remote_sync_enabled=bool(runtime_sync_settings.remote_sync_url.strip()),
    )
    try:
        yield
    finally:
        # Kamera sürücüsü kapanışını beklemeden önce kalıcı kuyruk kilitlerini serbest bırakır.
        sync_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sync_task
        if purge_task is not None:
            purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await purge_task
        await asyncio.gather(
            asyncio.to_thread(rtsp_cameras.stop_all_camera_hubs),
            asyncio.to_thread(usb_cameras.stop_all_usb_camera_hubs),
        )
        if window_lifecycle is not None:
            await window_lifecycle.stop()
        await engine.dispose()
        log.info("api.shutdown")


# FastAPI uygulaması için yeni kaydı veya çalışma bileşenini oluşturur.
def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)

    app = FastAPI(
        title="anpr",
        version=__version__,
        description="Automatic Number Plate Recognition — 2026 modernized.",
        lifespan=_lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(MetricsMiddleware)

    app.include_router(health.router)
    app.include_router(camera_sources.router)
    app.include_router(configuration.router)
    app.include_router(rtsp_cameras.router)
    app.include_router(usb_cameras.router)
    app.include_router(infer.router)
    app.include_router(stream.router)
    app.include_router(detections.router)
    app.include_router(detection_logs.router)
    app.include_router(system_control.router)

    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    app.mount(
        "/branding",
        StaticFiles(directory=str(_branding_directory(settings.app_root))),
        name="branding",
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    # FastAPI uygulaması için bu işlemi yürütür.
    async def index(request: Request) -> HTMLResponse:
        # Arayüz güncelleme sonrası eski HTML/JS cache'i kullanılmasın.
        response = _TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "plate_cooldown_seconds": settings.plate_cooldown_seconds,
                "window_bound_lifecycle": get_window_lifecycle() is not None,
            },
        )
        system_control.set_window_session_cookie(request, response)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/metrics", include_in_schema=False)
    # FastAPI uygulaması için bu işlemi yürütür.
    async def metrics_endpoint() -> Response:
        body, content_type = render_metrics()
        return Response(content=body, media_type=content_type)

    configure_otel(app)

    return app
