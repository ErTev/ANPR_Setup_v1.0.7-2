# Uygulamanın sağlık, sürüm ve pencere yaşam döngüsü durumunu bildirir.
from __future__ import annotations

from fastapi import APIRouter, Response

from anpr import __version__
from anpr.api.window_lifecycle import get_window_lifecycle

router = APIRouter(tags=["meta"])


@router.get("/health")
# sistem sağlık bilgisi için bu işlemi yürütür.
async def health() -> dict[str, str | bool | int]:
    manager = get_window_lifecycle()
    response: dict[str, str | bool | int] = {
        "status": "ok",
        "version": __version__,
        "service": "anpr",
        "window_bound": manager is not None,
    }
    if manager is not None:
        response["instance_id"] = manager.launch_id
        response["active_windows"] = manager.active_windows
        response["shutting_down"] = manager.shutdown_requested
    return response


@router.get("/version")
# sistem sağlık bilgisi için bu işlemi yürütür.
async def version(response: Response) -> dict[str, str]:
    # Tarayıcı veya proxy eski sürüm bilgisini cache'lemesin.
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return {"version": __version__}
