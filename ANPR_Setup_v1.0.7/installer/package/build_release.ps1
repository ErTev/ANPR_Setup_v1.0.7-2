param(
    [string]$Version = "v1.0.7"
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$OutDir = Join-Path $Root "dist"
$PackageName = "ANPR_Setup_$Version"
$Temp = Join-Path $OutDir $PackageName
$ZipPath = Join-Path (Split-Path -Parent $Root) "$PackageName.zip"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
if (Test-Path $Temp) { Remove-Item -Recurse -Force $Temp }
New-Item -ItemType Directory -Force -Path $Temp | Out-Null

robocopy $Root $Temp /E `
    /XD .venv .git .agents .codex __pycache__ data logs dist .pytest_cache .ruff_cache `
    /XF .env anpr.db *.pyc *.pyo *.log `
        _anpr_readonly.db "_camera_snapshot*.jpg" 3344.png 4433.png | Out-Null
if ($LASTEXITCODE -gt 7) { throw "Robocopy hatası: $LASTEXITCODE" }
$global:LASTEXITCODE = 0

# Build a self-contained Windows runtime. The target computer must not need
# Python, pip, internet access, GitHub access or a separate VC++ redistributable.
$BuildPython = Join-Path $Root "runtime\python\python.exe"
if (-not (Test-Path -LiteralPath $BuildPython -PathType Leaf)) {
    $BuildPython = Join-Path $Root ".venv\Scripts\python.exe"
}
if (-not (Test-Path -LiteralPath $BuildPython -PathType Leaf)) {
    throw "Build Python bulunamadı: $BuildPython"
}
$PythonInfo = (
    & $BuildPython -c "import json,platform,sys; print(json.dumps({'base':sys.base_prefix,'version':list(sys.version_info[:3]),'bits':platform.architecture()[0]}))" |
        ConvertFrom-Json
)
if (
    [int]$PythonInfo.version[0] -ne 3 -or
    [int]$PythonInfo.version[1] -ne 11 -or
    [string]$PythonInfo.bits -ne "64bit"
) {
    throw "Çevrimdışı Windows paketi için 64-bit Python 3.11 gerekiyor."
}

$PythonBase = [System.IO.Path]::GetFullPath([string]$PythonInfo.base)
$PortablePythonDir = Join-Path $Temp "runtime\python"
$PortableSitePackages = Join-Path $PortablePythonDir "Lib\site-packages"
New-Item -ItemType Directory -Force -Path $PortablePythonDir | Out-Null

robocopy $PythonBase $PortablePythonDir /E `
    /XD site-packages __pycache__ `
    /XF *.pyc *.pyo `
    /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -gt 7) { throw "Python runtime kopyalama hatası: $LASTEXITCODE" }
$global:LASTEXITCODE = 0

New-Item -ItemType Directory -Force -Path $PortableSitePackages | Out-Null
$BuildPythonDir = Split-Path -Parent $BuildPython
$BuildSitePackages = Join-Path $BuildPythonDir "Lib\site-packages"
robocopy $BuildSitePackages $PortableSitePackages /E `
    /XD __pycache__ `
    /XF *.pyc *.pyo "_editable_impl_anpr_pipeline.pth" "_virtualenv.pth" "a1_coverage.pth" `
    /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -gt 7) { throw "Python bağımlılık kopyalama hatası: $LASTEXITCODE" }
$global:LASTEXITCODE = 0

# Resolve the project source relative to the portable site-packages directory.
# The relative path remains valid after the package is copied to C:\ANPR_SYSTEM.
$portablePth = Join-Path $PortableSitePackages "anpr_portable.pth"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($portablePth, "..\..\..\..\src`n", $utf8NoBom)

$requiredModels = @(
    (Join-Path $Temp "assets\models\yolo-v9-t-384-license-plates-end2end.onnx"),
    (Join-Path $Temp "assets\models\yolov9t-384-original.onnx"),
    (Join-Path $Temp "assets\models\yolov9t-960-egitilmis.onnx"),
    (Join-Path $Temp "assets\models\V1_best.onnx"),
    (Join-Path $Temp "assets\models\V2_best.onnx"),
    (Join-Path $Temp "assets\models\V2_loss_best.onnx"),
    (Join-Path $Temp "assets\models\cct_s_v2_global.onnx"),
    (Join-Path $Temp "assets\models\cct_s_v2_global_plate_config.yaml")
)
foreach ($requiredModel in $requiredModels) {
    if (-not (Test-Path -LiteralPath $requiredModel -PathType Leaf)) {
        throw "Çevrimdışı model pakette yok: $requiredModel"
    }
}

