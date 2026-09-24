param(
    [switch]$NoBrowser
)

# Starts the window-bound ANPR backend and opens its dedicated app window.
# The backend owns the window lifecycle through its authenticated WebSocket;
# this launcher does not remain resident after the browser has been started.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$SCRIPT_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$APP_DIR = (Resolve-Path (Join-Path $SCRIPT_DIR "..\..")).Path
$URL = "http://127.0.0.1:8000"
$RELEASE_VERSION = "1.0.7"
$DATA_DIR = Join-Path $APP_DIR "data"
$LOG_DIR = Join-Path $APP_DIR "logs"
$LOG_FILE = Join-Path $LOG_DIR "backend.log"
$ERR_FILE = Join-Path $LOG_DIR "backend_error.log"
$LAUNCHER_LOG_FILE = Join-Path $LOG_DIR "launcher.log"
$PID_FILE = Join-Path $DATA_DIR "backend.pid"
$STARTUP_CLAIM_FILE = Join-Path $DATA_DIR "backend.starting.json"
$STARTUP_ATTEMPTS = 3
$STARTUP_TIMEOUT_SECONDS = 600
$PID_PUBLISH_TIMEOUT_SECONDS = 10
$START_MUTEX_TIMEOUT_MILLISECONDS = 10000
$START_MUTEX_NAME = "Global\ANPR_WindowServer_Start_1_0_7"
$WINDOW_OPEN_MUTEX_TIMEOUT_MILLISECONDS = 20000
$WINDOW_OPEN_MUTEX_NAME = "Global\ANPR_Window_Open_1_0_7"
$script:pythonExe = $null
$script:allowedPythonExecutables = @()
$script:launcherIdentity = $null

function Initialize-AnprPortableEnvironment {
    # The copied folder is always authoritative. This deliberately overrides
    # stale C:\ANPR_SYSTEM paths inherited from another installation or copied
    # inside an old .env file, while leaving user-tunable settings untouched.
    $env:ANPR_APP_ROOT = $APP_DIR
    $env:ANPR_DATABASE_URL = "sqlite+aiosqlite:///./data/anpr.db"

    foreach ($requiredDirectory in @($DATA_DIR, $LOG_DIR, (Join-Path $APP_DIR "config"))) {
        New-Item -ItemType Directory -Force -Path $requiredDirectory | Out-Null
    }

    # Fresh portable copies have no .env. Keep their plate hashing key beside
    # the database so it remains stable across restarts and folder moves.
    $configuredPepper = [string]$env:ANPR_PLATE_HMAC_PEPPER
    $envFile = Join-Path $APP_DIR ".env"
    if ([string]::IsNullOrWhiteSpace($configuredPepper) -and
        (Test-Path -LiteralPath $envFile -PathType Leaf)) {
        foreach ($line in [System.IO.File]::ReadAllLines($envFile)) {
            if ($line -match '^\s*ANPR_PLATE_HMAC_PEPPER\s*=(.*)$') {
                $configuredPepper = $Matches[1].Trim()
                break
            }
        }
    }
    if ($configuredPepper.Length -lt 32) {
        $portablePepperFile = Join-Path $DATA_DIR "portable_hmac_pepper"
        if (Test-Path -LiteralPath $portablePepperFile -PathType Leaf) {
            $configuredPepper = [System.IO.File]::ReadAllText(
                $portablePepperFile,
                [System.Text.Encoding]::ASCII
            ).Trim()
        }
        if ($configuredPepper.Length -lt 32) {
            $configuredPepper = New-AnprSecret
            [System.IO.File]::WriteAllText(
                $portablePepperFile,
                $configuredPepper,
                [System.Text.Encoding]::ASCII
            )
        }
        $env:ANPR_PLATE_HMAC_PEPPER = $configuredPepper
    }

    $cameraConfig = Join-Path $APP_DIR "config\camera_sources.json"
    if (-not (Test-Path -LiteralPath $cameraConfig -PathType Leaf)) {
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText(
            $cameraConfig,
            "{`n  `"rtsp_sources`": []`n}`n",
            $utf8NoBom
        )
    }

    $requiredPayload = @(
        (Join-Path $APP_DIR "runtime\python\python.exe"),
        (Join-Path $APP_DIR "runtime\python\python311.dll"),
        (Join-Path $APP_DIR "assets\models\yolo-v9-t-384-license-plates-end2end.onnx"),
        (Join-Path $APP_DIR "assets\models\yolov9t-384-original.onnx"),
        (Join-Path $APP_DIR "assets\models\yolov9t-960-egitilmis.onnx"),
        (Join-Path $APP_DIR "assets\models\V1_best.onnx"),
        (Join-Path $APP_DIR "assets\models\V2_best.onnx"),
        (Join-Path $APP_DIR "assets\models\V2_loss_best.onnx"),
        (Join-Path $APP_DIR "assets\models\cct_s_v2_global.onnx"),
        (Join-Path $APP_DIR "assets\models\cct_s_v2_global_plate_config.yaml"),
        (Join-Path $APP_DIR "src\anpr\__init__.py")
    )
    $missingPayload = @(
        $requiredPayload |
            Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) }
    )
    if ($missingPayload.Count -gt 0) {
        $missingNames = @(
            $missingPayload | ForEach-Object {
                $_.Substring($APP_DIR.Length).TrimStart("\")
            }
        )
        throw (
            "The portable ANPR folder is incomplete. Missing: " +
            ($missingNames -join ", ") +
            ". Extract the complete release ZIP; internet access cannot replace these files."
        )
    }
}

function Write-LauncherLog([string]$Message) {
    try {
        New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null
        $timestamp = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
        Add-Content -LiteralPath $LAUNCHER_LOG_FILE -Value "$timestamp $Message" -Encoding UTF8
    } catch {}
}

function Show-AnprError([string]$Message) {
    Write-LauncherLog "ERROR: $Message"
    if ($NoBrowser) { return }

    try {
        $shell = New-Object -ComObject WScript.Shell
        [void]$shell.Popup(
            "$Message`r`n`r`nLog: $LAUNCHER_LOG_FILE",
            0,
            "Plaka Tespit Sistemi",
            16
        )
    } catch {}
}

function Show-AnprActiveSessionMessage {
    $message = (
        ([char]0x015E) + "u an aktif bir oturum var.`r`n" +
        "Ayn" + ([char]0x0131) +
        " anda birden fazla Plaka Tespit Sistemi penceresi kullanamazs" +
        ([char]0x0131) + "n" + ([char]0x0131) + "z."
    )
    Write-LauncherLog "A second dashboard window request was blocked."
    if ($NoBrowser) { return }

    try {
        $shell = New-Object -ComObject WScript.Shell
        # 64 = information icon. Popup has one OK button by default.
        [void]$shell.Popup(
            $message,
            0,
            "Plaka Tespit Sistemi",
            64
        )
    } catch {}
}

function ConvertFrom-AnprJson([string]$Content) {
    if ([string]::IsNullOrWhiteSpace($Content)) { return $null }
    try {
        return ($Content | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Test-AnprServer([string]$ExpectedInstanceId = "") {
    if ([string]::IsNullOrWhiteSpace($ExpectedInstanceId)) { return $false }
    try {
        $nonce = [guid]::NewGuid().ToString("N")
        $healthResponse = Invoke-WebRequest `
            -Uri "$URL/health?t=$nonce" `
            -UseBasicParsing `
            -TimeoutSec 2
        $health = ConvertFrom-AnprJson $healthResponse.Content
        if ($null -eq $health) { return $false }
        if ([string]$health.status -cne "ok") { return $false }
        if ([string]$health.version -cne $RELEASE_VERSION) { return $false }
        if ([string]$health.service -cne "anpr") { return $false }
        if ($health.window_bound -isnot [bool] -or -not [bool]$health.window_bound) {
            return $false
        }
        if ($health.shutting_down -isnot [bool] -or [bool]$health.shutting_down) {
            return $false
        }

        $healthInstanceId = [string]$health.instance_id
        $parsedHealthInstanceId = [guid]::Empty
        if (-not [guid]::TryParse($healthInstanceId, [ref]$parsedHealthInstanceId)) {
            return $false
        }
        if ($healthInstanceId -cne $parsedHealthInstanceId.ToString()) { return $false }
        if ($healthInstanceId -cne $ExpectedInstanceId) {
            return $false
        }

        $versionResponse = Invoke-WebRequest `
            -Uri "$URL/version?t=$nonce" `
            -UseBasicParsing `
            -TimeoutSec 2
        $version = ConvertFrom-AnprJson $versionResponse.Content
        if ($null -eq $version) { return $false }
        return ([string]$version.version -ceq $RELEASE_VERSION)
    } catch {
        return $false
    }
}

function Get-AnprActiveWindowCount([string]$ExpectedInstanceId) {
    if ([string]::IsNullOrWhiteSpace($ExpectedInstanceId)) { return $null }
    try {
        $nonce = [guid]::NewGuid().ToString("N")
        $healthResponse = Invoke-WebRequest `
            -Uri "$URL/health?t=$nonce" `
            -UseBasicParsing `
            -TimeoutSec 2
        $health = ConvertFrom-AnprJson $healthResponse.Content
        if ($null -eq $health) { return $null }
        if ([string]$health.status -cne "ok") { return $null }
        if ([string]$health.version -cne $RELEASE_VERSION) { return $null }
        if ([string]$health.service -cne "anpr") { return $null }
        if ($health.window_bound -isnot [bool] -or -not [bool]$health.window_bound) {
            return $null
        }
        if ($health.shutting_down -isnot [bool] -or [bool]$health.shutting_down) {
            return $null
        }
        if ([string]$health.instance_id -cne $ExpectedInstanceId) { return $null }

        $activeWindows = 0
        if (-not [int]::TryParse(
            [string]$health.active_windows,
            [ref]$activeWindows
        )) {
            return $null
        }
        if ($activeWindows -lt 0) { return $null }
        return $activeWindows
    } catch {
        return $null
    }
}

