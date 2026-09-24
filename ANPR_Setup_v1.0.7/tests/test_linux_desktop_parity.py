from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from starlette.routing import Mount

from anpr.api.app import create_app
from anpr.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_branding_mount_uses_deployed_application_root(tmp_path: Path) -> None:
    branding = tmp_path / "assets" / "branding"
    branding.mkdir(parents=True)
    (branding / "CreaMobileLogo.png").write_bytes(b"png")
    settings = Settings(app_root=tmp_path, plate_hmac_pepper="ab" * 32)

    with patch("anpr.api.app.get_settings", return_value=settings):
        application = create_app()

    branding_mount = next(
        route
        for route in application.routes
        if isinstance(route, Mount) and route.name == "branding"
    )
    assert Path(str(branding_mount.app.directory)).resolve() == branding.resolve()


def test_linux_desktop_launcher_has_windows_lifecycle_equivalents() -> None:
    launcher = (
        PROJECT_ROOT / "installer" / "linux" / "start_anpr_linux.sh"
    ).read_text(encoding="utf-8")

    required_fragments = (
        "anpr.cli window-server",
        "ANPR_WINDOW_SHUTDOWN_TOKEN",
        "ANPR_WINDOW_LAUNCH_ID",
        "active_windows",
        "--app=$app_url",
        "browser-profile-linux",
        "flock -w 10",
        'Path("/proc")',
    )
    for fragment in required_fragments:
        assert fragment in launcher


def test_linux_installer_selects_desktop_or_headless_lifecycle() -> None:
    entrypoint = (PROJECT_ROOT / "ANPR_KURULUM_LINUX.sh").read_text(encoding="utf-8")
    installer = (
        PROJECT_ROOT / "installer" / "linux" / "install_linux.sh"
    ).read_text(encoding="utf-8")
    service = (
        PROJECT_ROOT / "installer" / "linux" / "anpr.service"
    ).read_text(encoding="utf-8")

    assert 'INSTALLER="$SCRIPT_DIR/installer/linux/install_linux.sh"' in entrypoint
    assert 'exec bash "$INSTALLER" "$@"' in entrypoint
    assert 'SOURCE_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"' in installer
    assert 'pip install -e "$INSTALL_DIR"' in installer
    assert 'systemctl disable --now "$SERVICE_NAME"' in installer
    assert 'systemctl enable "$SERVICE_NAME"' in installer
    assert "config/runtime_configuration.json" in installer
    assert "uvicorn anpr.api.app:create_app" in service