$requiredWindowsRuntimeFiles = @(
    "runtime\prerequisites\VC_redist.x64.exe",
    "runtime\python\concrt140.dll",
    "runtime\python\msvcp140.dll",
    "runtime\python\msvcp140_1.dll",
    "runtime\python\msvcp140_2.dll",
    "runtime\python\msvcp140_atomic_wait.dll",
    "runtime\python\msvcp140_codecvt_ids.dll",
    "runtime\python\vcomp140.dll",
    "runtime\python\vcruntime140.dll",
    "runtime\python\vcruntime140_1.dll",
    "runtime\python\vcruntime140_threads.dll"
)
foreach ($requiredWindowsRuntimeFile in $requiredWindowsRuntimeFiles) {
    $requiredWindowsRuntimePath = Join-Path $Temp $requiredWindowsRuntimeFile
    if (-not (Test-Path -LiteralPath $requiredWindowsRuntimePath -PathType Leaf)) {
        throw "Çevrimdışı Windows çalışma dosyası pakette yok: $requiredWindowsRuntimePath"
    }
}

$PortablePython = Join-Path $PortablePythonDir "python.exe"
& $PortablePython -s -c "import anpr,cv2,fastapi,numpy,onnxruntime; from anpr.detector.fast_alpr import FastAlprDetector; from anpr.ocr.fast_plate import FastPlateOcr; FastAlprDetector(); FastPlateOcr(device='cpu'); print('Offline runtime/model preflight OK:', anpr.__version__)"
if ($LASTEXITCODE -ne 0) {
    throw "Çevrimdışı Python/model ön kontrolü başarısız."
}

# Defense in depth: release archives must never contain a local environment
# file or camera URLs/credentials from the build machine.
Get-ChildItem -LiteralPath $Temp -Recurse -Force -File -Filter ".env" -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction Stop
$cameraConfigDir = Join-Path $Temp "config"
New-Item -ItemType Directory -Force -Path $cameraConfigDir | Out-Null
$cameraConfigPath = Join-Path $cameraConfigDir "camera_sources.json"
[System.IO.File]::WriteAllText(
    $cameraConfigPath,
    "{`n  `"rtsp_sources`": []`n}`n",
    $utf8NoBom
)

if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }

# Compress-Archive gizli dosyaları atlayabilir ve Unix çalıştırma izinlerini
# taşımaz. ZIP girdilerini açıkça POSIX yollarıyla ve Unix mode bitleriyle yaz.
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zipStream = [System.IO.File]::Open(
    $ZipPath,
    [System.IO.FileMode]::CreateNew,
    [System.IO.FileAccess]::ReadWrite,
    [System.IO.FileShare]::None
)
try {
    $archive = New-Object System.IO.Compression.ZipArchive(
        $zipStream,
        [System.IO.Compression.ZipArchiveMode]::Create,
        $true
    )
    try {
        foreach ($file in Get-ChildItem -LiteralPath $Temp -Recurse -Force -File) {
            $relative = $file.FullName.Substring($Temp.Length).TrimStart("\", "/")
            $entryName = "$PackageName/$($relative.Replace('\', '/'))"
            $entry = $archive.CreateEntry(
                $entryName,
                [System.IO.Compression.CompressionLevel]::Optimal
            )
            $entry.LastWriteTime = $file.LastWriteTime
            $unixMode = if ($file.Extension -ieq ".sh") { 33261 } else { 33188 }
            $entry.ExternalAttributes = [int]($unixMode -shl 16)

            $inputStream = $file.OpenRead()
            $outputStream = $entry.Open()
            try {
                $inputStream.CopyTo($outputStream)
            } finally {
                $outputStream.Dispose()
                $inputStream.Dispose()
            }
        }
    } finally {
        $archive.Dispose()
    }
} finally {
    $zipStream.Dispose()
}

# Arşivi teslim etmeden önce her girdiyi sonuna kadar okuyarak CRC/deflate
# bütünlüğünü ve Linux'ta sorun çıkaran yol biçimlerini doğrula.
$readArchive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
try {
    if ($readArchive.Entries.Count -eq 0) {
        throw "Oluşturulan ZIP boş."
    }
    foreach ($entry in $readArchive.Entries) {
        if (
            $entry.FullName.Contains("\") -or
            $entry.FullName.StartsWith("/") -or
            $entry.FullName.Split("/") -contains ".." -or
            -not $entry.FullName.StartsWith("$PackageName/")
        ) {
            throw "Linux ile uyumsuz veya güvensiz ZIP yolu: $($entry.FullName)"
        }
        $entryStream = $entry.Open()
        try {
            $entryStream.CopyTo([System.IO.Stream]::Null)
        } finally {
            $entryStream.Dispose()
        }
    }
} finally {
    $readArchive.Dispose()
}

# Kullanıcıya yalnızca doğrulanmış tek ZIP bırak; staging klasörü teslim
# paketinin parçası değildir.
Remove-Item -LiteralPath $Temp -Recurse -Force
if (-not (Get-ChildItem -LiteralPath $OutDir -Force -ErrorAction SilentlyContinue)) {
    Remove-Item -LiteralPath $OutDir -Force
}

$hash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "Bağımsız çevrimdışı Windows ZIP paketi hazır ve doğrulandı: $ZipPath"
Write-Host "SHA-256: $hash"