function Test-AnprPortInUse {
    try {
        $listeners = @(
            Get-NetTCPConnection `
                -LocalPort 8000 `
                -State Listen `
                -ErrorAction SilentlyContinue
        )
        if ($listeners.Count -gt 0) { return $true }
    } catch {}

    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $client.Connect("127.0.0.1", 8000)
        return $true
    } catch {
        return $false
    } finally {
        if ($null -ne $client) { $client.Dispose() }
    }
}

function Get-AnprPythonExecutable {
    $runtimePython = Join-Path $APP_DIR "runtime\python\python.exe"
    if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
        throw "Bundled ANPR Python runtime was not found: $runtimePython"
    }

    $runtimePython = [System.IO.Path]::GetFullPath($runtimePython)
    $allowed = New-Object System.Collections.Generic.List[string]
    $allowed.Add($runtimePython)
    $script:allowedPythonExecutables = $allowed.ToArray()
    return $runtimePython
}

function New-AnprSecret {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
    } finally {
        $generator.Dispose()
    }
    return ([BitConverter]::ToString($bytes)).Replace("-", "").ToLowerInvariant()
}

function New-AnprProcessIdentity($Process) {
    if ($null -eq $Process) { return $null }
    try {
        $startUtc = $Process.StartTime.ToUniversalTime()
        return [pscustomobject]@{
            Pid = [int]$Process.Id
            StartUtc = $startUtc
        }
    } catch {
        return $null
    }
}

function Get-AnprProcessIdentity([int]$ProcessId) {
    if ($ProcessId -le 0) { return $null }
    try {
        $process = Get-Process -Id $ProcessId -ErrorAction Stop
        return New-AnprProcessIdentity $process
    } catch {
        return $null
    }
}

function Test-AnprIdentityAlive($Identity) {
    if ($null -eq $Identity) { return $false }
    try {
        $process = Get-Process -Id ([int]$Identity.Pid) -ErrorAction Stop
        $currentStart = $process.StartTime.ToUniversalTime()
        $expectedStart = ([DateTime]$Identity.StartUtc).ToUniversalTime()
        return ($currentStart.ToFileTimeUtc() -eq $expectedStart.ToFileTimeUtc())
    } catch {
        return $false
    }
}

function Test-AnprSameIdentity($First, $Second) {
    if ($null -eq $First -or $null -eq $Second) { return $false }
    if ([int]$First.Pid -ne [int]$Second.Pid) { return $false }
    $firstStart = ([DateTime]$First.StartUtc).ToUniversalTime()
    $secondStart = ([DateTime]$Second.StartUtc).ToUniversalTime()
    return ($firstStart.ToFileTimeUtc() -eq $secondStart.ToFileTimeUtc())
}

function Get-AnprSnapshotStartUtc($SnapshotProcess) {
    if ($null -eq $SnapshotProcess -or $null -eq $SnapshotProcess.CreationDate) {
        return $null
    }
    try {
        if ($SnapshotProcess.CreationDate -is [DateTime]) {
            return ([DateTime]$SnapshotProcess.CreationDate).ToUniversalTime()
        }
        return [System.Management.ManagementDateTimeConverter]::ToDateTime(
            [string]$SnapshotProcess.CreationDate
        ).ToUniversalTime()
    } catch {
        return $null
    }
}

function Test-AnprSnapshotStartMatchesIdentity([DateTime]$SnapshotStart, [DateTime]$IdentityStart) {
    # Win32_Process.CreationDate is transported with microsecond precision, while
    # Get-Process exposes the underlying FILETIME in 100-nanosecond ticks. Compare
    # only within that unavoidable 0..9 tick truncation window. Claim/PID identities
    # still use exact FILETIME equality, and every process is checked again before stop.
    try {
        $snapshotTicks = $SnapshotStart.ToUniversalTime().ToFileTimeUtc()
        $identityTicks = $IdentityStart.ToUniversalTime().ToFileTimeUtc()
        return ([Math]::Abs([decimal]$snapshotTicks - [decimal]$identityTicks) -lt 10)
    } catch {
        return $false
    }
}

function Test-AnprWindowServerCommand($CimProcess) {
    if ($null -eq $CimProcess) { return $false }
    $commandLine = [string]$CimProcess.CommandLine
    if ([string]::IsNullOrWhiteSpace($commandLine)) { return $false }

    $actualPython = $null
    if ([string]::IsNullOrWhiteSpace([string]$CimProcess.ExecutablePath)) { return $false }
    try {
        $actualPython = [System.IO.Path]::GetFullPath([string]$CimProcess.ExecutablePath)
    } catch {
        return $false
    }

    $executableMatches = $false
    foreach ($allowedPython in $script:allowedPythonExecutables) {
        if ([string]::IsNullOrWhiteSpace([string]$allowedPython)) { continue }
        if ($actualPython.Equals(
            [System.IO.Path]::GetFullPath($allowedPython),
            [StringComparison]::OrdinalIgnoreCase
        )) {
            $executableMatches = $true
            break
        }
    }
    if (-not $executableMatches) { return $false }

    # The launcher emits a deliberately simple native command line. Tokenize
    # quoted Windows path arguments and require the exact argv layout; trusted
    # paths appearing inside an unrelated argument must never authorize a stop.
    $arguments = New-Object System.Collections.Generic.List[string]
    foreach ($match in [regex]::Matches($commandLine, '"([^"]*)"|(\S+)')) {
        if ($match.Groups[1].Success) {
            $arguments.Add($match.Groups[1].Value)
        } else {
            $arguments.Add($match.Groups[2].Value)
        }
    }
    if ($arguments.Count -ne 10) { return $false }
    $argvPythonMatches = $false
    foreach ($allowedPython in $script:allowedPythonExecutables) {
        if ([string]::IsNullOrWhiteSpace([string]$allowedPython)) { continue }
        if ($arguments[0].Equals(
            [System.IO.Path]::GetFullPath($allowedPython),
            [StringComparison]::OrdinalIgnoreCase
        )) {
            $argvPythonMatches = $true
            break
        }
    }
    if (-not $argvPythonMatches) { return $false }
    if ($arguments[1] -cne "-m") { return $false }
    if ($arguments[2] -cne "anpr.cli") { return $false }
    if ($arguments[3] -cne "window-server") { return $false }
    if ($arguments[4] -cne "--host" -or $arguments[5] -cne "127.0.0.1") { return $false }
    if ($arguments[6] -cne "--port" -or $arguments[7] -cne "8000") { return $false }
    if ($arguments[8] -cne "--pid-file") { return $false }
    return $arguments[9].Equals($PID_FILE, [StringComparison]::OrdinalIgnoreCase)
}

function Get-AnprProcessSnapshot {
    try {
        return @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
    } catch {
        try {
            return @(Get-WmiObject -Class Win32_Process -ErrorAction Stop)
        } catch {
            return @()
        }
    }
}

function Get-ExactAnprWindowServerProcesses {
    $snapshot = @(Get-AnprProcessSnapshot)
    if ($snapshot.Count -eq 0) {
        throw "The Windows process snapshot could not be read; startup failed closed."
    }

    $matches = New-Object System.Collections.Generic.List[object]
    foreach ($process in $snapshot) {
        if (Test-AnprWindowServerCommand $process) {
            $matches.Add($process)
        }
    }
    return $matches.ToArray()
}

function Test-VerifiedAnprIdentity($Identity, $ProcessSnapshot = $null) {
    if (-not (Test-AnprIdentityAlive $Identity)) { return $false }
    $snapshot = @($ProcessSnapshot)
    if ($snapshot.Count -eq 0) { $snapshot = @(Get-AnprProcessSnapshot) }
    foreach ($process in $snapshot) {
        if ([int]$process.ProcessId -eq [int]$Identity.Pid) {
            $snapshotStart = Get-AnprSnapshotStartUtc $process
            if ($null -eq $snapshotStart) { return $false }
            $identityStart = ([DateTime]$Identity.StartUtc).ToUniversalTime()
            if (-not (Test-AnprSnapshotStartMatchesIdentity $snapshotStart $identityStart)) {
                return $false
            }
            return (Test-AnprWindowServerCommand $process)
        }
    }
    return $false
}

function Test-AnprProcessDescendant(
    [int]$CandidateId,
    [int]$AncestorId,
    $ProcessSnapshot = $null
) {
    if ($CandidateId -le 0 -or $AncestorId -le 0) { return $false }
    if ($CandidateId -eq $AncestorId) { return $true }

    $snapshot = @($ProcessSnapshot)
    if ($snapshot.Count -eq 0) { $snapshot = @(Get-AnprProcessSnapshot) }
    $parents = @{}
    foreach ($process in $snapshot) {
        $parents[[int]$process.ProcessId] = [int]$process.ParentProcessId
    }

    $current = $CandidateId
    $visited = @{}
    while ($parents.ContainsKey($current) -and -not $visited.ContainsKey($current)) {
        $visited[$current] = $true
        $current = [int]$parents[$current]
        if ($current -eq $AncestorId) { return $true }
        if ($current -le 0) { break }
    }
    return $false
}

function Get-VerifiedAnprPidFileRecord(
    [string]$ExpectedLaunchId = "",
    $ExpectedIdentity = $null
) {
    if (-not (Test-Path -LiteralPath $PID_FILE -PathType Leaf)) { return $null }
    try {
        $record = ConvertFrom-AnprJson ([System.IO.File]::ReadAllText($PID_FILE))
        if ($null -eq $record) { return $null }
        if ([string]$record.pid -notmatch '^\d{1,10}$') { return $null }
        if ([string]$record.version -cne $RELEASE_VERSION) { return $null }

        $parsedLaunchId = [guid]::Empty
        if (-not [guid]::TryParse([string]$record.launch_id, [ref]$parsedLaunchId)) {
            return $null
        }
        if ([string]$record.launch_id -cne $parsedLaunchId.ToString()) { return $null }
        if (-not [string]::IsNullOrWhiteSpace($ExpectedLaunchId) -and
            [string]$record.launch_id -cne $ExpectedLaunchId) {
            return $null
        }

        $identity = Get-AnprProcessIdentity ([int]$record.pid)
        $snapshot = @(Get-AnprProcessSnapshot)
        if ($snapshot.Count -eq 0) { return $null }
        if (-not (Test-VerifiedAnprIdentity $identity $snapshot)) { return $null }
        if ($null -ne $ExpectedIdentity) {
            $sameProcess = ([int]$identity.Pid -eq [int]$ExpectedIdentity.Pid)
            $isChild = Test-AnprProcessDescendant `
                ([int]$identity.Pid) `
                ([int]$ExpectedIdentity.Pid) `
                $snapshot
            if (-not $sameProcess -and -not $isChild) { return $null }

            $actualStart = ([DateTime]$identity.StartUtc).ToUniversalTime()
            $expectedStart = ([DateTime]$ExpectedIdentity.StartUtc).ToUniversalTime()
            if ($sameProcess) {
                if ($actualStart.ToFileTimeUtc() -ne $expectedStart.ToFileTimeUtc()) {
                    return $null
                }
            } else {
                $childDelay = ($actualStart - $expectedStart).TotalSeconds
                if ($childDelay -lt -1.0 -or $childDelay -gt 60.0) { return $null }
            }
        }

        return [pscustomobject]@{
            Identity = $identity
            LaunchId = [string]$record.launch_id
        }
    } catch {
        return $null
    }
}

