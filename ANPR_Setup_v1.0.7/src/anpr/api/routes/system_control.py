"""Local-only endpoints used to bind backend lifetime to dashboard windows."""

# Sadece yerel tarayıcı pencerelerinin backend yaşam süresini kontrol etmesini sağlar.
from __future__ import annotations

from ipaddress import ip_address

from fastapi import APIRouter, Header, HTTPException, Request, Response, WebSocket
from starlette.websockets import WebSocketDisconnect

from anpr.api.window_lifecycle import WINDOW_COOKIE_NAME, get_window_lifecycle

router = APIRouter(prefix="/api/v1/system", tags=["system"])


# yerel backend kontrolü içindeki bu yardımcı adımı yürütür.
def _is_loopback_host(host: str | None) -> bool:
    # Yalnızca aynı bilgisayardan gelen yaşam döngüsü isteklerine izin verir.
    if not host:
        return False
    try:
        return ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


# yerel backend kontrolü içindeki bu yardımcı adımı yürütür.
def _is_same_origin(websocket: WebSocket) -> bool:
    # Başka bir siteden açılan tarayıcının WebSocket bağlantısı kurmasını engeller.
    origin = websocket.headers.get("origin", "").rstrip("/")
    host = websocket.headers.get("host", "")
    return bool(host) and origin in {f"http://{host}", f"https://{host}"}


# yerel backend kontrolü için kullanılan ortak bağımlılığı günceller.
def set_window_session_cookie(request: Request, response: Response) -> None:
    """Issue an HttpOnly, same-site cookie only while window mode is enabled."""
    manager = get_window_lifecycle()
    if manager is None:
        return
    # Token HTML/JavaScript'e, URL'lere, süreç argümanlarına veya loglara girmez.
    response.set_cookie(
        key=WINDOW_COOKIE_NAME,
        value=manager.session_cookie_value(),
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/api/v1/system",
    )


@router.websocket("/window-presence")
# yerel backend kontrolü için bu işlemi yürütür.
async def window_presence(websocket: WebSocket) -> None:
    manager = get_window_lifecycle()
    peer_host = websocket.client.host if websocket.client else None
    token = websocket.cookies.get(WINDOW_COOKIE_NAME)
    if (
        manager is None
        or not _is_loopback_host(peer_host)
        or not _is_same_origin(websocket)
        or not manager.accepts_token(token)
    ):
        # Token, kaynak adresi veya pencere modu geçersizse bağlantıyı kabul etmez.
        await websocket.close(code=1008)
        return

    await websocket.accept()
    # Açık pencere sayısı backend'in çalışıp çalışmayacağını belirler.
    manager.register_window()
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        manager.unregister_window()


@router.post("/shutdown", status_code=202, include_in_schema=False)
# yerel backend kontrolü için arka plan çalışmasını güvenli biçimde durdurur.
async def shutdown_backend(
    request: Request,
    shutdown_token: str | None = Header(
        default=None,
        alias="X-ANPR-Shutdown-Token",
    ),
) -> dict[str, str]:
    """Request graceful exit; disabled outside the dedicated window server."""
    manager = get_window_lifecycle()
    peer_host = request.client.host if request.client else None
    if manager is None:
        raise HTTPException(status_code=503, detail="Window lifecycle is disabled.")
    if not _is_loopback_host(peer_host) or not manager.accepts_token(shutdown_token):
        # Gizli token ve yerel bağlantı birlikte doğrulanmadan kapatma yapılamaz.
        raise HTTPException(status_code=403, detail="Shutdown request was rejected.")
    manager.request_shutdown()
    return {"status": "shutting_down"}
