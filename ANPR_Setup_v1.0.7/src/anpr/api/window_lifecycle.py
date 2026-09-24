"""Window-bound server lifetime coordination.

The Windows and Linux desktop launchers start a dedicated Uvicorn process.
Dashboard windows keep a same-origin WebSocket open; after the last window
disconnects, the server requests its own graceful shutdown. No browser PID is
trusted as a window-liveness signal because Chromium may delegate or retain
processes.
"""

# Açık ANPR penceresi kalmadığında backend'in güvenli kapanmasını koordine eder.
from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable
from contextlib import suppress
from uuid import UUID

WINDOW_COOKIE_NAME = "anpr_window_session"
WINDOW_TOKEN_ENV = "ANPR_WINDOW_SHUTDOWN_TOKEN"
WINDOW_LAUNCH_ID_ENV = "ANPR_WINDOW_LAUNCH_ID"


# pencere-bağımlı backend yaşam döngüsü içinde kullanılan WindowLifecycleManager veri veya işlem bileşenidir.
class WindowLifecycleManager:
    """Track real dashboard WebSocket connections for one server process."""

    # pencere-bağımlı backend yaşam döngüsü bileşeninin başlangıç ayarlarını ve çalışma durumunu oluşturur.
    def __init__(
        self,
        token: str,
        launch_id: str,
        shutdown_callback: Callable[[], None],
        *,
        startup_grace_seconds: float = 60.0,
        disconnect_grace_seconds: float = 8.0,
    ) -> None:
        if len(token) != 64 or any(
            character not in "0123456789abcdefABCDEF" for character in token
        ):
            raise ValueError("Window lifecycle token must be a 256-bit hexadecimal value.")
        try:
            self._launch_id = str(UUID(launch_id))
        except (ValueError, AttributeError) as exc:
            raise ValueError("Window lifecycle launch ID must be a UUID.") from exc
        self._token = token
        self._shutdown_callback = shutdown_callback
        self._startup_grace_seconds = max(1.0, float(startup_grace_seconds))
        self._disconnect_grace_seconds = max(1.0, float(disconnect_grace_seconds))
        self._active_windows = 0
        self._ever_connected = False
        self._generation = 0
        self._shutdown_requested = False
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def active_windows(self) -> int:
        return self._active_windows

    @property
    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def launch_id(self) -> str:
        return self._launch_id

    @property
    # pencere-bağımlı backend yaşam döngüsü için arka plan çalışmasını güvenli biçimde durdurur.
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def session_cookie_value(self) -> str:
        """Return the secret only to the same-process HTTP cookie boundary."""
        return self._token

    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def accepts_token(self, candidate: str | None) -> bool:
        return bool(candidate) and secrets.compare_digest(self._token, candidate)

    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def register_window(self) -> None:
        # Yeni dashboard bağlantısını sayar ve bekleyen kapanma zamanlayıcısını geçersiz kılar.
        if self._shutdown_requested:
            return
        self._active_windows += 1
        self._ever_connected = True
        self._generation += 1

    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def unregister_window(self) -> None:
        # Son pencere ayrıldıysa kısa yeniden bağlanma süresi sonrasında kapanmayı planlar.
        self._active_windows = max(0, self._active_windows - 1)
        self._generation += 1
        if self._active_windows == 0 and self._ever_connected:
            generation = self._generation
            self._track_task(asyncio.create_task(self._shutdown_after_disconnect(generation)))

    # pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
    def request_shutdown(self) -> None:
        # Tekrarlanan isteklerde de yalnızca bir kez güvenli Uvicorn kapanışı başlatır.
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._shutdown_callback()

    # pencere-bağımlı backend yaşam döngüsü için arka plan çalışmasını başlatır.
    def start(self) -> None:
        self._track_task(asyncio.create_task(self._enforce_startup_window()))

    # pencere-bağımlı backend yaşam döngüsü için arka plan çalışmasını güvenli biçimde durdurur.
    async def stop(self) -> None:
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task

    # pencere-bağımlı backend yaşam döngüsü içindeki bu yardımcı adımı yürütür.
    def _track_task(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # pencere-bağımlı backend yaşam döngüsü içindeki bu yardımcı adımı yürütür.
    async def _enforce_startup_window(self) -> None:
        # Başlatılan pencere hiç bağlanmazsa arkada gereksiz backend kalmasını engeller.
        await asyncio.sleep(self._startup_grace_seconds)
        if not self._ever_connected and self._active_windows == 0:
            self.request_shutdown()

    # pencere-bağımlı backend yaşam döngüsü içindeki bu yardımcı adımı yürütür.
    async def _shutdown_after_disconnect(self, generation: int) -> None:
        # Yeniden bağlanma olmadıysa son pencere kapanışından sonra backend'i durdurur.
        await asyncio.sleep(self._disconnect_grace_seconds)
        if self._generation == generation and self._active_windows == 0:
            self.request_shutdown()


_MANAGER: WindowLifecycleManager | None = None


# pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
def configure_window_lifecycle(
    token: str,
    launch_id: str,
    shutdown_callback: Callable[[], None],
    *,
    startup_grace_seconds: float = 60.0,
    disconnect_grace_seconds: float = 8.0,
) -> WindowLifecycleManager:
    """Enable window-bound mode for the current process."""
    global _MANAGER
    _MANAGER = WindowLifecycleManager(
        token,
        launch_id,
        shutdown_callback,
        startup_grace_seconds=startup_grace_seconds,
        disconnect_grace_seconds=disconnect_grace_seconds,
    )
    return _MANAGER


# pencere-bağımlı backend yaşam döngüsü için istenen güncel bilgiyi veya kaynağı döndürür.
def get_window_lifecycle() -> WindowLifecycleManager | None:
    return _MANAGER


# pencere-bağımlı backend yaşam döngüsü için bu işlemi yürütür.
def clear_window_lifecycle(manager: WindowLifecycleManager) -> None:
    """Clear only the manager installed by the matching server invocation."""
    global _MANAGER
    if _MANAGER is manager:
        _MANAGER = None
