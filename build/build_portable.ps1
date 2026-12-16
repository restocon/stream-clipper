<#
.SYNOPSIS
  Собирает портативную программу ContentFarm.zip с нуля на чистой Windows 10/11 (x64).

.DESCRIPTION
  Что делает скрипт:
    1. Скачивает встроенный (embeddable) Python 3.12.8 в runtime\.
    2. Кладёт рядом библиотеки Microsoft Visual C++ (нужны numpy, onnxruntime, ctranslate2).
    3. Ставит библиотеки из build\requirements-win.lock (точные версии + sha256) в runtime\Lib\site-packages.
    4. Скачивает ffmpeg (shared-сборка BtbN, зафиксированная версия) в ffmpeg\ и проверяет sha256.
       Плюс запасной ffmpeg 7.0.2 (gyan.dev) в ffmpeg-legacy\ для Windows 10 до версии 1703 (LTSB 2016 и т. п.).
    5. Собирает лаунчер "Content Farm.exe" (windres + gcc из MinGW).
    6. Копирует app\ и "Прочитай меня.txt", вписывает номер версии.
    7. Проверяет, что в сборке есть все файлы релиза v1.0, и упаковывает dist\ContentFarm.zip.

  Все скачивания проверяются по sha256. Скачанное кладётся в build\_cache и при повторном запуске
  берётся оттуда.

.PARAMETER Version
  Номер версии, например 1.0.1 или v1.0.1. Если не указан — берётся из app\version.py.

.PARAMETER OutDir
  Куда положить ContentFarm.zip. По умолчанию — папка dist в корне репозитория.

.PARAMETER UseSystemMinGW
  Не скачивать MinGW, а взять gcc и windres, которые уже установлены (из PATH).

