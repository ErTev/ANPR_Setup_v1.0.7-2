$ErrorActionPreference = "Stop"
$appDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $appDirectory "ANPR_Canli_Hiz_Olcum.cmd"
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "ANPR Canli Hiz Olcumu.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $launcher
$shortcut.WorkingDirectory = $appDirectory
$shortcut.Description = "Cooldown olmadan canli ANPR model hiz olcumu"
$shortcut.Save()

Write-Host "Masaustu kisayolu olusturuldu: $shortcutPath" -ForegroundColor Green
