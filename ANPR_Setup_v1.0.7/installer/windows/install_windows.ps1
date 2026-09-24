# ANPR Windows setup/update. Setup script is ASCII-only for Windows reliability.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$APP_NAME = "Plaka Tespit Sistemi"
$INSTALL_DIR = "C:\ANPR_SYSTEM"
$SOURCE_DIR = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$TASK_NAME = "ANPR_Backend_AutoStart"
$URL = "http://127.0.0.1:8000"
$RELEASE_VERSION = "1.0.7"
$PYTHON_TARGET_MAJOR = 3
$PYTHON_TARGET_MINOR = 11
$PYTHON_INSTALLER_VERSION = "3.11.9"
$PROCESS_QUERY_TIMEOUT_SECONDS = 5
$OLD_BACKEND_GRACE_SECONDS = 8
$EXTERNAL_COMMAND_TIMEOUT_SECONDS = 10

function Write-Step($Text) {
    Write-Host ""
    Write-Host "[ANPR] $Text" -ForegroundColor Cyan
}

function New-Pepper {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([BitConverter]::ToString($bytes)).Replace("-", "").ToLowerInvariant()
}

function Invoke-BoundedExecutable(
    [string]$FilePath,
    [string[]]$ArgumentList,
    [int]$TimeoutSeconds = $EXTERNAL_COMMAND_TIMEOUT_SECONDS
) {
    $process = $null
    try {
        $process = Start-Process `
            -FilePath $FilePath `
            -ArgumentList $ArgumentList `
            -WindowStyle Hidden `
            -PassThru `
            -ErrorAction Stop
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch {}
            try { [void]$process.WaitForExit(2000) } catch {}
            throw "$FilePath did not finish within $TimeoutSeconds seconds."
        }
        return $process.ExitCode
    } finally {
        if ($null -ne $process) { $process.Dispose() }
    }
}

function Remove-LegacyAnprScheduledTask {
    $schtasks = Join-Path $env:SystemRoot "System32\schtasks.exe"
    if (-not (Test-Path -LiteralPath $schtasks -PathType Leaf)) {
        Write-Host "Task Scheduler utility was not found; no legacy task was removed." -ForegroundColor Yellow
        return
    }

    Write-Host "Checking the legacy ANPR scheduled task..."
    # Exit codes are intentionally ignored: schtasks returns a non-zero code
    # when the old task does not exist, which is the normal state on new installs.
    try {
        [void](Invoke-BoundedExecutable $schtasks @("/End", "/TN", $TASK_NAME))
        [void](Invoke-BoundedExecutable $schtasks @("/Delete", "/TN", $TASK_NAME, "/F"))
    } catch {
        # A disabled or damaged Task Scheduler service must not freeze setup.
        # Exact ANPR process verification below still prevents an old backend
        # from surviving the update.
        Write-Host "Task Scheduler did not respond in time; process cleanup will continue." -ForegroundColor Yellow
    }
}

function Write-Utf8NoBomAtomic($Path, [string[]]$Lines) {
    $directory = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
    $tempPath = Join-Path $directory ((Split-Path -Leaf $Path) + "." + [guid]::NewGuid().ToString("N") + ".tmp")
    $backupPath = "$tempPath.bak"
    $encoding = New-Object System.Text.UTF8Encoding($false)

    try {
        [System.IO.File]::WriteAllLines($tempPath, $Lines, $encoding)
        if (Test-Path -LiteralPath $Path) {
            [System.IO.File]::Replace($tempPath, $Path, $backupPath)
            Remove-Item -LiteralPath $backupPath -Force -ErrorAction SilentlyContinue
        } else {
            [System.IO.File]::Move($tempPath, $Path)
        }
    } finally {
        Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $backupPath -Force -ErrorAction SilentlyContinue
    }
}

function Test-RemoteSyncUrl([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { return $false }

    [System.Uri]$parsedUrl = $null
    $candidate = $Value.Trim()
    if ($candidate.Length -gt 2048) { return $false }
    if (-not [System.Uri]::TryCreate($candidate, [System.UriKind]::Absolute, [ref]$parsedUrl)) {
        return $false
    }

    if ($parsedUrl.Scheme -ne [System.Uri]::UriSchemeHttp -and
        $parsedUrl.Scheme -ne [System.Uri]::UriSchemeHttps) {
        return $false
    }
    if ([string]::IsNullOrWhiteSpace($parsedUrl.Host)) { return $false }
    if (-not [string]::IsNullOrWhiteSpace($parsedUrl.UserInfo)) { return $false }
    if (-not [string]::IsNullOrWhiteSpace($parsedUrl.Fragment)) { return $false }
    return $true
}

function Read-RemoteSyncUrl {
    Write-Step "Remote server synchronization"
    Write-Host "Enter the absolute HTTP POST URL for the remote server."
    Write-Host "Press Enter without typing anything to use local-only mode."
    Write-Host "The URL can also be added later in C:\ANPR_SYSTEM\.env."

    while ($true) {
        $candidate = Read-Host "Remote HTTP POST URL (Enter = local only)"
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            Write-Host "Local-only mode selected. Remote HTTP POST is disabled." -ForegroundColor Yellow
            return ""
        }

        $candidate = $candidate.Trim()
        if (Test-RemoteSyncUrl $candidate) {
            # Do not repeat the URL: it may contain sensitive query parameters.
            Write-Host "Remote synchronization URL accepted." -ForegroundColor Green
            return $candidate
        }

        Write-Host "Invalid URL. Enter an absolute address beginning with http:// or https://, or press Enter for local-only mode." -ForegroundColor Yellow
    }
}

function Test-CameraConfig($Path) {
    try {
        $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        $config = $raw | ConvertFrom-Json
        if ($null -eq $config) { return $false }
        if (-not ($config.PSObject.Properties.Name -contains "rtsp_sources")) { return $false }
        if ($null -eq $config.rtsp_sources -or $config.rtsp_sources -is [string]) { return $false }
        if (-not ($config.rtsp_sources -is [System.Collections.IEnumerable])) { return $false }
        foreach ($source in $config.rtsp_sources) {
            if ($null -eq $source -or -not ($source -is [psobject])) { return $false }
        }
        return $true
    } catch {
        return $false
    }
}

function Write-AnprEnvironment($BackupEnvPath, $DestinationPath, [string]$RemoteSyncUrl) {
    $sourceLines = @()
    if ($BackupEnvPath -and (Test-Path -LiteralPath $BackupEnvPath)) {
        $sourceLines = [System.IO.File]::ReadAllLines($BackupEnvPath)
    } elseif (Test-Path -LiteralPath (Join-Path $SOURCE_DIR ".env.example")) {
        # A first installation has no previous .env. Start from the documented
        # template so the installed .env remains self-explanatory.
        $sourceLines = [System.IO.File]::ReadAllLines(
            (Join-Path $SOURCE_DIR ".env.example")
        )
    }

    $pepper = $null
    foreach ($line in $sourceLines) {
        if ($line -match '^\s*ANPR_PLATE_HMAC_PEPPER\s*=(.*)$') {
            $candidate = $Matches[1].Trim()
            if ($candidate.Length -ge 32) {
                $pepper = $candidate
                break
            }
        }
    }
    if (-not $pepper) { $pepper = New-Pepper }

    $forcedKeys = @{
        "ANPR_APP_ROOT" = $true
        "ANPR_DATABASE_URL" = $true
        "ANPR_PLATE_HMAC_PEPPER" = $true
        "ANPR_REMOTE_SYNC_URL" = $true
    }
    $presentKeys = @{}
    $outputLines = New-Object System.Collections.Generic.List[string]

    foreach ($line in $sourceLines) {
        $match = [regex]::Match($line, '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=')
        if ($match.Success) {
            $key = $match.Groups[1].Value.ToUpperInvariant()
            if ($forcedKeys.ContainsKey($key)) {
                # Keep the explanatory comment immediately above this line,
                # but replace installation-owned values in place.
                switch ($key) {
                    "ANPR_APP_ROOT" {
                        $outputLines.Add("ANPR_APP_ROOT=C:\ANPR_SYSTEM")
                    }
                    "ANPR_DATABASE_URL" {
                        $outputLines.Add("ANPR_DATABASE_URL=sqlite+aiosqlite:///C:/ANPR_SYSTEM/data/anpr.db")
                    }
                    "ANPR_REMOTE_SYNC_URL" {
                        $outputLines.Add("ANPR_REMOTE_SYNC_URL=$RemoteSyncUrl")
                    }
                    "ANPR_PLATE_HMAC_PEPPER" {
                        $outputLines.Add("ANPR_PLATE_HMAC_PEPPER=$pepper")
                    }
                }
                $presentKeys[$key] = $true
                continue
            }
            $presentKeys[$key] = $true
        }
        $outputLines.Add($line)
    }

    if ($outputLines.Count -gt 0 -and $outputLines[$outputLines.Count - 1] -ne "") {
        $outputLines.Add("")
    }
    $installationOwnedDefaults = [ordered]@{
        "ANPR_APP_ROOT" = "C:\ANPR_SYSTEM"
        "ANPR_DATABASE_URL" = "sqlite+aiosqlite:///C:/ANPR_SYSTEM/data/anpr.db"
        # The install prompt is authoritative. A blank answer intentionally
        # clears an old URL so the system starts in local-only mode.
        "ANPR_REMOTE_SYNC_URL" = $RemoteSyncUrl
        "ANPR_PLATE_HMAC_PEPPER" = $pepper
    }
    foreach ($key in $installationOwnedDefaults.Keys) {
        if (-not $presentKeys.ContainsKey($key)) {
            $outputLines.Add("# Kurulum tarafından otomatik ayarlanan değer.")
            $outputLines.Add("$key=$($installationOwnedDefaults[$key])")
        }
    }

    $defaults = [ordered]@{
        "ANPR_DETECTOR_MODEL" = "yolo-v9-t-384-license-plate-end2end"
        "ANPR_OCR_MODEL" = "cct-s-v2-global-model"
        "ANPR_RETENTION_ENABLED" = "false"
        "ANPR_PLATE_COOLDOWN_SECONDS" = "60"
        "ANPR_REMOTE_SYNC_TOKEN" = ""
        "ANPR_REMOTE_SYNC_TIMEOUT_SECONDS" = "5"
        "ANPR_REMOTE_SYNC_BATCH_SIZE" = "50"
        "ANPR_REMOTE_SYNC_POLL_SECONDS" = "2"
        "ANPR_REMOTE_SYNC_MAX_BACKOFF_SECONDS" = "300"
        "ANPR_REMOTE_SYNC_LEASE_SECONDS" = "60"
        "ANPR_REMOTE_SYNC_VERIFY_TLS" = "true"
    }
    foreach ($key in $defaults.Keys) {
        if (-not $presentKeys.ContainsKey($key)) {
            $outputLines.Add("$key=$($defaults[$key])")
        }
    }
    Write-Utf8NoBomAtomic $DestinationPath $outputLines.ToArray()
}

function Invoke-PythonInfo($Candidate) {
    # The candidate can be a real python.exe or the Python launcher with -3.11.
    $file = $Candidate.File
    $prefixArgs = @()
    if ($Candidate.Args) { $prefixArgs = @($Candidate.Args) }

    try {
        # Import the modules required by setup and reject Microsoft Store aliases,
        # broken installations and an architecture which cannot run on this OS.
        $checkCode = "import sys,sysconfig,venv,ensurepip,ssl; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)+'.'+str(sys.version_info.micro)+'|'+sys.executable+'|'+sysconfig.get_platform())"
        $args = @()
        $args += $prefixArgs
        $args += @("-c", $checkCode)
        # Windows PowerShell 5.1 can turn any text written to stderr by a native
        # program into a terminating NativeCommandError when the script-wide
        # ErrorActionPreference is Stop. Python startup warnings must not make a
        # working interpreter look broken; the process exit code is authoritative.
        $oldErrorActionPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $output = & $file @args 2>&1
            $pythonExitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $oldErrorActionPreference
        }
        if ($pythonExitCode -ne 0) { return $null }
        $line = ($output | Select-Object -First 1).ToString().Trim()
        if (-not $line.Contains("|")) { return $null }
        $parts = $line -split "\|", 3
        $versionText = $parts[0]
        $exePath = $parts[1]
        $platform = $parts[2]
        $version = [version]$versionText

        return [pscustomobject]@{
            File = $file
            Args = $prefixArgs
            Version = $version
            Executable = $exePath
            Platform = $platform
        }
    } catch {
        return $null
    }
}

function Test-CompatiblePython($PythonInfo) {
    if (-not $PythonInfo) { return $false }
    # This project is installed with Python 3.11 for maximum package compatibility.
    if ($PythonInfo.Version.Major -ne $PYTHON_TARGET_MAJOR -or $PythonInfo.Version.Minor -ne $PYTHON_TARGET_MINOR) { return $false }
    if ([Environment]::Is64BitOperatingSystem -and $PythonInfo.Platform -match "win32") { return $false }
    return (Test-Path -LiteralPath $PythonInfo.Executable -PathType Leaf)
}

function Grant-CurrentUserModify($Path) {
    # Setup runs elevated, but the desktop shortcut runs as the interactive user.
    # Grant only that user access to runtime state; camera URLs can contain secrets.
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $acl = Get-Acl -LiteralPath $Path
    $inheritance = [System.Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
    $propagation = [System.Security.AccessControl.PropagationFlags]::None
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
        $identity,
        [System.Security.AccessControl.FileSystemRights]::Modify,
        $inheritance,
        $propagation,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Get-PythonCandidates {
    $candidates = New-Object System.Collections.Generic.List[object]

    $pyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $candidates.Add([pscustomobject]@{ File = $pyLauncher.Source; Args = @("-3.11") })
        # Ask the launcher for every registered interpreter, including installs
        # which are not present in PATH or the usual registry view.
        try {
            $launcherPaths = & $pyLauncher.Source -0p 2>$null
            foreach ($launcherLine in $launcherPaths) {
                if ($launcherLine -match '^\s*-V:3\.11[^\s]*\s+(.+python\.exe)\s*$') {
                    $candidates.Add([pscustomobject]@{ File = $Matches[1].Trim(); Args = @() })
                }
            }
        } catch {}
    }

    foreach ($cmdName in @("python.exe", "python3.exe")) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -and ($cmd.Source -notlike "*\WindowsApps\*")) {
            $candidates.Add([pscustomobject]@{ File = $cmd.Source; Args = @() })
        }
    }

    $registryRoots = @(
        "HKLM:\SOFTWARE\Python\PythonCore",
        "HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore",
        "HKCU:\SOFTWARE\Python\PythonCore"
    )
    foreach ($root in $registryRoots) {
        if (Test-Path $root) {
            Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
                $installKey = Join-Path $_.PsPath "InstallPath"
                if (Test-Path $installKey) {
                    try {
                        $item = Get-Item $installKey
                        $installPath = $item.GetValue("")
                        $exePath = $item.GetValue("ExecutablePath")
                        if (-not $exePath -and $installPath) { $exePath = Join-Path $installPath "python.exe" }
                        if ($exePath -and (Test-Path $exePath)) {
                            $candidates.Add([pscustomobject]@{ File = $exePath; Args = @() })
                        }
                    } catch {}
                }
            }
        }
    }

    $commonPaths = @(
        "${env:ProgramFiles}\Python311\python.exe",
        "${env:ProgramFiles(x86)}\Python311\python.exe",
        "${env:LocalAppData}\Programs\Python\Python311\python.exe",
        "${env:ProgramData}\Python\Python311\python.exe",
        "${env:SystemDrive}\Python311\python.exe",
        "${env:SystemDrive}\Python\Python311\python.exe"
    )
    foreach ($path in $commonPaths) {
        if ($path -and (Test-Path $path)) {
            $candidates.Add([pscustomobject]@{ File = $path; Args = @() })
        }
    }

    # Check every local user profile without crawling the whole disk for hours.
    try {
        Get-ChildItem "${env:SystemDrive}\Users" -Directory -Force -ErrorAction SilentlyContinue | ForEach-Object {
            foreach ($relative in @(
                "AppData\Local\Programs\Python\Python311\python.exe",
                "AppData\Local\Microsoft\WindowsApps\python.exe"
            )) {
                $path = Join-Path $_.FullName $relative
                if ((Test-Path $path) -and ($path -notlike "*\WindowsApps\*")) {
                    $candidates.Add([pscustomobject]@{ File = $path; Args = @() })
                }
            }
        }
    } catch {}

    # De-duplicate by command + args.
    $seen = @{}
    foreach ($candidate in $candidates) {
        $key = ($candidate.File + " " + (($candidate.Args -join " "))).ToLowerInvariant()
        if (-not $seen.ContainsKey($key)) {
            $seen[$key] = $true
            $candidate
        }
    }
}

function Find-SuitablePython {
    Write-Step "Checking Python 3.11"
    foreach ($candidate in Get-PythonCandidates) {
        $info = Invoke-PythonInfo $candidate
        if ($info) {
            Write-Host "Found Python $($info.Version) at $($info.Executable)"
            if (Test-CompatiblePython $info) {
                # A real venv creation is the most reliable health test. It also
                # verifies ensurepip, pip and filesystem execution end-to-end.
                $probeDir = Join-Path $env:TEMP ("ANPR_PY_PROBE_" + [guid]::NewGuid().ToString("N"))
                try {
                    $probeArgs = @()
                    if ($info.Args) { $probeArgs += @($info.Args) }
                    $probeArgs += @("-m", "venv", $probeDir)
                    # Judge native commands by their exit codes. With Windows
                    # PowerShell 5.1, harmless stderr warnings otherwise become
                    # terminating errors because this script uses Stop globally.
                    $oldErrorActionPreference = $ErrorActionPreference
                    $ErrorActionPreference = "Continue"
                    & $info.File @probeArgs 2>&1 | Out-Null
                    $venvExitCode = $LASTEXITCODE
                    $probePython = Join-Path $probeDir "Scripts\python.exe"
                    if ($venvExitCode -eq 0 -and (Test-Path $probePython)) {
                        & $probePython -m pip --version 2>&1 | Out-Null
                        $pipExitCode = $LASTEXITCODE
                        if ($pipExitCode -eq 0) {
                            Write-Host "Suitable and healthy Python selected: $($info.Executable)" -ForegroundColor Green
                            return $info
                        }
                    }
                    Write-Host "Python is incompatible or broken and will not be used: $($info.Executable)" -ForegroundColor Yellow
                } catch {
                    Write-Host "Python health check failed: $($info.Executable) - $($_.Exception.Message)" -ForegroundColor Yellow
                } finally {
                    if ($oldErrorActionPreference) { $ErrorActionPreference = $oldErrorActionPreference }
                    Remove-Item $probeDir -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
    return $null
}

function Install-Python311 {
    Write-Step "Python 3.11 was not found. Installing Python 3.11 automatically"

    $winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "Trying installation with winget..."
        try {
            & $winget.Source install --id Python.Python.3.11 -e --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) {
                Start-Sleep -Seconds 3
                $found = Find-SuitablePython
                if ($found) { return $found }
            }
        } catch {
            Write-Host "winget installation failed. Direct installer will be used." -ForegroundColor Yellow
        }
    }

    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($arch -notin @("AMD64", "ARM64")) {
        throw "Automatic Python installation supports 64-bit Windows. Install Python 3.11 manually, then run setup again."
    }

    $installerName = "python-$PYTHON_INSTALLER_VERSION-amd64.exe"
    if ($arch -eq "ARM64") { $installerName = "python-$PYTHON_INSTALLER_VERSION-arm64.exe" }
    $url = "https://www.python.org/ftp/python/$PYTHON_INSTALLER_VERSION/$installerName"
    $downloadPath = Join-Path $env:TEMP $installerName

    Write-Host "Downloading: $url"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $downloadPath -UseBasicParsing

    if (-not (Test-Path $downloadPath)) {
        throw "Python installer could not be downloaded. Check internet connection."
    }

    $signature = Get-AuthenticodeSignature -FilePath $downloadPath
    if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notlike "*Python Software Foundation*") {
        Remove-Item $downloadPath -Force -ErrorAction SilentlyContinue
        throw "Downloaded Python installer signature is not valid. Installation was stopped for safety."
    }

    Write-Host "Running Python installer silently..."
    $args = @(
        "/quiet",
        "InstallAllUsers=1",
        "PrependPath=1",
        "Include_launcher=1",
        "Include_pip=1",
        "Include_test=0",
        "Shortcuts=0"
    )
    $installLog = Join-Path $env:TEMP "ANPR_python_install.log"
    $args += "/log"
    $args += $installLog
    $process = Start-Process -FilePath $downloadPath -ArgumentList $args -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        # 1603 commonly means the same per-user Python is already registered
        # while setup (running elevated) attempted an all-users installation.
        # Repair that registered installation before declaring failure.
        if ($process.ExitCode -eq 1603) {
            Write-Host "Python installation conflict detected (1603). Trying repair..." -ForegroundColor Yellow
            $repairLog = Join-Path $env:TEMP "ANPR_python_repair.log"
            $repairArgs = @("/quiet", "/repair", "/log", $repairLog)
            $repairProcess = Start-Process -FilePath $downloadPath -ArgumentList $repairArgs -Wait -PassThru
            if ($repairProcess.ExitCode -eq 0 -or $repairProcess.ExitCode -eq 3010) {
                Start-Sleep -Seconds 3
                $repaired = Find-SuitablePython
                if ($repaired) {
                    Remove-Item $downloadPath -Force -ErrorAction SilentlyContinue
                    return $repaired
                }
            }
            throw "Python installation/repair failed. Install exit: 1603, repair exit: $($repairProcess.ExitCode). Logs: $installLog and $repairLog"
        }
        throw "Python installer failed. Exit code: $($process.ExitCode). Log: $installLog"
    }
    Remove-Item $downloadPath -Force -ErrorAction SilentlyContinue

    Start-Sleep -Seconds 3
    $foundAfterInstall = Find-SuitablePython
    if (-not $foundAfterInstall) {
        throw "Python 3.11 was installed but could not be detected. Restart Windows and run setup again."
    }
    return $foundAfterInstall
}

function Ensure-SuitablePython {
    $python = Find-SuitablePython
    if ($python) { return $python }
    return Install-Python311
}

function Invoke-SelectedPython($PythonInfo, [string[]]$Arguments) {
    $args = @()
    if ($PythonInfo.Args) { $args += @($PythonInfo.Args) }
    $args += $Arguments
    & $PythonInfo.File @args
}

function Get-VenvVersion($VenvPython) {
    if (-not (Test-Path $VenvPython)) { return $null }
    try {
        $output = & $VenvPython -c "import sys, venv, ensurepip; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)+'.'+str(sys.version_info.micro))" 2>&1
        if ($LASTEXITCODE -ne 0) { return $null }
        return [version](($output | Select-Object -First 1).ToString().Trim())
    } catch {
        return $null
    }
}

function Get-Port8000Listeners {
    $netstat = Join-Path $env:SystemRoot "System32\netstat.exe"
    if (-not (Test-Path -LiteralPath $netstat -PathType Leaf)) {
        throw "netstat.exe was not found; port 8000 cannot be checked safely."
    }

    $process = $null
    try {
        $startInfo = New-Object System.Diagnostics.ProcessStartInfo
        $startInfo.FileName = $netstat
        $startInfo.Arguments = "-ano -p TCP"
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true

        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $startInfo
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($PROCESS_QUERY_TIMEOUT_SECONDS * 1000)) {
            try { $process.Kill() } catch {}
            try { [void]$process.WaitForExit(2000) } catch {}
            throw "netstat.exe did not finish within $PROCESS_QUERY_TIMEOUT_SECONDS seconds."
        }

        $output = $stdoutTask.GetAwaiter().GetResult()
        [void]$stderrTask.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) {
            throw "netstat.exe returned exit code $($process.ExitCode)."
        }
        $listeners = New-Object System.Collections.Generic.List[object]
        foreach ($line in ($output -split "\r?\n")) {
            $parts = @($line.Trim() -split "\s+")
            if ($parts.Count -lt 5 -or $parts[0] -ine "TCP") { continue }
            # A listening TCP row has a wildcard remote endpoint ending in :0.
            # Avoid localized state names by identifying that invariant shape.
            if ($parts[1] -notmatch '(?:^|:|\])8000$') { continue }
            if ($parts[2] -notmatch ':0$') { continue }
            [int]$ownerPid = 0
            if (-not [int]::TryParse($parts[-1], [ref]$ownerPid) -or $ownerPid -le 0) {
                continue
            }
            $listeners.Add(
                [pscustomobject]@{
                    LocalAddress = $parts[1]
                    LocalPort = 8000
                    OwningProcess = $ownerPid
                    State = "Listen"
                }
            )
        }
        return $listeners.ToArray()
    } catch {
        throw "Port 8000 check failed: $($_.Exception.Message)"
    } finally {
        if ($null -ne $process) { $process.Dispose() }
    }
}

function Test-AnprHealthIdentity {
    try {
        $health = Invoke-RestMethod `
            -Uri "$URL/health?t=$([guid]::NewGuid().ToString('N'))" `
            -UseBasicParsing `
            -TimeoutSec 2
        if ([string]$health.status -cne "ok") { return $false }
        if ([string]::IsNullOrWhiteSpace([string]$health.version)) { return $false }
        # New versions identify themselves explicitly. Legacy v1.0.7 did not,
        # so its exact command line is also verified before it can be stopped.
        return (
            [string]$health.service -ceq "anpr" -or
            [string]::IsNullOrWhiteSpace([string]$health.service)
        )
    } catch {
        return $false
    }
}