function Get-ReadyAnprPidFileRecord {
    $record = Get-VerifiedAnprPidFileRecord
    if ($null -eq $record) { return $null }
    if (Test-AnprServer $record.LaunchId) { return $record }
    return $null
}

function Write-AnprJsonAtomic([string]$Path, $Value) {
    $directory = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
    $temporaryPath = Join-Path $directory (
        (Split-Path -Leaf $Path) + "." + [guid]::NewGuid().ToString("N") + ".tmp"
    )
    $backupPath = "$temporaryPath.bak"
    $encoding = New-Object System.Text.UTF8Encoding($false)
    try {
        $json = $Value | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($temporaryPath, $json, $encoding)
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            [System.IO.File]::Replace($temporaryPath, $Path, $backupPath)
            Remove-Item -LiteralPath $backupPath -Force -ErrorAction SilentlyContinue
        } else {
            [System.IO.File]::Move($temporaryPath, $Path)
        }
    } finally {
        Remove-Item -LiteralPath $temporaryPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $backupPath -Force -ErrorAction SilentlyContinue
    }
}

function Write-AnprStartupClaimState(
    [string]$LaunchId,
    $OwnerIdentity,
    $BackendIdentity = $null
) {
    $parsedLaunchId = [guid]::Empty
    if (-not [guid]::TryParse($LaunchId, [ref]$parsedLaunchId) -or
        $LaunchId -cne $parsedLaunchId.ToString()) {
        throw "The startup claim launch ID is invalid."
    }
    if ($null -eq $OwnerIdentity -or [int]$OwnerIdentity.Pid -le 0) {
        throw "The startup claim owner identity is invalid."
    }

    $claim = [ordered]@{
        schema_version = 1
        version = $RELEASE_VERSION
        launch_id = $LaunchId
        owner_pid = [int]$OwnerIdentity.Pid
        owner_start_utc = ([DateTime]$OwnerIdentity.StartUtc).ToUniversalTime().ToString("o")
        backend_root_pid = $null
        backend_root_start_utc = $null
    }
    if ($null -ne $BackendIdentity) {
        $claim.backend_root_pid = [int]$BackendIdentity.Pid
        $claim.backend_root_start_utc = (
            [DateTime]$BackendIdentity.StartUtc
        ).ToUniversalTime().ToString("o")
    }
    Write-AnprJsonAtomic $STARTUP_CLAIM_FILE $claim
}

