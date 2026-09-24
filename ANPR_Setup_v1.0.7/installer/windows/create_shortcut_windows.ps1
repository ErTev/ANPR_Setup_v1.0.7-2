# Creates/updates desktop shortcut.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$SCRIPT_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$APP_DIR = (Resolve-Path (Join-Path $SCRIPT_DIR "..\..")).Path
$LAUNCH_SCRIPT = Join-Path $APP_DIR "installer\windows\launch_anpr_windows.vbs"
$ICON_PATH = Join-Path $APP_DIR "assets\branding\CreaMobileLogo.ico"
$SHORTCUT_PATH = Join-Path $env:USERPROFILE "Desktop\Plaka Tespit Sistemi.lnk"

if (-not (Test-Path -LiteralPath $ICON_PATH -PathType Leaf)) {
    throw "Packaged shortcut icon was not found: $ICON_PATH"
}

$WshShell = New-Object -ComObject WScript.Shell

function New-AnprShortcut($Path, $Description) {
    $shortcut = $WshShell.CreateShortcut($Path)
    $shortcut.TargetPath = Join-Path $env:SystemRoot "System32\wscript.exe"
    $shortcut.Arguments = "`"$LAUNCH_SCRIPT`""
    $shortcut.WorkingDirectory = $APP_DIR
    $shortcut.Description = $Description
    $shortcut.IconLocation = "$ICON_PATH,0"
    $shortcut.Save()
}

New-AnprShortcut $SHORTCUT_PATH "Plaka Tespit Sistemi"

Write-Host "Desktop shortcut created/updated: $SHORTCUT_PATH"

# A browser window can only be shown after an interactive user signs in. Put
# the same hidden launcher in that user's Startup folder so a Windows restart
# opens the application window. The backend then lives only while at least one
# authenticated dashboard window remains connected.
$STARTUP_DIR = $WshShell.SpecialFolders.Item("Startup")
if (-not $STARTUP_DIR) {
    throw "The current user's Windows Startup folder could not be found."
}
$AUTOSTART_SHORTCUT = Join-Path $STARTUP_DIR "Plaka Tespit Sistemi.lnk"
New-AnprShortcut $AUTOSTART_SHORTCUT "Plaka Tespit Sistemi - Otomatik Baslat"
Write-Host "Windows auto-start shortcut created/updated: $AUTOSTART_SHORTCUT"
