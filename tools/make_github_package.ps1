# Готовит папку для публикации GarnyDS на GitHub.
#
#   <Куда>\repo\      — только исходники: то, что попадает в git;
#   <Куда>\release\   — готовые файлы для прикрепления к релизу (setup.exe, apk);
#   <Куда>\КАК-ОПУБЛИКОВАТЬ.md — пошаговая инструкция по загрузке.
#
# Запуск из корня проекта:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\make_github_package.ps1
# Другая папка назначения:
#   ... -File tools\make_github_package.ps1 -Destination 'D:\GarnyDS-github'

param(
    [string]$Destination = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

if (-not $Destination) {
    $Destination = Join-Path (Split-Path -Parent $root) 'GarnyDS-github'
}
$repo = Join-Path $Destination 'repo'
$release = Join-Path $Destination 'release'
$log = Join-Path $root 'tools\github_package_log.txt'
"=== сборка пакета для GitHub: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===" |
    Set-Content -LiteralPath $log -Encoding utf8

function Write-Step([string]$text) {
    Write-Host $text
    Add-Content -LiteralPath $log -Value $text -Encoding utf8
}

function Copy-One([string]$source, [string]$baseDir, [string]$targetDir) {
    $rel = $source.Substring($baseDir.Length).TrimStart('\')
    $dest = Join-Path $targetDir $rel
    $parent = Split-Path -Parent $dest
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Copy-Item -LiteralPath $source -Destination $dest -Force
}

# Чужой клон затирать нельзя: в repo\.git лежит история, которой нет в проекте.
if (Test-Path -LiteralPath (Join-Path $repo '.git')) {
    Write-Step "ОШИБКА: $repo — уже git-репозиторий с историей, сборка отменена."
    exit 1
}

# Прошлый результат сборки удаляем, чтобы в папке не осталось старых файлов.
foreach ($dir in @($repo, $release)) {
    if (Test-Path -LiteralPath $dir) {
        Remove-Item -LiteralPath $dir -Recurse -Force
    }
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

Write-Step "назначение: $Destination"

# --- Корневые файлы, без которых репозиторий не соберётся и не запустится ---
$rootFiles = @(
    'README.md',
    'LICENSE',
    'requirements.txt',
    '.gitignore',
    '.gitattributes'
)
foreach ($name in $rootFiles) {
    $path = Join-Path $root $name
    if (-not (Test-Path -LiteralPath $path)) {
        Write-Step "ОШИБКА: нет файла $name"
        exit 1
    }
    Copy-One $path $root $repo
}
Write-Step "корневые файлы: $($rootFiles.Count)"

# --- Настольное приложение: весь app\ без байткода ---
$appBase = Join-Path $root 'app'
$appFiles = Get-ChildItem -LiteralPath $appBase -Recurse -File | Where-Object {
    $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -notin @('.pyc', '.pyo')
}
foreach ($file in $appFiles) {
    Copy-One $file.FullName $root $repo
}
Write-Step "app: $($appFiles.Count) файлов"

# --- Android-проект: только исходники и настройки Gradle ---
$androidBase = Join-Path $root 'android'
$androidFiles = @()
if (Test-Path -LiteralPath $androidBase) {
    $androidFiles = Get-ChildItem -LiteralPath $androidBase -Recurse -File | Where-Object {
        $rel = $_.FullName.Substring($androidBase.Length).TrimStart('\')
        $_.Name -ne 'local.properties' -and
        $rel -notmatch '(^|\\)(build|\.gradle|\.kotlin)(\\|$)' -and
        $rel -notmatch '__pycache__' -and
        $_.Extension -notin @('.pyc', '.pyo')
    }
    foreach ($file in $androidFiles) {
        Copy-One $file.FullName $root $repo
    }
}
Write-Step "android: $($androidFiles.Count) файлов"

# --- tools: служебные скрипты и картинки мастера установки ---
$toolsBase = Join-Path $root 'tools'
$toolsFiles = Get-ChildItem -LiteralPath $toolsBase -Recurse -File | Where-Object {
    $rel = $_.FullName.Substring($toolsBase.Length).TrimStart('\')
    $_.FullName -notmatch '__pycache__' -and (
        $_.Extension -in @('.py', '.ps1', '.iss') -or
        $rel -like 'installer\*.png'
    )
}
foreach ($file in $toolsFiles) {
    Copy-One $file.FullName $root $repo
}
Write-Step "tools: $($toolsFiles.Count) файлов"

# --- Настройки редактора (переносимая часть) ---
$vscode = Join-Path $root '.vscode\settings.json'
if (Test-Path -LiteralPath $vscode) {
    Copy-One $vscode $root $repo
    Write-Step 'добавлены настройки VS Code'
}

# --- Файлы для релиза: установщик и APK ---
$distDir = Join-Path $root 'dist'
$releaseFiles = @()
if (Test-Path -LiteralPath $distDir) {
    $candidates = Get-ChildItem -LiteralPath $distDir -File | Where-Object {
        ($_.Name -like 'GarnyDS-*-setup.exe' -and $_.Name -notlike '*preview*') -or
        $_.Extension -eq '.apk'
    }
    foreach ($file in $candidates) {
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $release $file.Name) -Force
        $releaseFiles += $file.Name
    }
}
foreach ($name in $releaseFiles) {
    $size = (Get-Item -LiteralPath (Join-Path $release $name)).Length / 1MB
    Write-Step ("релиз: {0} ({1:N1} МБ)" -f $name, $size)
}
if ($releaseFiles.Count -eq 0) {
    Write-Step 'ОШИБКА: в dist нет ни установщика, ни APK — прикрепить к релизу нечего'
}

# Контрольные суммы: по ним пользователь проверит скачанный файл.
if ($releaseFiles.Count -gt 0) {
    $sums = foreach ($name in $releaseFiles) {
        $hash = (Get-FileHash -LiteralPath (Join-Path $release $name) -Algorithm SHA256).Hash.ToLower()
        "$hash *$name"
    }
    $sums | Set-Content -LiteralPath (Join-Path $release 'SHA256SUMS.txt') -Encoding utf8
    Write-Step 'контрольные суммы: SHA256SUMS.txt'
}

# --- Инструкция по публикации (лежит рядом, в репозиторий не попадает) ---
$guide = Join-Path $toolsBase 'github_publish_guide.md'
if (Test-Path -LiteralPath $guide) {
    Copy-Item -LiteralPath $guide -Destination (Join-Path $Destination 'КАК-ОПУБЛИКОВАТЬ.md') -Force
    Write-Step 'инструкция: КАК-ОПУБЛИКОВАТЬ.md'
}

# --- Проверка результата ---
$repoFiles = Get-ChildItem -LiteralPath $repo -Recurse -File
$repoSize = [math]::Round((($repoFiles | Measure-Object -Property Length -Sum).Sum) / 1MB, 1)
Write-Step "repo: $($repoFiles.Count) файлов, $repoSize МБ"

$mustHave = @(
    'README.md', 'LICENSE', 'requirements.txt', '.gitignore', '.gitattributes',
    'app\main.py', 'app\games.py', 'app\static\app.js', 'app\static\index.html',
    'app\static\styles.css', 'app\static\icon.ico',
    'android\app\build.gradle.kts', 'android\settings.gradle.kts',
    'tools\build.ps1', 'tools\build_installer.ps1', 'tools\installer.iss',
    'tools\install_deps.ps1'
)
$missing = $mustHave | Where-Object { -not (Test-Path -LiteralPath (Join-Path $repo $_)) }
if ($missing.Count -gt 0) {
    Write-Step "ОШИБКА: в пакете нет файлов: $($missing -join ', ')"
    exit 1
}
Write-Step "обязательные файлы на месте: $($mustHave.Count)"

$junk = $repoFiles | Where-Object {
    $_.Extension -in @('.exe', '.apk', '.dll', '.zip', '.log', '.pyc', '.pyo', '.pem', '.key') -or
    $_.FullName -match '\\__pycache__\\|chrome_profile|rnnoise_dl|_shots\\|\\build\\|\\\.gradle\\'
}
if ($junk.Count -gt 0) {
    Write-Step "ОШИБКА: в repo попал мусор: $(($junk | ForEach-Object { $_.Name }) -join ', ')"
    exit 1
}
Write-Step 'в repo нет exe/apk/логов/кэшей'

Write-Step "=== готово: $Destination ==="