function Write-AnprStartupClaim([string]$LaunchId, $BackendIdentity = $null) {
    if ($null -eq $script:launcherIdentity) {
        $script:launcherIdentity = Get-AnprProcessIdentity $PID
    }
    if ($null -eq $script:launcherIdentity -or
        -not (Test-AnprIdentityAlive $script:launcherIdentity)) {
        throw "The launcher process identity could not be recorded."
    }
    Write-AnprStartupClaimState $LaunchId $script:launcherIdentity $BackendIdentity
}

function Read-AnprStartupClaim {
    if (-not (Test-Path -LiteralPath $STARTUP_CLAIM_FILE -PathType Leaf)) { return $null }
    try {
        $claim = ConvertFrom-AnprJson ([System.IO.File]::ReadAllText($STARTUP_CLAIM_FILE))
        if ($null -eq $claim) { throw "invalid JSON" }
        if ([int]$claim.schema_version -ne 1) { throw "invalid schema" }
        if ([string]$claim.version -cne $RELEASE_VERSION) { throw "invalid version" }

        $parsedLaunchId = [guid]::Empty
        if (-not [guid]::TryParse([string]$claim.launch_id, [ref]$parsedLaunchId)) {
            throw "invalid launch ID"
        }
        if ([string]$claim.launch_id -cne $parsedLaunchId.ToString()) {
            throw "non-canonical launch ID"
        }
        if ([string]$claim.owner_pid -notmatch '^\d{1,10}$') { throw "invalid owner PID" }

        $ownerStart = [DateTime]::Parse(
            [string]$claim.owner_start_utc,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::RoundtripKind
        ).ToUniversalTime()
        $ownerIdentity = [pscustomobject]@{
            Pid = [int]$claim.owner_pid
            StartUtc = $ownerStart
        }

        $backendIdentity = $null
        $hasBackendPid = -not [string]::IsNullOrWhiteSpace([string]$claim.backend_root_pid)
        $hasBackendStart = -not [string]::IsNullOrWhiteSpace(
            [string]$claim.backend_root_start_utc
        )
        if ($hasBackendPid -ne $hasBackendStart) { throw "incomplete backend identity" }
        if ($hasBackendPid) {
            if ([string]$claim.backend_root_pid -notmatch '^\d{1,10}$') {
                throw "invalid backend PID"
            }
            $backendStart = [DateTime]::Parse(
                [string]$claim.backend_root_start_utc,
                [Globalization.CultureInfo]::InvariantCulture,
                [Globalization.DateTimeStyles]::RoundtripKind
            ).ToUniversalTime()
            $backendIdentity = [pscustomobject]@{
                Pid = [int]$claim.backend_root_pid
                StartUtc = $backendStart
            }
        }

        $ownerAlive = Test-AnprIdentityAlive $ownerIdentity
        $backendAlive = (
            $null -ne $backendIdentity -and (Test-AnprIdentityAlive $backendIdentity)
        )
        $backendVerified = (
            $backendAlive -and (Test-VerifiedAnprIdentity $backendIdentity)
        )
        return [pscustomobject]@{
            Valid = $true
            LaunchId = [string]$claim.launch_id
            OwnerIdentity = $ownerIdentity
            BackendIdentity = $backendIdentity
            OwnerAlive = [bool]$ownerAlive
            BackendAlive = [bool]$backendAlive
            BackendVerified = [bool]$backendVerified
            Active = [bool]($ownerAlive -or $backendAlive)
            Reason = ""
        }
    } catch {
        return [pscustomobject]@{
            Valid = $false
            LaunchId = ""
            OwnerIdentity = $null
            BackendIdentity = $null
            OwnerAlive = $false
            BackendAlive = $false
            BackendVerified = $false
            Active = $false
            Reason = $_.Exception.Message
        }
    }
}

function Remove-AnprStartupClaim([string]$ExpectedLaunchId, $ExpectedOwnerIdentity) {
    $claim = Read-AnprStartupClaim
    if ($null -eq $claim -or -not $claim.Valid) { return $false }
    if ($claim.LaunchId -cne $ExpectedLaunchId) { return $false }
    if ($null -ne $ExpectedOwnerIdentity) {
        if ([int]$claim.OwnerIdentity.Pid -ne [int]$ExpectedOwnerIdentity.Pid) {
            return $false
        }
        $claimStart = ([DateTime]$claim.OwnerIdentity.StartUtc).ToUniversalTime()
        $expectedStart = ([DateTime]$ExpectedOwnerIdentity.StartUtc).ToUniversalTime()
        if ($claimStart.ToFileTimeUtc() -ne $expectedStart.ToFileTimeUtc()) {
            return $false
        }
    }
    Remove-Item -LiteralPath $STARTUP_CLAIM_FILE -Force -ErrorAction Stop
    return $true
}