.PARAMETER SkipSmokeTest
  Не запускать проверку «импортируются ли библиотеки, запускается ли ffmpeg».

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File build\build_portable.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File build\build_portable.ps1 -Version 1.2.0
#>
[CmdletBinding()]
param(
    [string]$Version = "",
    [string]$OutDir = "",
    [switch]$UseSystemMinGW,
    [switch]$SkipSmokeTest
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # без этого Invoke-WebRequest качает в десятки раз медленнее
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONDONTWRITEBYTECODE = "1"   # не создавать __pycache__ в сборке

# ---------------------------------------------------------------------------
# Зафиксированные версии. Меняете версию — меняйте и sha256.
# ---------------------------------------------------------------------------
$PYTHON_VERSION = "3.12.8"
$PYTHON_URL     = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip"
$PYTHON_SHA256  = "8d3f33be9eb810f23c102f08475af2854e50484b8e4e06275e937be61ce3d2fb"

# Библиотеки Visual C++ (msvcp140.dll и др.) из пакета msvc-runtime на PyPI
$MSVC_URL    = "https://files.pythonhosted.org/packages/98/33/be9ef68901200813fc174a06758b4ae48ca4eb58fa783280dd879d5fd048/msvc_runtime-14.51.36231-cp312-cp312-win_amd64.whl"
$MSVC_SHA256 = "89f70d1a37bb64164cdb09d02dd82d6b1400e1310be2995b4ed5a9f23efe2222"
$MSVC_DLLS   = @("concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll",
                 "msvcp140_codecvt_ids.dll", "vcomp140.dll", "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll")

# pip нужен только во время сборки, в архив не попадает
$PIP_URL    = "https://files.pythonhosted.org/packages/81/58/267b69da183283de67d6f1567dca30b7725f556a5a96451a096e426097e4/pip-26.3.1-py3-none-any.whl"
$PIP_SHA256 = "5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb"

# ffmpeg: та же сборка, что в релизе v1.0. BtbN со временем удаляет старые сборки,
# поэтому сначала пробуем копию в релизе "build-deps" нашего репозитория (её делает release.yml).
$FFMPEG_NAME   = "ffmpeg-N-129461-ga2c031c450-win64-gpl-shared"
$FFMPEG_SHA256 = "3acfac1de6fbf541dc06ab892596a8682ea84eeadde69aa70e0e861a1bd59cf1"
$FFMPEG_BTBN   = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-12-02-15-56/$FFMPEG_NAME.zip"
$FFMPEG_FILES  = @("ffmpeg.exe", "ffprobe.exe", "avcodec-63.dll", "avdevice-63.dll", "avfilter-12.dll",
                   "avformat-63.dll", "avutil-61.dll", "swresample-7.dll", "swscale-10.dll")

# Запасной ffmpeg для Windows 10 до 1703 (сборка < 15063): свежий ffmpeg там падает — нет SetThreadDescription
# в kernel32. 7.0.2 подключает её, только если она есть. Выбирает папку app\main.py.
$FFMPEG_LEGACY_NAME   = "ffmpeg-7.0.2-full_build-shared"
$FFMPEG_LEGACY_SHA256 = "216feea30258c17628f666e20a2536da7bb50171e6e583a768968e11ceafc8a3"
$FFMPEG_LEGACY_URL    = "https://github.com/GyanD/codexffmpeg/releases/download/7.0.2/$FFMPEG_LEGACY_NAME.zip"
$FFMPEG_LEGACY_FILES  = @("ffmpeg.exe", "ffprobe.exe", "avcodec-61.dll", "avdevice-61.dll", "avfilter-10.dll",
                          "avformat-61.dll", "avutil-59.dll", "postproc-58.dll", "swresample-5.dll", "swscale-8.dll")

# MinGW (gcc + windres) для лаунчера, сборка WinLibs
$MINGW_URL    = "https://github.com/brechtsanders/winlibs_mingw/releases/download/16.2.0posix-14.0.0-ucrt-r2/winlibs-x86_64-posix-seh-gcc-16.2.0-mingw-w64ucrt-14.0.0-r2.zip"
$MINGW_SHA256 = "d5dbafc4a170e762ca6143151ec918fb9e2c72736fb14cd704abebc6bdd5276a"

# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------
$Root    = Split-Path -Parent $PSScriptRoot
$Cache   = Join-Path $PSScriptRoot "_cache"
$Tools   = Join-Path $PSScriptRoot "_tools"
$StageTop = Join-Path $PSScriptRoot "_stage"
$Stage   = Join-Path $StageTop "ContentFarm"
$Runtime = Join-Path $Stage "runtime"
$SitePkg = Join-Path $Runtime "Lib\site-packages"
if (-not $OutDir) { $OutDir = Join-Path $Root "dist" }
$ZipPath = Join-Path $OutDir "ContentFarm.zip"

function Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host "ОШИБКА: $text" -ForegroundColor Red; exit 1 }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "команда завершилась с кодом ${LASTEXITCODE}: $Exe $($Arguments -join ' ')" }
}

# Скачивает файл (пробуя адреса по очереди) и проверяет sha256. Возвращает путь к файлу в кэше.
function Get-Pinned {
    param([string[]]$Urls, [string]$Sha256, [string]$FileName)
    New-Item -ItemType Directory -Force -Path $Cache | Out-Null
    $dest = Join-Path $Cache $FileName
    if (Test-Path $dest) {
        if ((Get-FileHash $dest -Algorithm SHA256).Hash -eq $Sha256.ToUpper()) {
            Write-Host "   из кэша: $FileName"
            return $dest
        }
        Remove-Item $dest -Force
    }
    foreach ($url in $Urls) {
        Write-Host "   скачиваю $url"
        try {
            Invoke-WebRequest -Uri $url -OutFile "$dest.part" -UseBasicParsing
        } catch {
            Write-Host "   не получилось: $($_.Exception.Message)" -ForegroundColor Yellow
            continue
        }
        $hash = (Get-FileHash "$dest.part" -Algorithm SHA256).Hash
        if ($hash -ne $Sha256.ToUpper()) {
            Remove-Item "$dest.part" -Force
            Fail "sha256 не совпадает для $FileName (скачано: $hash, ожидалось: $Sha256)"
        }
        Move-Item "$dest.part" $dest -Force
        return $dest
    }
    Fail "не удалось скачать $FileName ни по одному адресу"
}

function Expand-Zip([string]$Zip, [string]$Dest) {
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
    if ($tar) {
        Invoke-Native $tar.Source @("-xf", $Zip, "-C", $Dest)
    } else {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($Zip, $Dest)
    }
}

