"""Regression checks for the self-contained Windows folder distribution."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime" / "python"
ONNX_PYBIND = (
    RUNTIME
    / "Lib"
    / "site-packages"
    / "onnxruntime"
    / "capi"
    / "onnxruntime_pybind11_state.pyd"
)

ONNX_REQUIRED_VC_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)

PACKAGE_REQUIRED_VC_DLLS = (
    "concrt140.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcomp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll",
)


def test_manual_windows_folder_contains_complete_runtime() -> None:
    required = (
        RUNTIME / "python.exe",
        RUNTIME / "python311.dll",
        ROOT / "runtime" / "prerequisites" / "VC_redist.x64.exe",
        ROOT / "assets" / "models" / "yolo-v9-t-384-license-plates-end2end.onnx",
        ROOT / "assets" / "models" / "yolov9t-384-original.onnx",
        ROOT / "assets" / "models" / "yolov9t-960-egitilmis.onnx",
        ROOT / "assets" / "models" / "V1_best.onnx",
        ROOT / "assets" / "models" / "V2_best.onnx",
        ROOT / "assets" / "models" / "V2_loss_best.onnx",
        ROOT / "assets" / "models" / "cct_s_v2_global.onnx",
        ROOT / "assets" / "models" / "cct_s_v2_global_plate_config.yaml",
        *(RUNTIME / name for name in PACKAGE_REQUIRED_VC_DLLS),
    )

    missing = [str(path.relative_to(ROOT)) for path in required if not path.is_file()]
    assert not missing, f"Offline Windows payload is incomplete: {missing}"


def test_onnx_native_imports_are_satisfied_locally() -> None:
    binary = ONNX_PYBIND.read_bytes().lower()
    for dll_name in ONNX_REQUIRED_VC_DLLS:
        assert dll_name.encode("ascii") in binary
        assert (RUNTIME / dll_name).is_file()


def test_installer_has_signed_vc_repair_fallback() -> None:
    installer = (
        ROOT / "installer" / "windows" / "install_windows.ps1"
    ).read_text(encoding="utf-8")

    assert "Get-AuthenticodeSignature" in installer
    assert "O=Microsoft Corporation" in installer
    assert '"/install", "/quiet", "/norestart"' in installer
    assert "Test-BundledAnprRuntime" in installer


def test_installer_clean_reinstall_preserves_only_database_state() -> None:
    installer = (
        ROOT / "installer" / "windows" / "install_windows.ps1"
    ).read_text(encoding="utf-8")

    assert "function Backup-DatabaseFiles" in installer
    assert '"data\\anpr.db"' in installer
    assert '"data\\anpr.db-wal"' in installer
    assert '"data\\anpr.db-shm"' in installer
    assert '$resolvedInstallDir -ine "C:\\ANPR_SYSTEM"' in installer
    assert "Remove-Item -LiteralPath $resolvedInstallDir -Recurse -Force" in installer
    assert "function Clear-SourceTransientArtifacts" in installer
    assert '"_anpr_readonly.db"' in installer
    assert '"data\\browser-profile"' in installer
    assert 'Where-Object { $_.Extension -in @(".pyc", ".pyo") }' in installer
    assert '"_camera_snapshot*.jpg"' in installer


def test_portable_launcher_anchors_runtime_state_to_copied_folder() -> None:
    launcher = (
        ROOT / "installer" / "windows" / "start_anpr_windows.ps1"
    ).read_text(encoding="utf-8")

    assert "function Initialize-AnprPortableEnvironment" in launcher
    assert '$env:ANPR_APP_ROOT = $APP_DIR' in launcher
    assert '$env:ANPR_DATABASE_URL = "sqlite+aiosqlite:///./data/anpr.db"' in launcher
    assert 'Join-Path $DATA_DIR "portable_hmac_pepper"' in launcher
    assert "runtime\\python\\python.exe" in launcher
    assert "yolo-v9-t-384-license-plates-end2end.onnx" in launcher
    assert "cct_s_v2_global.onnx" in launcher
    assert "internet access cannot replace these files" in launcher


def test_portable_start_bat_is_shipped_at_folder_root() -> None:
    portable_bat = ROOT / "ANPR_TASINABILIR_BASLAT_WINDOWS.bat"
    regular_bat = ROOT / "ANPR_BASLAT_WINDOWS.bat"

    assert portable_bat.is_file()
    assert 'call ".\\ANPR_BASLAT_WINDOWS.bat"' in portable_bat.read_text(
        encoding="utf-8"
    )
    assert "%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" in (
        regular_bat.read_text(encoding="utf-8")
    )