function Stop-AnprOwnedProcessTree($Identity) {
    # Never derive a kill target from port 8000. The root must have the same PID,
    # creation time, executable and exact ANPR window-server command we started.
    if (-not (Test-VerifiedAnprIdentity $Identity)) {
        Write-LauncherLog "Refused fallback stop because ANPR process identity was not verified."
        return $false
    }

    try {
        $snapshot = @(Get-AnprProcessSnapshot)
        if ($snapshot.Count -eq 0) {
            Write-LauncherLog "Refused fallback stop because the process tree could not be read."
            return $false
        }
        if (-not (Test-VerifiedAnprIdentity $Identity $snapshot)) {
            Write-LauncherLog "Refused fallback stop because the root changed during tree capture."
            return $false
        }
        $owned = @{}
        $owned[[int]$Identity.Pid] = [pscustomobject]@{
            Identity = $Identity
            Depth = 0
        }

        $added = $true
        while ($added) {
            $added = $false
            foreach ($process in $snapshot) {
                $candidateId = [int]$process.ProcessId
                $parentId = [int]$process.ParentProcessId
                if ($owned.ContainsKey($candidateId) -or -not $owned.ContainsKey($parentId)) {
                    continue
                }

                $snapshotStart = Get-AnprSnapshotStartUtc $process
                if ($null -eq $snapshotStart) { continue }
                $candidateIdentity = Get-AnprProcessIdentity $candidateId
                if ($null -eq $candidateIdentity) { continue }
                $candidateStart = ([DateTime]$candidateIdentity.StartUtc).ToUniversalTime()
                if (-not (Test-AnprSnapshotStartMatchesIdentity $snapshotStart $candidateStart)) {
                    # The snapshot PID was recycled before identity capture.
                    continue
                }
                $parentEntry = $owned[$parentId]
                $parentStart = ([DateTime]$parentEntry.Identity.StartUtc).ToUniversalTime()
                $rootStart = ([DateTime]$Identity.StartUtc).ToUniversalTime()
                if ($candidateStart -lt $parentStart -or
                    $candidateStart -lt $rootStart) {
                    continue
                }

                $owned[$candidateId] = [pscustomobject]@{
                    Identity = $candidateIdentity
                    Depth = [int]$parentEntry.Depth + 1
                }
                $added = $true
            }
        }

        $stopEntries = @($owned.Values | Sort-Object -Property Depth -Descending)
        foreach ($entry in $stopEntries) {
            # Open and retain the process handle before the final creation-time
            # check. Kill() then targets that exact process even if Windows later
            # recycles the numeric PID.
            $currentProcess = $null
            try {
                $currentProcess = Get-Process -Id ([int]$entry.Identity.Pid) -ErrorAction Stop
                [void]$currentProcess.Handle
                $expectedStart = ([DateTime]$entry.Identity.StartUtc).ToUniversalTime()
                $currentStart = $currentProcess.StartTime.ToUniversalTime()
                if ($currentStart.Ticks -ne $expectedStart.Ticks) {
                    Write-LauncherLog "Skipped changed process identity for PID $($entry.Identity.Pid)."
                    continue
                }
                $currentProcess.Kill()
                [void]$currentProcess.WaitForExit(5000)
            } catch {
                Write-LauncherLog "Could not stop verified PID $($entry.Identity.Pid): $($_.Exception.Message)"
            } finally {
                if ($null -ne $currentProcess) { $currentProcess.Dispose() }
            }
        }

        for ($i = 0; $i -lt 50; $i++) {
            if (-not (Test-AnprIdentityAlive $Identity)) { return $true }
            Start-Sleep -Milliseconds 100
        }
    } catch {
        Write-LauncherLog "Fallback stop failed: $($_.Exception.Message)"
    }
    return (-not (Test-AnprIdentityAlive $Identity))
}

function Stop-AnprStartedAttempt($StartedAttempt) {
    if ($null -eq $StartedAttempt) { return $true }

    $record = Get-VerifiedAnprPidFileRecord `
        $StartedAttempt.InstanceId `
        $StartedAttempt.Identity
    if ($null -eq $record) {
        if (-not (Test-AnprIdentityAlive $StartedAttempt.Identity)) { return $true }

        # Before PID JSON publication, the atomic claim plus this launcher's
        # exact owner identity proves that this root belongs to us. This path is
        # never available to a second launcher.
        $claim = Read-AnprStartupClaim
        $claimOwnedByThisLauncher = (
            $null -ne $claim -and
            $claim.Valid -and
            $claim.LaunchId -ceq $StartedAttempt.InstanceId -and
            (Test-AnprSameIdentity $claim.OwnerIdentity $script:launcherIdentity)
        )
        if ($claimOwnedByThisLauncher -and
            ($null -eq $claim.BackendIdentity -or
             (Test-AnprSameIdentity $claim.BackendIdentity $StartedAttempt.Identity)) -and
            (Test-VerifiedAnprIdentity $StartedAttempt.Identity)) {
            return (Stop-AnprOwnedProcessTree $StartedAttempt.Identity)
        }

        Write-LauncherLog "Refused fallback stop: neither PID JSON nor an owned startup claim matched."
        return $false
    }

    # If the venv redirector is still alive, anchor the stop at that verified
    # parent so its recorded backend child is included. Otherwise stop the exact
    # backend PID from the launch-ID-matched JSON record.
    if (Test-VerifiedAnprIdentity $StartedAttempt.Identity) {
        return (Stop-AnprOwnedProcessTree $StartedAttempt.Identity)
    }
    return (Stop-AnprOwnedProcessTree $record.Identity)
}

