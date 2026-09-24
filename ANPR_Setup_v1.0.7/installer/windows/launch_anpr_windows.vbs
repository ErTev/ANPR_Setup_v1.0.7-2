Option Explicit

Dim fso, shell, scriptDir, appDir, startScript, command

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
appDir = fso.GetParentFolderName(fso.GetParentFolderName(scriptDir))
startScript = fso.BuildPath(appDir, "installer\windows\start_anpr_windows.ps1")

command = "powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & startScript & """"

' PowerShell waits only for backend readiness, requests the dedicated app
' window, and exits. The backend tracks real windows through WebSocket presence.
' Do not keep WScript resident while that startup work runs.
shell.Run command, 0, False