function Test-AnprBackendCommand($Process) {
    if ($null -eq $Process) { return $false }
    $commandLine = [string]$Process.CommandLine
    if ([string]::IsNullOrWhiteSpace($commandLine)) { return $false }
    if ([string]::IsNullOrWhiteSpace([string]$Process.ExecutablePath)) { return $false }
    try {
        if ([System.IO.Path]::GetFileName([string]$Process.ExecutablePath) -ine "python.exe") {
            return $false
        }
    } catch {
        return $false
    }

    $arguments = New-Object System.Collections.Generic.List[string]
    foreach ($match in [regex]::Matches($commandLine, '"([^"]*)"|(\S+)')) {
        if ($match.Groups[1].Success) {
            $arguments.Add($match.Groups[1].Value)
        } else {
            $arguments.Add($match.Groups[2].Value)
        }
    }

    $isWindowServer = (
        $arguments.Count -eq 10 -and
        $arguments[1] -ceq "-m" -and
        $arguments[2] -ceq "anpr.cli" -and
        $arguments[3] -ceq "window-server" -and
        $arguments[4] -ceq "--host" -and
        $arguments[5] -ceq "127.0.0.1" -and
        $arguments[6] -ceq "--port" -and
        $arguments[7] -ceq "8000" -and
        $arguments[8] -ceq "--pid-file" -and
        $arguments[9].Equals(
            "C:\ANPR_SYSTEM\data\backend.pid",
            [StringComparison]::OrdinalIgnoreCase
        )
    )
    $isLegacyServer = (
        $arguments.Count -eq 9 -and
        $arguments[1] -ceq "-m" -and
        $arguments[2] -ceq "uvicorn" -and
        $arguments[3] -ceq "anpr.api.app:create_app" -and
        $arguments[4] -ceq "--factory" -and
        $arguments[5] -ceq "--host" -and
        $arguments[6] -ceq "127.0.0.1" -and
        $arguments[7] -ceq "--port" -and
        $arguments[8] -ceq "8000"
    )

    # Some older releases invoked the venv console-script launcher directly:
    #   python.exe <project>\.venv\Scripts\uvicorn.exe anpr.api.app:create_app ...
    # Accept only that exact venv layout and ANPR endpoint. A generic uvicorn
    # process, another module, host or port remains unverified and is never stopped.
    $legacyLauncherIsTrusted = $false
    if ($arguments.Count -ge 2) {
        try {
            $launcherPath = [System.IO.Path]::GetFullPath($arguments[1])
            $scriptsDirectory = [System.IO.Directory]::GetParent($launcherPath)
            $venvDirectory = if ($null -ne $scriptsDirectory) {
                $scriptsDirectory.Parent
            } else {
                $null
            }
            $legacyLauncherIsTrusted = (
                [System.IO.Path]::GetFileName($launcherPath) -ceq "uvicorn.exe" -and
                $null -ne $scriptsDirectory -and
                $scriptsDirectory.Name -ceq "Scripts" -and
                $null -ne $venvDirectory -and
                $venvDirectory.Name -ceq ".venv"
            )
        } catch {
            $legacyLauncherIsTrusted = $false
        }
    }
    $isLegacyConsoleServer = (
        $arguments.Count -eq 8 -and
        $legacyLauncherIsTrusted -and
        $arguments[2] -ceq "anpr.api.app:create_app" -and
        $arguments[3] -ceq "--factory" -and
        $arguments[4] -ceq "--host" -and
        $arguments[5] -ceq "127.0.0.1" -and
        $arguments[6] -ceq "--port" -and
        $arguments[7] -ceq "8000"
    )
    return ($isWindowServer -or $isLegacyServer -or $isLegacyConsoleServer)
}