function Wait-AnprPidRecord($StartedAttempt) {
    $deadline = [DateTime]::UtcNow.AddSeconds($PID_PUBLISH_TIMEOUT_SECONDS)
    do {
        $record = Get-VerifiedAnprPidFileRecord `
            $StartedAttempt.InstanceId `
            $StartedAttempt.Identity
        if ($null -ne $record) { return $record }
        if (-not (Test-AnprIdentityAlive $StartedAttempt.Identity)) { return $null }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    return $null
}

function Wait-AnprLaunchPidRecord([string]$LaunchId) {
    $deadline = [DateTime]::UtcNow.AddSeconds($PID_PUBLISH_TIMEOUT_SECONDS)
    do {
        $record = Get-VerifiedAnprPidFileRecord $LaunchId
        if ($null -ne $record) { return $record }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    return (Get-VerifiedAnprPidFileRecord $LaunchId)
}

function Remove-StaleAnprPidFile {
    if (Get-VerifiedAnprPidFileRecord) { return }
    Remove-Item -LiteralPath $PID_FILE -Force -ErrorAction SilentlyContinue
}

function Start-AnprWindowServerAttempt([string]$InstanceId = "") {
    $shutdownToken = New-AnprSecret
    if ([string]::IsNullOrWhiteSpace($InstanceId)) {
        # Python canonicalizes UUID text before exposing it through /health.
        $InstanceId = [guid]::NewGuid().ToString()
    }
    $parsedInstanceId = [guid]::Empty
    if (-not [guid]::TryParse($InstanceId, [ref]$parsedInstanceId) -or
        $InstanceId -cne $parsedInstanceId.ToString()) {
        throw "The backend launch ID is not a canonical UUID."
    }
    $hadPreviousToken = Test-Path Env:\ANPR_WINDOW_SHUTDOWN_TOKEN
    $hadPreviousLaunchId = Test-Path Env:\ANPR_WINDOW_LAUNCH_ID
    $previousToken = $env:ANPR_WINDOW_SHUTDOWN_TOKEN
    $previousLaunchId = $env:ANPR_WINDOW_LAUNCH_ID

    try {
        # These values are inherited only by the child. They are never written to
        # disk, placed on the command line or inherited by the later browser.
        $env:ANPR_WINDOW_SHUTDOWN_TOKEN = $shutdownToken
        $env:ANPR_WINDOW_LAUNCH_ID = $InstanceId
        $quotedPidFile = '"' + $PID_FILE + '"'
        $backendProcess = Start-Process `
            -FilePath $script:pythonExe `
            -ArgumentList @(
                "-m", "anpr.cli", "window-server",
                "--host", "127.0.0.1",
                "--port", "8000",
                "--pid-file", $quotedPidFile
            ) `
            -WorkingDirectory $APP_DIR `
            -WindowStyle Hidden `
            -RedirectStandardOutput $LOG_FILE `
            -RedirectStandardError $ERR_FILE `
            -PassThru
    } finally {
        if ($hadPreviousToken) {
            $env:ANPR_WINDOW_SHUTDOWN_TOKEN = $previousToken
        } else {
            Remove-Item Env:\ANPR_WINDOW_SHUTDOWN_TOKEN -ErrorAction SilentlyContinue
        }
        if ($hadPreviousLaunchId) {
            $env:ANPR_WINDOW_LAUNCH_ID = $previousLaunchId
        } else {
            Remove-Item Env:\ANPR_WINDOW_LAUNCH_ID -ErrorAction SilentlyContinue
        }
        $shutdownToken = $null
    }

    $identity = New-AnprProcessIdentity $backendProcess
    if ($null -eq $identity) {
        throw "The ANPR backend process exited before its identity could be recorded."
    }
    return [pscustomobject]@{
        Identity = $identity
        InstanceId = $InstanceId
    }
}

function Wait-AnprServerReady($Identity, [string]$ExpectedInstanceId) {
    $deadline = [DateTime]::UtcNow.AddSeconds($STARTUP_TIMEOUT_SECONDS)
    do {
        if (Test-AnprServer $ExpectedInstanceId) { return $true }
        if ($null -ne $Identity -and -not (Test-AnprIdentityAlive $Identity)) {
            return $false
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
    return (Test-AnprServer $ExpectedInstanceId)
}

function Enter-AnprStartMutex {
    $mutex = $null
    try {
        $mutex = New-Object System.Threading.Mutex($false, $START_MUTEX_NAME)
        $acquired = $mutex.WaitOne($START_MUTEX_TIMEOUT_MILLISECONDS)
        if (-not $acquired) {
            $mutex.Dispose()
            return $null
        }
        return $mutex
    } catch [System.Threading.AbandonedMutexException] {
        # The previous launcher died. Windows transferred mutex ownership to us.
        return $mutex
    } catch {
        if ($null -ne $mutex) { $mutex.Dispose() }
        throw "The global ANPR startup gate could not be acquired safely: $($_.Exception.Message)"
    }
}

function Exit-AnprStartMutex($Mutex) {
    if ($null -eq $Mutex) { return }
    try {
        $Mutex.ReleaseMutex()
    } catch {
    } finally {
        $Mutex.Dispose()
    }
}

function Stop-AnprOrphanedStartupClaim($ExpectedClaim) {
    if ($null -eq $ExpectedClaim -or -not $ExpectedClaim.Valid) { return $false }

    $startMutex = Enter-AnprStartMutex
    if ($null -eq $startMutex) { return $false }
    try {
        $claim = Read-AnprStartupClaim
        if ($null -eq $claim -or -not $claim.Valid) { return $false }
        if ($claim.LaunchId -cne $ExpectedClaim.LaunchId) { return $false }
        if (-not (Test-AnprSameIdentity $claim.OwnerIdentity $ExpectedClaim.OwnerIdentity)) {
            return $false
        }
        if ($claim.OwnerAlive) { return $false }
        if ($null -eq $claim.BackendIdentity -or
            -not $claim.BackendAlive -or
            -not $claim.BackendVerified) {
            return $false
        }
        if ($null -ne $ExpectedClaim.BackendIdentity -and
            -not (Test-AnprSameIdentity `
                $claim.BackendIdentity `
                $ExpectedClaim.BackendIdentity)) {
            return $false
        }

        # It may have become ready while this launcher acquired the gate.
        if (Test-AnprServer $claim.LaunchId) { return $false }

        # If PID JSON exists, it must identify this same launch and either this
        # root or its verified redirector child. A mismatched file fails closed.
        if (Test-Path -LiteralPath $PID_FILE -PathType Leaf) {
            $pidRecord = Get-VerifiedAnprPidFileRecord `
                $claim.LaunchId `
                $claim.BackendIdentity
            if ($null -eq $pidRecord) { return $false }
        }

        $stopped = Stop-AnprOwnedProcessTree $claim.BackendIdentity
        if (-not $stopped) { return $false }
        [void](Remove-AnprStartupClaim $claim.LaunchId $claim.OwnerIdentity)
        Remove-StaleAnprPidFile
        return $true
    } finally {
        Exit-AnprStartMutex $startMutex
    }
}

function Stop-AnprFailedAttempt($StartedAttempt) {
    if ($null -eq $StartedAttempt) {
        throw "Refused to stop a backend that was not created by this launcher."
    }
    $startMutex = Enter-AnprStartMutex
    if ($null -eq $startMutex) {
        throw "Another launcher held the startup gate for more than 10 seconds. Try opening ANPR again."
    }

    try {
        $stopped = Stop-AnprStartedAttempt $StartedAttempt
        if ($stopped) {
            [void](Remove-AnprStartupClaim `
                $StartedAttempt.InstanceId `
                $script:launcherIdentity)
        }
        return $stopped
    } finally {
        Exit-AnprStartMutex $startMutex
    }
}

function Wait-AndRecoverAnprAttempt($Record, $StartedAttempt = $null) {
    if (Wait-AnprServerReady $Record.Identity $Record.LaunchId) {
        if ($null -ne $StartedAttempt) {
            $readyRecord = Get-VerifiedAnprPidFileRecord `
                $StartedAttempt.InstanceId `
                $StartedAttempt.Identity
            if ($null -eq $readyRecord) {
                throw "Backend health passed but its PID JSON identity did not match this launch."
            }
            [void](Remove-AnprStartupClaim `
                $StartedAttempt.InstanceId `
                $script:launcherIdentity)
        }
        return $true
    }

    $otherInstanceReady = Get-ReadyAnprPidFileRecord
    if ($null -ne $StartedAttempt -and
        $null -ne $otherInstanceReady -and
        $otherInstanceReady.LaunchId -ceq $StartedAttempt.InstanceId) {
        [void](Remove-AnprStartupClaim `
            $StartedAttempt.InstanceId `
            $script:launcherIdentity)
        return $true
    }
    if ($null -eq $StartedAttempt) {
        # This process belongs to a different launcher. Never terminate it from
        # here while its owner is live. A dead-owner claim can be recovered only
        # after its full startup timeout and exact root revalidation.
        if ($null -ne $otherInstanceReady) { return $true }
        $claim = Read-AnprStartupClaim
        if ($null -ne $claim -and $claim.Valid -and
            $claim.LaunchId -ceq $Record.LaunchId -and
            -not $claim.OwnerAlive) {
            $orphanStopped = Stop-AnprOrphanedStartupClaim $claim
            if ($null -ne (Get-ReadyAnprPidFileRecord)) { return $true }
            if ($orphanStopped) { return $false }
        }
        if (Test-AnprIdentityAlive $Record.Identity) {
            throw "An existing verified ANPR startup did not become ready; it was not stopped."
        }
        return $false
    }

    if (-not (Stop-AnprFailedAttempt $StartedAttempt)) {
        throw "Failed ANPR attempt remained alive but its PID JSON identity could not be verified."
    }
    if ($null -ne $otherInstanceReady) { return $true }

    if (Test-AnprPortInUse) {
        throw "Backend startup failed and port 8000 is occupied. No port owner was stopped."
    }
    return $false
}

function Wait-AnprStartupClaimReady($InitialClaim) {
    $deadline = [DateTime]::UtcNow.AddSeconds($STARTUP_TIMEOUT_SECONDS)
    do {
        $readyRecord = Get-ReadyAnprPidFileRecord
        if ($null -ne $readyRecord) { return $readyRecord }

        $pidRecord = Get-VerifiedAnprPidFileRecord
        $claim = Read-AnprStartupClaim
        if ($null -ne $claim) {
            if (-not $claim.Valid) {
                throw "The shared ANPR startup claim is invalid; startup failed closed."
            }
            if ($claim.LaunchId -cne $InitialClaim.LaunchId) { return $null }
            if (-not $claim.Active -and $null -eq $pidRecord) { return $null }
        } elseif ($null -eq $pidRecord) {
            return $null
        }

        if ($null -ne $pidRecord -and
            -not (Test-AnprIdentityAlive $pidRecord.Identity)) {
            return $null
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)

    $claim = Read-AnprStartupClaim
    $pidRecord = Get-VerifiedAnprPidFileRecord
    if ($null -ne $claim -and $claim.Valid -and $claim.Active -and
        -not $claim.OwnerAlive) {
        $orphanStopped = Stop-AnprOrphanedStartupClaim $claim
        $readyRecord = Get-ReadyAnprPidFileRecord
        if ($null -ne $readyRecord) { return $readyRecord }
        if ($orphanStopped) { return $null }
    }
    if (($null -ne $claim -and $claim.Valid -and $claim.Active) -or
        ($null -ne $pidRecord -and (Test-AnprIdentityAlive $pidRecord.Identity))) {
        throw "Another verified ANPR startup is still active but not ready; it was not stopped."
    }
    return $null
}

function New-OrGetAnprAttempt([int]$AttemptNumber) {
    $startMutex = Enter-AnprStartMutex
    if ($null -eq $startMutex) {
        # Never wait invisibly behind a stuck launcher for the full model timeout.
        $readyRecord = Get-ReadyAnprPidFileRecord
        if ($null -ne $readyRecord) {
            return [pscustomobject]@{
                Ready = $true; Record = $readyRecord; Started = $null; Claim = $null
            }
        }
        $waitingRecord = Get-VerifiedAnprPidFileRecord
        if ($null -ne $waitingRecord) {
            return [pscustomobject]@{
                Ready = $false; Record = $waitingRecord; Started = $null; Claim = $null
            }
        }
        $waitingClaim = Read-AnprStartupClaim
        if ($null -ne $waitingClaim) {
            if (-not $waitingClaim.Valid) {
                throw "The shared ANPR startup claim is invalid; startup failed closed."
            }
            if ($waitingClaim.Active) {
                return [pscustomobject]@{
                    Ready = $false; Record = $null; Started = $null; Claim = $waitingClaim
                }
            }
        }
        throw "Another launcher held the startup gate for more than 10 seconds. Try opening ANPR again."
    }

    try {
        # Only check, claim and spawn while holding this short bounded gate.
        # Model loading and health waiting happen after the gate is released.
        $readyRecord = Get-ReadyAnprPidFileRecord
        if ($null -ne $readyRecord) {
            return [pscustomobject]@{
                Ready = $true; Record = $readyRecord; Started = $null; Claim = $null
            }
        }

        $recorded = Get-VerifiedAnprPidFileRecord
        if ($null -ne $recorded) {
            return [pscustomobject]@{
                Ready = $false; Record = $recorded; Started = $null; Claim = $null
            }
        }

        $claim = Read-AnprStartupClaim
        if ($null -ne $claim) {
            if (-not $claim.Valid) {
                throw "The shared ANPR startup claim is invalid; startup failed closed."
            }
            if ($claim.Active) {
                return [pscustomobject]@{
                    Ready = $false; Record = $null; Started = $null; Claim = $claim
                }
            }

            # The previous PowerShell can die in the tiny interval after
            # CreateProcess and before adding the backend root to its pre-claim.
            # Give the launch-ID-correlated child a bounded chance to publish PID
            # JSON before declaring that exact owner/claim stale.
            if ($null -eq $claim.BackendIdentity) {
                $lateRecord = Wait-AnprLaunchPidRecord $claim.LaunchId
                if ($null -ne $lateRecord) {
                    Write-AnprStartupClaimState `
                        $claim.LaunchId `
                        $claim.OwnerIdentity `
                        $lateRecord.Identity
                    return [pscustomobject]@{
                        Ready = $false; Record = $lateRecord; Started = $null; Claim = $null
                    }
                }

                $unrecordedServers = @(Get-ExactAnprWindowServerProcesses)
                if ($unrecordedServers.Count -gt 0) {
                    throw (
                        "An exact ANPR window-server process exists without PID JSON; " +
                        "the stale claim was kept and no second backend was started."
                    )
                }
            }
            if (-not (Remove-AnprStartupClaim $claim.LaunchId $claim.OwnerIdentity)) {
                throw "A stale ANPR startup claim changed while it was being removed."
            }
        }
        if (Test-AnprPortInUse) {
            throw "Port 8000 is already used by another or incompatible application. It was not stopped."
        }

        Remove-StaleAnprPidFile

        # Recheck every shared authority after stale cleanup and immediately
        # before spawn. This closes publish-between-check-and-spawn races.
        $recorded = Get-VerifiedAnprPidFileRecord
        if ($null -ne $recorded) {
            return [pscustomobject]@{
                Ready = $false; Record = $recorded; Started = $null; Claim = $null
            }
        }
        $claim = Read-AnprStartupClaim
        if ($null -ne $claim) {
            if (-not $claim.Valid -or -not $claim.Active) {
                throw "ANPR startup ownership changed during the spawn check; startup failed closed."
            }
            return [pscustomobject]@{
                Ready = $false; Record = $null; Started = $null; Claim = $claim
            }
        }
        if (Test-AnprPortInUse) {
            throw "Port 8000 became occupied before spawn. Its owner was not stopped."
        }
        $unrecordedServers = @(Get-ExactAnprWindowServerProcesses)
        if ($unrecordedServers.Count -gt 0) {
            throw "An exact unrecorded ANPR window-server already exists; no second backend was started."
        }

        Write-LauncherLog "Starting window-bound backend (attempt $AttemptNumber of $STARTUP_ATTEMPTS)."
        $launchId = [guid]::NewGuid().ToString()
        Write-AnprStartupClaim $launchId
        $started = $null
        try {
            $started = Start-AnprWindowServerAttempt $launchId
            Write-AnprStartupClaim $launchId $started.Identity
        } catch {
            if ($null -ne $started -and (Test-VerifiedAnprIdentity $started.Identity)) {
                if (Stop-AnprOwnedProcessTree $started.Identity) {
                    [void](Remove-AnprStartupClaim $launchId $script:launcherIdentity)
                }
            } elseif ($null -eq $started) {
                # Start-Process can race with a fast redirector exit. Before
                # removing the pre-claim, give any real child time to publish
                # launch-ID-correlated PID JSON. If it did, keep ownership shared.
                $lateRecord = Wait-AnprLaunchPidRecord $launchId
                if ($null -ne $lateRecord) {
                    Write-AnprStartupClaim $launchId $lateRecord.Identity
                    return [pscustomobject]@{
                        Ready = $false
                        Record = $lateRecord
                        Started = $null
                        Claim = Read-AnprStartupClaim
                    }
                }
                [void](Remove-AnprStartupClaim $launchId $script:launcherIdentity)
            }
            throw
        }

        # window-server publishes its atomic JSON PID record before heavy model
        # initialization. Wait only a bounded few seconds while preventing a
        # second launcher from spawning the same instance concurrently.
        $publishedRecord = Wait-AnprPidRecord $started
        if ($null -eq $publishedRecord) {
            $publishedRecord = [pscustomobject]@{
                Identity = $started.Identity
                LaunchId = $started.InstanceId
            }
        }
        return [pscustomobject]@{
            Ready = $false
            Record = $publishedRecord
            Started = $started
            Claim = $null
        }
    } finally {
        Exit-AnprStartMutex $startMutex
    }
}