function Read-VersionPy([string]$Key) {
    $text = Get-Content -Raw -Encoding UTF8 (Join-Path $Root "app\version.py")
    $m = [regex]::Match($text, "(?m)^$Key\s*=\s*[`"']([^`"']+)[`"']")
    if (-not $m.Success) { Fail "в app\version.py не найдено $Key" }
    return $m.Groups[1].Value
}

# ---------------------------------------------------------------------------
# 0. Подготовка
# ---------------------------------------------------------------------------
if ($Version) { $Version = $Version.Trim().TrimStart("v", "V") } else { $Version = Read-VersionPy "VERSION" }
if ($Version -notmatch '^\d+(\.\d+){0,3}$') { Fail "неправильный номер версии '$Version' (нужно, например, 1.2.3)" }
$Repo = Read-VersionPy "GITHUB_REPO"

Write-Host "Контент-ферма — сборка версии $Version" -ForegroundColor Green
Write-Host "Репозиторий: $Root"

if (Test-Path $StageTop) { Remove-Item $StageTop -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Stage, $OutDir | Out-Null

# ---------------------------------------------------------------------------
# 1. Встроенный Python
# ---------------------------------------------------------------------------
Step "1/7 Python $PYTHON_VERSION (embeddable)"
$pyZip = Get-Pinned @($PYTHON_URL) $PYTHON_SHA256 "python-$PYTHON_VERSION-embed-amd64.zip"
Expand-Zip $pyZip $Runtime
$python = Join-Path $Runtime "python.exe"

# ---------------------------------------------------------------------------
# 2. Библиотеки Visual C++
# ---------------------------------------------------------------------------
Step "2/7 Библиотеки Visual C++"
$msvcWhl = Get-Pinned @($MSVC_URL) $MSVC_SHA256 "msvc_runtime-14.51.36231-cp312-cp312-win_amd64.zip"
$msvcDir = Join-Path $Tools "msvc_runtime"
if (Test-Path $msvcDir) { Remove-Item $msvcDir -Recurse -Force }
Expand-Zip $msvcWhl $msvcDir
$msvcSrc = Join-Path $msvcDir "msvc_runtime-14.51.36231.data\data\Scripts"
foreach ($dll in $MSVC_DLLS) { Copy-Item (Join-Path $msvcSrc $dll) $Runtime -Force }

# ---------------------------------------------------------------------------
# 3. Библиотеки Python
# ---------------------------------------------------------------------------
Step "3/7 Библиотеки Python из build\requirements-win.lock"
$pipWhl = Get-Pinned @($PIP_URL) $PIP_SHA256 "pip-26.3.1-py3-none-any.whl"
$pth = Join-Path $Runtime "python312._pth"
New-Item -ItemType Directory -Force -Path $SitePkg | Out-Null
# На время установки добавляем pip в пути поиска встроенного Python
[IO.File]::WriteAllText($pth, "python312.zip`n.`nLib\site-packages`n$pipWhl`nimport site`n")
$env:PIP_CONFIG_FILE = "NUL"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
$env:PYTHONNOUSERSITE = "1"
Invoke-Native $python @("-m", "pip", "install",
    "--target", $SitePkg,
    "--require-hashes", "--no-deps", "--only-binary=:all:", "--no-compile",
    "--no-warn-script-location",
    "--cache-dir", (Join-Path $Cache "pip"),
    "-r", (Join-Path $PSScriptRoot "requirements-win.lock"))
# Итоговый файл путей — точно как в релизе v1.0
[IO.File]::WriteAllText($pth, "python312.zip`n.`nLib\site-packages`nimport site`n")

# deno.exe (нужен yt-dlp для YouTube) — в runtime\Scripts, остальные exe-обёртки не нужны
$binDir = Join-Path $SitePkg "bin"
New-Item -ItemType Directory -Force -Path (Join-Path $Runtime "Scripts") | Out-Null
Move-Item (Join-Path $binDir "deno.exe") (Join-Path $Runtime "Scripts\deno.exe") -Force
Remove-Item $binDir -Recurse -Force
# OpenCV тащит свой ffmpeg (~30 МБ), программе он не нужен — в v1.0 его тоже не было
Get-ChildItem (Join-Path $SitePkg "cv2") -Filter "opencv_videoio_ffmpeg*.dll" | Remove-Item -Force
Get-ChildItem $Stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

# ---------------------------------------------------------------------------
# 4. ffmpeg
# ---------------------------------------------------------------------------
Step "4/7 ffmpeg ($FFMPEG_NAME)"
$ffMirror = "https://github.com/$Repo/releases/download/build-deps/$FFMPEG_NAME.zip"
$ffZip = Get-Pinned @($ffMirror, $FFMPEG_BTBN) $FFMPEG_SHA256 "$FFMPEG_NAME.zip"
$ffTmp = Join-Path $Tools "ffmpeg"
if (Test-Path $ffTmp) { Remove-Item $ffTmp -Recurse -Force }
Expand-Zip $ffZip $ffTmp
$ffDest = Join-Path $Stage "ffmpeg"
New-Item -ItemType Directory -Force -Path $ffDest | Out-Null
foreach ($f in $FFMPEG_FILES) { Copy-Item (Join-Path $ffTmp "$FFMPEG_NAME\bin\$f") $ffDest -Force }

Write-Host "   запасной ffmpeg для старых Windows 10 ($FFMPEG_LEGACY_NAME)"
$ffLegacyMirror = "https://github.com/$Repo/releases/download/build-deps/$FFMPEG_LEGACY_NAME.zip"
$ffLegacyZip = Get-Pinned @($FFMPEG_LEGACY_URL, $ffLegacyMirror) $FFMPEG_LEGACY_SHA256 "$FFMPEG_LEGACY_NAME.zip"
$ffLegacyTmp = Join-Path $Tools "ffmpeg-legacy"
if (Test-Path $ffLegacyTmp) { Remove-Item $ffLegacyTmp -Recurse -Force }
Expand-Zip $ffLegacyZip $ffLegacyTmp
$ffLegacyDest = Join-Path $Stage "ffmpeg-legacy"
New-Item -ItemType Directory -Force -Path $ffLegacyDest | Out-Null
foreach ($f in $FFMPEG_LEGACY_FILES) { Copy-Item (Join-Path $ffLegacyTmp "$FFMPEG_LEGACY_NAME\bin\$f") $ffLegacyDest -Force }

# ---------------------------------------------------------------------------
# 5. Лаунчер
# ---------------------------------------------------------------------------
Step "5/7 Лаунчер Content Farm.exe"
$gcc = $null; $windres = $null
if ($UseSystemMinGW) {
    foreach ($n in @("x86_64-w64-mingw32-gcc", "gcc")) { if (-not $gcc) { $gcc = (Get-Command $n -ErrorAction SilentlyContinue).Source } }
    foreach ($n in @("x86_64-w64-mingw32-windres", "windres")) { if (-not $windres) { $windres = (Get-Command $n -ErrorAction SilentlyContinue).Source } }
    if (-not $gcc -or -not $windres) { Fail "gcc/windres не найдены в PATH. Запустите без -UseSystemMinGW, MinGW скачается сам." }
} else {
    $mingwBin = Join-Path $Tools "mingw64\bin"
    if (-not (Test-Path (Join-Path $mingwBin "gcc.exe"))) {
        $mingwZip = Get-Pinned @($MINGW_URL) $MINGW_SHA256 "winlibs-gcc-16.2.0-ucrt-r2.zip"
        Write-Host "   распаковываю MinGW (минута-другая)…"
        if (Test-Path (Join-Path $Tools "mingw64")) { Remove-Item (Join-Path $Tools "mingw64") -Recurse -Force }
        Expand-Zip $mingwZip $Tools
    }
    $gcc = Join-Path $mingwBin "gcc.exe"
    $windres = Join-Path $mingwBin "windres.exe"
    $env:PATH = "$mingwBin;$env:PATH"   # windres вызывает препроцессор gcc
}
Write-Host "   gcc: $gcc"
$machine = (& $gcc -dumpmachine)
if ($machine -notmatch "x86_64.*mingw") { Fail "нужен 64-битный MinGW, а найден '$machine'" }

$resObj = Join-Path $Tools "res.o"
Push-Location (Join-Path $Root "launcher")
try {
    Invoke-Native $windres @("res.rc", "-O", "coff", "-o", $resObj)
    Invoke-Native $gcc @("-O2", "-mwindows", "-municode", "launcher.c", $resObj, "-o", (Join-Path $Stage "Content Farm.exe"))
} finally { Pop-Location }

# ---------------------------------------------------------------------------
# 6. Код программы и версия
# ---------------------------------------------------------------------------
Step "6/7 Код программы (app), версия $Version"
$appSrc = Join-Path $Root "app"
$appDst = Join-Path $Stage "app"
$appFiles = Get-ChildItem $appSrc -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -ne ".pyc" }
foreach ($f in $appFiles) {
    $rel = $f.FullName.Substring($appSrc.Length + 1)
    $to = Join-Path $appDst $rel
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null
    Copy-Item $f.FullName $to -Force
}
$verFile = Join-Path $appDst "version.py"
$verText = [IO.File]::ReadAllText($verFile, [Text.Encoding]::UTF8)
$verText = [regex]::Replace($verText, '(?m)^VERSION\s*=.*$', "VERSION = `"$Version`"")
[IO.File]::WriteAllText($verFile, $verText, (New-Object Text.UTF8Encoding $false))
Copy-Item (Join-Path $Root "package\*") $Stage -Force

# ---------------------------------------------------------------------------
# 7. Проверка и упаковка
# ---------------------------------------------------------------------------
Step "7/7 Проверка состава и упаковка"
$missing = @()
$expected = Get-Content -Encoding UTF8 (Join-Path $PSScriptRoot "expected-layout.txt") |
    Where-Object { $_ -and -not $_.StartsWith("#") }
foreach ($p in $expected) {
    if (-not (Test-Path -LiteralPath (Join-Path $Stage ($p -replace '/', '\')))) { $missing += $p }
}
foreach ($f in $appFiles) {
    $rel = $f.FullName.Substring($appSrc.Length + 1)
    if (-not (Test-Path -LiteralPath (Join-Path $appDst $rel))) { $missing += "app\$rel" }
}
if ($missing.Count) { Fail ("в сборке не хватает файлов:`n  " + ($missing -join "`n  ")) }
Write-Host "   все $($expected.Count) обязательных путей и $($appFiles.Count) файлов app на месте"

if (-not $SkipSmokeTest) {
    Write-Host "   проверяю, что библиотеки загружаются…"
    $smoke = "import sys; sys.path.insert(0, r'$appDst'); " +
             "import numpy, cv2, av, ctranslate2, onnxruntime, faster_whisper, yt_dlp, anthropic, chat_downloader, truststore, version; " +
             "assert version.VERSION == '$Version', version.VERSION; print('ok', sys.version.split()[0], version.VERSION)"
    Invoke-Native $python @("-c", $smoke)
    Invoke-Native (Join-Path $ffDest "ffmpeg.exe") @("-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=0.2", "-f", "null", "-")
    Invoke-Native (Join-Path $ffLegacyDest "ffmpeg.exe") @("-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=0.2", "-c:v", "libx264", "-f", "null", "-")
    Invoke-Native (Join-Path $Runtime "Scripts\deno.exe") @("--version")
    Get-ChildItem $Stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
}

if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
# Пишем записи вручную: прямые слэши в путях и UTF-8 в именах (для «Прочитай меня.txt»)
$zip = [System.IO.Compression.ZipFile]::Open($ZipPath, [System.IO.Compression.ZipArchiveMode]::Create, [Text.Encoding]::UTF8)
try {
    $base = $StageTop.TrimEnd('\') + '\'
    foreach ($f in (Get-ChildItem $Stage -Recurse -File | Sort-Object FullName)) {
        $name = $f.FullName.Substring($base.Length) -replace '\\', '/'
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f.FullName, $name, [System.IO.Compression.CompressionLevel]::Optimal)
    }
} finally { $zip.Dispose() }

$size = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
$sha = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLower()
Write-Host ""
Write-Host "Готово: $ZipPath ($size МБ)" -ForegroundColor Green
Write-Host "sha256: $sha"