function Get-ExactAnprBackendProcesses {
    # Port dinlemese bile ANPR komut satırı hâlâ çalışan süreçleri bulur.
    # Silme öncesinde yalnızca bu tam komut biçimi güvenle durdurulabilir.
    try {
        return @(
            Get-CimInstance `
                -ClassName Win32_Process `
                -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
                -ErrorAction Stop |
                Where-Object { Test-AnprBackendCommand $_ }
        )
    } catch {
        throw "ANPR süreç listesi okunamadı; kurulum güvenlik için durduruldu."
    }
}

function Stop-VerifiedProcessHandle(
    [System.Diagnostics.Process]$Process,
    [DateTime]$ExpectedStartUtc
) {
    $targetPid = [int]$Process.Id
    try {
        $Process.Kill()
    } catch [System.InvalidOperationException] {
        return
    } catch [System.ComponentModel.Win32Exception] {
        # Some Python venv redirector processes can report Access Denied while
        # they are already exiting. Give that exact retained handle a brief
        # chance to finish before using Windows taskkill as a bounded fallback.
        Write-Host "Direct stop was denied for verified ANPR PID $targetPid; checking fallback..."
        for ($attempt = 0; $attempt -lt 8; $attempt++) {
            try {
                $Process.Refresh()
                if ($Process.HasExited) { return }
            } catch [System.ArgumentException] {
                return
            } catch [System.InvalidOperationException] {
                return
            }
            Start-Sleep -Milliseconds 250
        }

        $current = $null
        try {
            $current = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
            if ($null -eq $current) { return }
            [void]$current.Handle
            if (
                $current.StartTime.ToUniversalTime().ToFileTimeUtc() -ne
                $ExpectedStartUtc.ToUniversalTime().ToFileTimeUtc()
            ) {
                throw "Refusing fallback stop because PID $targetPid changed identity."
            }
            $currentCim = Get-CimInstance `
                -ClassName Win32_Process `
                -Filter "ProcessId = $targetPid" `
                -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
                -ErrorAction Stop
            if (-not (Test-AnprBackendCommand $currentCim)) {
                throw "Refusing fallback stop because PID $targetPid changed command."
            }

            $taskkill = Join-Path $env:SystemRoot "System32\taskkill.exe"
            if (-not (Test-Path -LiteralPath $taskkill -PathType Leaf)) {
                throw "taskkill.exe was not found."
            }
            Write-Host "Using bounded Windows fallback for verified ANPR PID $targetPid..."
            [void](Invoke-BoundedExecutable $taskkill @("/PID", "$targetPid", "/T", "/F"))
        } finally {
            if ($null -ne $current) { $current.Dispose() }
        }
    }

    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        try {
            $Process.Refresh()
            if ($Process.HasExited) { return }
        } catch [System.ArgumentException] {
            return
        } catch [System.InvalidOperationException] {
            return
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Verified ANPR process PID $targetPid did not exit within 10 seconds."
}

function Stop-VerifiedSnapshotProcess($SnapshotProcess) {
    # Süreç, tarama anındaki tam ANPR komutu ile doğrulandı. Ana süreç kapanırken
    # WMI komut satırı bilgisi kaybolabilir; bu yüzden aynı PID'nin başlangıç
    # zamanını ve elde tutulan OS tutamacını kontrol ederek kapatırız.
    if (-not (Test-AnprBackendCommand $SnapshotProcess)) {
        throw "Refusing to stop an unverified ANPR process snapshot."
    }

    $targetPid = [int]$SnapshotProcess.ProcessId
    $process = $null
    try {
        if ($SnapshotProcess.CreationDate -is [DateTime]) {
            $snapshotStart = ([DateTime]$SnapshotProcess.CreationDate).ToUniversalTime()
        } else {
            $snapshotStart = [System.Management.ManagementDateTimeConverter]::ToDateTime(
                [string]$SnapshotProcess.CreationDate
            ).ToUniversalTime()
        }
        $process = Get-Process -Id $targetPid -ErrorAction Stop
        [void]$process.Handle
        $currentStart = $process.StartTime.ToUniversalTime()
        # WMI ve Process API'si 100 ns çözünürlükte birkaç tick fark üretebilir.
        if ([Math]::Abs($currentStart.Ticks - $snapshotStart.Ticks) -ge 10) {
            throw "Refusing to stop changed process identity PID $targetPid."
        }
        Stop-VerifiedProcessHandle $process $currentStart
    } catch [System.ArgumentException] {
        # Süreç ana backend ile birlikte zaten sonlandıysa yapılacak iş yoktur.
        return
    } finally {
        if ($null -ne $process) { $process.Dispose() }
    }
}

function Stop-RemainingExactAnprProcesses {
    # The venv launcher and its base Python child can both carry the same exact
    # ANPR command. Port 8000 may disappear before either process has released
    # OpenCV DLLs, so process cleanup must never depend on the listener state.
    for ($pass = 0; $pass -lt 3; $pass++) {
        $remainingProcesses = @(Get-ExactAnprBackendProcesses)
        if ($remainingProcesses.Count -eq 0) { return }

        foreach ($remainingProcess in $remainingProcesses) {
            Stop-VerifiedSnapshotProcess $remainingProcess
        }
        Start-Sleep -Milliseconds 250
    }

    $remainingProcesses = @(Get-ExactAnprBackendProcesses)
    if ($remainingProcesses.Count -gt 0) {
        $remainingPids = ($remainingProcesses | Select-Object -ExpandProperty ProcessId) -join ", "
        throw "Old ANPR Python processes are still running (PID: $remainingPids)."
    }
}

function Stop-VerifiedProcessTree([int]$RootPid) {
    $snapshot = @(
        Get-CimInstance `
            -ClassName Win32_Process `
            -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
            -ErrorAction Stop
    )
    $root = $snapshot | Where-Object { [int]$_.ProcessId -eq $RootPid } | Select-Object -First 1
    if (-not (Test-AnprBackendCommand $root)) {
        throw "Refusing to stop unverified process PID $RootPid."
    }

    # The listener itself is sufficient to release port 8000. Do not kill every
    # descendant from a stale process snapshot. Capture and recheck creation time
    # so a recycled PID cannot inherit authorization from the earlier snapshot.
    $verifiedProcess = $null
    try {
        $verifiedProcess = Get-Process -Id $RootPid -ErrorAction Stop
        [void]$verifiedProcess.Handle
        $verifiedStartUtc = $verifiedProcess.StartTime.ToUniversalTime()
        $currentCim = Get-CimInstance `
            -ClassName Win32_Process `
            -Filter "ProcessId = $RootPid" `
            -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
            -ErrorAction Stop
        if (-not (Test-AnprBackendCommand $currentCim)) {
            throw "Refusing to stop changed process command PID $RootPid."
        }
        $currentStartUtc = $verifiedProcess.StartTime.ToUniversalTime()
        if ($currentStartUtc.Ticks -ne $verifiedStartUtc.Ticks) {
            throw "Refusing to stop changed process identity PID $RootPid."
        }
        # Kill through the same retained Process object whose handle and
        # creation time were checked. The bounded fallback revalidates both
        # identity and exact ANPR command before it can use taskkill.
        Stop-VerifiedProcessHandle $verifiedProcess $currentStartUtc
    } finally {
        if ($null -ne $verifiedProcess) { $verifiedProcess.Dispose() }
    }
}

function Stop-AnprBackend {
    Write-Step "Stopping old ANPR backend and old scheduled task"

    Remove-LegacyAnprScheduledTask
    Write-Host "Closing old ANPR application windows..."

    # Close only browser/controller processes tied to the installed ANPR paths.
    # The final dashboard WebSocket disconnect gives the new backend a chance
    # to run its normal camera, queue and database shutdown sequence.
    try {
        Get-CimInstance `
            -ClassName Win32_Process `
            -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
            -ErrorAction Stop |
            Where-Object {
                $commandLine = [string]$_.CommandLine
                $commandLine.IndexOf(
                    "C:\ANPR_SYSTEM\data\browser-profile",
                    [StringComparison]::OrdinalIgnoreCase
                ) -ge 0 -or
                $commandLine.IndexOf(
                    "C:\ANPR_SYSTEM\installer\windows\start_anpr_windows.ps1",
                    [StringComparison]::OrdinalIgnoreCase
                ) -ge 0
            } |
            ForEach-Object {
                Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
            }
    } catch {}

    Write-Host "Waiting up to $OLD_BACKEND_GRACE_SECONDS seconds for a clean backend shutdown..."
    for ($attempt = 0; $attempt -lt $OLD_BACKEND_GRACE_SECONDS; $attempt++) {
        if ((Get-Port8000Listeners).Count -eq 0) {
            break
        }
        Write-Host "  Shutdown wait: $($attempt + 1)/$OLD_BACKEND_GRACE_SECONDS"
        Start-Sleep -Seconds 1
    }

    $listeners = @(Get-Port8000Listeners)
    if ($listeners.Count -gt 0) {
        Write-Host "The old backend is still listening; verifying its exact command before stopping it..."
        $ownerIds = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
        foreach ($ownerId in $ownerIds) {
            $process = Get-CimInstance `
                -ClassName Win32_Process `
                -Filter "ProcessId = $([int]$ownerId)" `
                -OperationTimeoutSec $PROCESS_QUERY_TIMEOUT_SECONDS `
                -ErrorAction SilentlyContinue
            if (-not (Test-AnprBackendCommand $process)) {
                throw "Port 8000 is owned by an unverified process (PID $ownerId). It was not stopped."
            }
            Stop-VerifiedProcessTree ([int]$ownerId)
        }
    }

    Start-Sleep -Milliseconds 500
    $remaining = @(Get-Port8000Listeners)
    if ($remaining.Count -gt 0) {
        $remainingPids = ($remaining | Select-Object -ExpandProperty OwningProcess -Unique) -join ", "
        throw "Port 8000 is still in use (PID: $remainingPids). Setup will not stop an unknown process."
    }

    # Always perform this check, including when the port closed between two
    # listener probes. A stopped Uvicorn server can leave its Python interpreter
    # alive briefly while an OpenCV camera call is finishing.
    Stop-RemainingExactAnprProcesses
    Write-Host "Old ANPR backend cleanup completed." -ForegroundColor Green
}

function Remove-AnprDesktopAndStartupArtifacts {
    Write-Step "Removing old ANPR shortcuts and auto-start entries"

    $shortcutFolders = @(
        [Environment]::GetFolderPath([Environment+SpecialFolder]::Desktop),
        [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup),
        (Join-Path $env:USERPROFILE "Desktop"),
        (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"),
        (Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\StartUp")
    )
    if ($env:OneDrive) {
        $shortcutFolders += (Join-Path $env:OneDrive "Desktop")
    }
    if ($env:PUBLIC) {
        $shortcutFolders += (Join-Path $env:PUBLIC "Desktop")
    }

    foreach ($folder in ($shortcutFolders | Select-Object -Unique)) {
        if (-not $folder -or -not (Test-Path -LiteralPath $folder)) { continue }
        foreach ($pattern in @("Plaka Tespit Sistemi*.lnk", "Plaka Tespit Sistemi*.url", "ANPR*.lnk", "ANPR*.url")) {
            Get-ChildItem -LiteralPath $folder -Filter $pattern -Force -ErrorAction SilentlyContinue |
                Remove-Item -Force -ErrorAction SilentlyContinue
        }
    }

    # Current and historical installers use the exact task name removed above.
    # Avoid an unbounded Get-ScheduledTask enumeration on damaged Task Scheduler
    # installations; startup shortcuts are removed independently in this function.
    Remove-LegacyAnprScheduledTask
}

function Backup-DatabaseFiles {
    $backupDir = Join-Path $env:TEMP ("ANPR_BACKUP_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

    # A reinstall is intentionally clean. Preserve only the application
    # database and SQLite transaction sidecars; every other old file is removed.
    $items = @(
        @{ Source = (Join-Path $INSTALL_DIR "data\anpr.db"); Name = "anpr.db" },
        @{ Source = (Join-Path $INSTALL_DIR "data\anpr.db-wal"); Name = "anpr.db-wal" },
        @{ Source = (Join-Path $INSTALL_DIR "data\anpr.db-shm"); Name = "anpr.db-shm" }
    )

    foreach ($item in $items) {
        if (Test-Path $item.Source) {
            Copy-Item $item.Source (Join-Path $backupDir $item.Name) -Force
        }
    }

    return $backupDir
}

function Restore-DatabaseFiles($backupDir, [string]$RemoteSyncUrl) {
    New-Item -ItemType Directory -Force -Path "$INSTALL_DIR\config" | Out-Null
    New-Item -ItemType Directory -Force -Path "$INSTALL_DIR\data" | Out-Null

    $backupDb = Join-Path $backupDir "anpr.db"
    $cameraConfig = "$INSTALL_DIR\config\camera_sources.json"

    if (-not (Test-Path -LiteralPath $cameraConfig)) {
        Write-Utf8NoBomAtomic $cameraConfig @("{", '  "rtsp_sources": []', "}")
    } elseif (-not (Test-CameraConfig $cameraConfig)) {
        throw "The packaged camera_sources.json is invalid. Backup: $backupDir"
    }

    if (Test-Path $backupDb) {
        Copy-Item $backupDb "$INSTALL_DIR\data\anpr.db" -Force
    }
    foreach ($sidecarName in @("anpr.db-wal", "anpr.db-shm")) {
        $sidecarBackup = Join-Path $backupDir $sidecarName
        if (Test-Path $sidecarBackup) {
            Copy-Item $sidecarBackup (Join-Path "$INSTALL_DIR\data" $sidecarName) -Force
        }
    }

    # Generate a fresh environment from the packaged template. Old settings are
    # deliberately not restored during a clean reinstall.
    Write-AnprEnvironment $null "$INSTALL_DIR\.env" $RemoteSyncUrl
}

function Clear-SourceTransientArtifacts {
    Write-Step "Cleaning transient files from the setup source"

    $resolvedSource = [System.IO.Path]::GetFullPath($SOURCE_DIR).TrimEnd('\')
    $resolvedInstall = [System.IO.Path]::GetFullPath($INSTALL_DIR).TrimEnd('\')
    if ($resolvedSource -ieq $resolvedInstall) {
        throw "Safety check refused to clean the active installation as setup source."
    }

    # Exact, project-owned transient paths only. The canonical SQLite database
    # and its WAL/SHM sidecars are deliberately not in this list.
    $exactTargets = @(
        (Join-Path $SOURCE_DIR ".pytest_cache"),
        (Join-Path $SOURCE_DIR ".ruff_cache"),
        (Join-Path $SOURCE_DIR ".env"),
        (Join-Path $SOURCE_DIR "_anpr_readonly.db"),
        (Join-Path $SOURCE_DIR "_camera_snapshot.jpg"),
        (Join-Path $SOURCE_DIR "_camera_snapshot_4433.jpg"),
        (Join-Path $SOURCE_DIR "3344.png"),
        (Join-Path $SOURCE_DIR "4433.png"),
        (Join-Path $SOURCE_DIR "debug.log"),
        (Join-Path $SOURCE_DIR "config\runtime_configuration.json"),
        (Join-Path $SOURCE_DIR "data\browser-profile"),
        (Join-Path $SOURCE_DIR "data\backend.pid"),
        (Join-Path $SOURCE_DIR "data\backend.starting.json"),
        (Join-Path $SOURCE_DIR "logs")
    )
    foreach ($target in $exactTargets) {
        if (Test-Path -LiteralPath $target) {
            Remove-Item -LiteralPath $target -Recurse -Force
        }
    }

    foreach ($codeRoot in @(
        (Join-Path $SOURCE_DIR "src"),
        (Join-Path $SOURCE_DIR "tests")
    )) {
        if (-not (Test-Path -LiteralPath $codeRoot -PathType Container)) { continue }
        Get-ChildItem -LiteralPath $codeRoot -Recurse -Force -Directory -Filter "__pycache__" |
            Remove-Item -Recurse -Force
        Get-ChildItem -LiteralPath $codeRoot -Recurse -Force -File |
            Where-Object { $_.Extension -in @(".pyc", ".pyo") } |
            Remove-Item -Force
    }

    # A clean install must never inherit camera URLs or passwords from the
    # extracted setup folder.
    $sourceCameraConfig = Join-Path $SOURCE_DIR "config\camera_sources.json"
    Write-Utf8NoBomAtomic $sourceCameraConfig @("{", '  "rtsp_sources": []', "}")
}

function Clear-OldCodeFiles {
    Write-Step "Cleaning old ANPR code files"

    $targets = @(
        "src", "installer", "ANPR_BASLAT_WINDOWS.bat", "ANPR_KURULUM_WINDOWS.bat",
        "ANPR_KURULUM_NOTU.txt", "KULLANIM_KILAVUZU.txt", "GUVENLIK_NOTU.txt",
        "README.md", "CHANGELOG.md", "SECURITY.md", "KVKK_AYDINLATMA_METNI.md",
        "pyproject.toml", "requirements.txt", ".env.example", "*.egg-info"
    )

    foreach ($target in $targets) {
        Get-ChildItem -Path $INSTALL_DIR -Force -Name $target -ErrorAction SilentlyContinue | ForEach-Object {
            $path = Join-Path $INSTALL_DIR $_
            Remove-Item $path -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    Get-ChildItem -Path $INSTALL_DIR -Recurse -Force -Include "__pycache__", "*.pyc", "*.pyo", "*.egg-info" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "=========================================="
Write-Host "$APP_NAME - Windows Setup / Update v$RELEASE_VERSION"
Write-Host "=========================================="
Write-Host "Source:  $SOURCE_DIR"
Write-Host "Install: $INSTALL_DIR"

if ([System.IO.Path]::GetFullPath($SOURCE_DIR).TrimEnd('\') -ieq [System.IO.Path]::GetFullPath($INSTALL_DIR).TrimEnd('\')) {
    throw "Do not run setup from C:\ANPR_SYSTEM. Extract the ZIP to Desktop or another folder, then run ANPR_KURULUM_WINDOWS.bat."
}

if (-not (Get-Command robocopy -ErrorAction SilentlyContinue)) {
    throw "robocopy was not found. Windows system files may be damaged."
}

$sourceRuntimePython = Join-Path $SOURCE_DIR "runtime\python\python.exe"
$sourceVcRedist = Join-Path $SOURCE_DIR "runtime\prerequisites\VC_redist.x64.exe"
$bundledVcDllNames = @(
    "concrt140.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcomp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll"
)
$requiredOfflineFiles = @(
    $sourceRuntimePython,
    $sourceVcRedist,
    (Join-Path $SOURCE_DIR "assets\models\yolo-v9-t-384-license-plates-end2end.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\yolov9t-384-original.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\yolov9t-960-egitilmis.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\V1_best.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\V2_best.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\V2_loss_best.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\cct_s_v2_global.onnx"),
    (Join-Path $SOURCE_DIR "assets\models\cct_s_v2_global_plate_config.yaml")
)
foreach ($bundledVcDllName in $bundledVcDllNames) {
    $requiredOfflineFiles += Join-Path $SOURCE_DIR "runtime\python\$bundledVcDllName"
}
foreach ($requiredOfflineFile in $requiredOfflineFiles) {
    if (-not (Test-Path -LiteralPath $requiredOfflineFile -PathType Leaf)) {
        throw "Offline setup payload is incomplete: $requiredOfflineFile"
    }
}

if (-not [Environment]::Is64BitOperatingSystem) {
    throw "This offline ANPR package requires 64-bit Windows 10 or Windows 11."
}

function Test-BundledAnprRuntime {
    $oldErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $sourceRuntimePython -s -c "import anpr, cv2, fastapi, numpy, onnxruntime; from anpr.detector.fast_alpr import FastAlprDetector; from anpr.ocr.fast_plate import FastPlateOcr; FastAlprDetector(); FastPlateOcr(device='cpu'); print('Bundled runtime/models OK:', anpr.__version__)"
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $oldErrorActionPreference
    }
}

Write-Step "Verifying bundled offline runtime"
if (-not (Test-BundledAnprRuntime)) {
    Write-Step "Repairing Microsoft C++ runtime from the offline package"
    $vcSignature = Get-AuthenticodeSignature -LiteralPath $sourceVcRedist
    if (
        $vcSignature.Status -ne [System.Management.Automation.SignatureStatus]::Valid -or
        $null -eq $vcSignature.SignerCertificate -or
        $vcSignature.SignerCertificate.Subject -notmatch "O=Microsoft Corporation"
    ) {
        throw "Bundled Microsoft C++ installer signature is invalid. No installation was changed."
    }

    $vcLog = Join-Path $env:TEMP "ANPR_vc_redist_install.log"
    $vcProcess = Start-Process `
        -FilePath $sourceVcRedist `
        -ArgumentList @("/install", "/quiet", "/norestart", "/log", "`"$vcLog`"") `
        -Wait `
        -PassThru
    Write-Host "Microsoft C++ runtime installer exit code: $($vcProcess.ExitCode)"

    if (-not (Test-BundledAnprRuntime)) {
        throw (
            "Bundled offline runtime verification failed after Microsoft C++ repair. " +
            "VC exit code: $($vcProcess.ExitCode). Log: $vcLog. " +
            "No existing ANPR installation was changed."
        )
    }
}

Stop-AnprBackend
Remove-AnprDesktopAndStartupArtifacts
$backupDir = Backup-DatabaseFiles
$remoteSyncUrl = Read-RemoteSyncUrl
Clear-SourceTransientArtifacts

Write-Step "Removing the complete old installation"
$resolvedInstallDir = [System.IO.Path]::GetFullPath($INSTALL_DIR).TrimEnd('\')
if ($resolvedInstallDir -ine "C:\ANPR_SYSTEM") {
    throw "Safety check refused to delete an unexpected install directory: $resolvedInstallDir"
}
if (Test-Path -LiteralPath $resolvedInstallDir) {
    $oldInstallRemoved = $false
    for ($removeAttempt = 0; $removeAttempt -lt 5; $removeAttempt++) {
        try {
            Remove-Item -LiteralPath $resolvedInstallDir -Recurse -Force
            $oldInstallRemoved = $true
            break
        } catch {
            if ($removeAttempt -ge 4) { throw }

            # Recheck only the exact ANPR command; never terminate unrelated
            # Python applications merely because a file could not be removed.
            Stop-RemainingExactAnprProcesses
            Start-Sleep -Seconds 1
        }
    }
    if (-not $oldInstallRemoved) {
        throw "The old ANPR installation could not be removed."
    }
}

Write-Step "Preparing fresh folders"
New-Item -ItemType Directory -Force -Path $INSTALL_DIR | Out-Null
New-Item -ItemType Directory -Force -Path "$INSTALL_DIR\data" | Out-Null
New-Item -ItemType Directory -Force -Path "$INSTALL_DIR\config" | Out-Null
New-Item -ItemType Directory -Force -Path "$INSTALL_DIR\logs" | Out-Null

Write-Step "Copying new v$RELEASE_VERSION files"
$robocopyArgs = @(
    $SOURCE_DIR,
    $INSTALL_DIR,
    "/E",
    "/XD", ".venv", "__pycache__", ".git", "data", "logs", "dist", ".pytest_cache", ".ruff_cache",
    "/XF", ".env", "anpr.db", "*.pyc", "*.pyo", "*.log",
    "_anpr_readonly.db", "_camera_snapshot*.jpg", "3344.png", "4433.png",
    "/NFL", "/NDL", "/NJH", "/NJS", "/NP"
)
& robocopy @robocopyArgs | Out-Null
$copyCode = $LASTEXITCODE
if ($copyCode -gt 7) {
    throw "File copy failed. Robocopy code: $copyCode"
}
$global:LASTEXITCODE = 0

# Restore only the persistent SQLite database; all other state is fresh.
Restore-DatabaseFiles $backupDir $remoteSyncUrl

Write-Step "Granting runtime folder access to the desktop user"
foreach ($runtimePath in @(
    "$INSTALL_DIR\config",
    "$INSTALL_DIR\data",
    "$INSTALL_DIR\logs"
)) {
    Grant-CurrentUserModify $runtimePath
}

Set-Location $INSTALL_DIR

Write-Step "Verifying offline application, models and writable runtime files"
$runtimePython = "$INSTALL_DIR\runtime\python\python.exe"
if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
    throw "Bundled Python runtime was not installed: $runtimePython"
}
& $runtimePython -s -c "import json; from pathlib import Path; import anpr; from anpr.api.app import create_app; from anpr.detector.fast_alpr import FastAlprDetector; from anpr.ocr.fast_plate import FastPlateOcr; p=Path(r'$INSTALL_DIR\config\camera_sources.json'); json.loads(p.read_text(encoding='utf-8-sig')); probe=p.parent/'.anpr_write_test'; probe.write_text('ok', encoding='utf-8'); probe.unlink(); FastAlprDetector(); FastPlateOcr(device='cpu'); create_app(); print('ANPR offline preflight OK:', anpr.__version__)"
if ($LASTEXITCODE -ne 0) { throw "ANPR preflight check failed." }

Write-Step "Creating desktop shortcut"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTALL_DIR\installer\windows\create_shortcut_windows.ps1"

Write-Step "Removing old Windows auto-start task"
$startScript = "$INSTALL_DIR\installer\windows\start_anpr_windows.ps1"
Remove-LegacyAnprScheduledTask

Write-Step "Starting backend and application window"
& powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "$startScript"
if ($LASTEXITCODE -ne 0) {
    throw "Window-bound backend launcher failed. See C:\ANPR_SYSTEM\logs\launcher.log"
}

Write-Step "Checking backend identity and window connection"
$ok = $false
$verifiedInstanceId = ""
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    try {
        $health = Invoke-RestMethod `
            -Uri "$URL/health?t=$([guid]::NewGuid().ToString('N'))" `
            -UseBasicParsing `
            -TimeoutSec 2
        $parsedInstanceId = [guid]::Empty
        $instanceIdIsCanonical = (
            [guid]::TryParse([string]$health.instance_id, [ref]$parsedInstanceId) -and
            [string]$health.instance_id -ceq $parsedInstanceId.ToString()
        )
        if (
            [string]$health.status -ceq "ok" -and
            [string]$health.version -ceq $RELEASE_VERSION -and
            [string]$health.service -ceq "anpr" -and
            $health.window_bound -is [bool] -and
            [bool]$health.window_bound -and
            $instanceIdIsCanonical -and
            [int]$health.active_windows -ge 1 -and
            $health.shutting_down -is [bool] -and
            -not [bool]$health.shutting_down
        ) {
            $verifiedInstanceId = [string]$health.instance_id
            $ok = $true
            break
        }
    } catch {}
}

if ($ok) {
    try {
        $versionResponse = Invoke-WebRequest -Uri "$URL/version?t=$(Get-Random)" -UseBasicParsing -TimeoutSec 3
        Write-Host "Version endpoint: $($versionResponse.Content)" -ForegroundColor Green
    } catch {}
    Write-Host "System ready: $URL" -ForegroundColor Green
    Write-Host "Window connection verified: $verifiedInstanceId" -ForegroundColor Green
    # Keep the recovery copy until backend identity and a real dashboard
    # WebSocket have both been verified.
    Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "Backend did not answer. Check log files:" -ForegroundColor Red
    Write-Host "$INSTALL_DIR\logs\backend.log"
    Write-Host "$INSTALL_DIR\logs\backend_error.log"
    Write-Host "Recovery backup was preserved at: $backupDir" -ForegroundColor Yellow
    throw "System health check failed. The application window was not opened."
}

Write-Host ""
Write-Host "Setup/update completed. Installed version: v$RELEASE_VERSION" -ForegroundColor Green
Write-Host "Use the desktop shortcut: Plaka Tespit Sistemi"

# Native commands used during setup can leave a non-zero LASTEXITCODE behind
# even though every required setup step completed successfully.  Return an
# explicit success code so the parent BAT does not report a false elevation
# failure after a successful installation.
$global:LASTEXITCODE = 0
exit 0