function Ensure-AnprBackend {
    if ($null -ne (Get-ReadyAnprPidFileRecord)) { return }

    $lastStartupError = $null
    for ($attempt = 1; $attempt -le $STARTUP_ATTEMPTS; $attempt++) {
        if ($null -ne (Get-ReadyAnprPidFileRecord)) { return }

        try {
            $candidate = New-OrGetAnprAttempt $attempt
        } catch {
            $lastStartupError = $_.Exception.Message
            Write-LauncherLog "Backend attempt $attempt failed: $lastStartupError"

            # A live/invalid shared claim or any listening port makes ownership
            # ambiguous. Fail closed instead of retrying into a duplicate.
            $claim = Read-AnprStartupClaim
            if (($null -ne $claim -and (-not $claim.Valid -or $claim.Active)) -or
                (Test-AnprPortInUse)) {
                throw
            }
            if (@(Get-ExactAnprWindowServerProcesses).Count -gt 0) { throw }
            if ($attempt -eq $STARTUP_ATTEMPTS) { throw }
            continue
        }
        if ($candidate.Ready) { return }

        if ($null -ne $candidate.Claim) {
            $claimReady = Wait-AnprStartupClaimReady $candidate.Claim
            if ($null -ne $claimReady) {
                Write-LauncherLog "Backend instance $($claimReady.LaunchId) is ready."
                return
            }
            continue
        }

        Write-LauncherLog (
            "Waiting for backend launch $($candidate.Record.LaunchId), PID " +
            "$($candidate.Record.Identity.Pid), without holding the startup gate."
        )
        if (Wait-AndRecoverAnprAttempt $candidate.Record $candidate.Started) {
            Write-LauncherLog "Backend instance $($candidate.Record.LaunchId) is ready."
            return
        }
    }

    if ([string]::IsNullOrWhiteSpace($lastStartupError)) {
        $lastStartupError = "unknown startup error"
    }
    throw (
        "ANPR backend could not become ready after $STARTUP_ATTEMPTS attempts: " +
        "$lastStartupError. See $ERR_FILE"
    )
}

function Get-AnprBrowserExecutable {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe"
    )
    return ($candidates | Where-Object {
        -not [string]::IsNullOrWhiteSpace($_) -and
        (Test-Path -LiteralPath $_ -PathType Leaf)
    } | Select-Object -First 1)
}

function Open-AnprAppWindow([string]$BrowserExecutable) {
    $profileDir = Join-Path $DATA_DIR "browser-profile"
    New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
    $appUrl = "$URL/?v=$RELEASE_VERSION&t=$([DateTime]::UtcNow.ToString('yyyyMMddHHmmss'))"

    # Current Windows installations normally provide Edge. If it was removed,
    # use the operating system's registered HTTP handler instead of failing the
    # complete ANPR startup.
    if ([string]::IsNullOrWhiteSpace($BrowserExecutable)) {
        Start-Process -FilePath $appUrl -WorkingDirectory $APP_DIR | Out-Null
        return
    }

    $quotedProfileDir = '"' + $profileDir + '"'

    Start-Process `
        -FilePath $BrowserExecutable `
        -ArgumentList @(
            "--app=$appUrl",
            "--user-data-dir=$quotedProfileDir",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
            "--disable-extensions"
        ) `
        -WorkingDirectory $APP_DIR | Out-Null
}

function Open-AnprSingleWindow([string]$BrowserExecutable) {
    $windowMutex = $null
    $acquired = $false
    try {
        $windowMutex = [System.Threading.Mutex]::new(
            $false,
            $WINDOW_OPEN_MUTEX_NAME
        )
        try {
            $acquired = $windowMutex.WaitOne(
                $WINDOW_OPEN_MUTEX_TIMEOUT_MILLISECONDS
            )
        } catch [System.Threading.AbandonedMutexException] {
            $acquired = $true
        }

        if (-not $acquired) {
            Show-AnprActiveSessionMessage
            return
        }

        $record = Get-ReadyAnprPidFileRecord
        if ($null -eq $record) {
            throw "ANPR backend is ready but its verified instance record is missing."
        }

        $activeWindows = Get-AnprActiveWindowCount $record.LaunchId
        if ($null -eq $activeWindows) {
            throw "ANPR active window state could not be verified."
        }
        if ($activeWindows -gt 0) {
            Show-AnprActiveSessionMessage
            return
        }

        Open-AnprAppWindow $BrowserExecutable
        Write-LauncherLog "App window launch requested; waiting for presence registration."

        # Keep the gate until the new dashboard WebSocket registers. Rapid
        # shortcut clicks cannot both observe zero windows in this interval.
        $deadline = [DateTime]::UtcNow.AddSeconds(20)
        do {
            Start-Sleep -Milliseconds 200
            $activeWindows = Get-AnprActiveWindowCount $record.LaunchId
            if ($null -ne $activeWindows -and $activeWindows -gt 0) {
                Write-LauncherLog "The single dashboard window is active."
                return
            }
        } while ([DateTime]::UtcNow -lt $deadline)

        Write-LauncherLog "The dashboard window did not register within 20 seconds."
    } finally {
        if ($null -ne $windowMutex) {
            if ($acquired) {
                try { $windowMutex.ReleaseMutex() } catch {}
            }
            $windowMutex.Dispose()
        }
    }
}

function Invoke-AnprLauncher {
    Initialize-AnprPortableEnvironment
    $script:pythonExe = Get-AnprPythonExecutable

    $browserExe = $null
    if (-not $NoBrowser) {
        $browserExe = Get-AnprBrowserExecutable
    }

    Ensure-AnprBackend
    if ($NoBrowser) { return }

    Open-AnprSingleWindow $browserExe
}

if ($MyInvocation.InvocationName -ne ".") {
    try {
        Invoke-AnprLauncher
        exit 0
    } catch {
        Show-AnprError $_.Exception.Message
        exit 1
    }
}
