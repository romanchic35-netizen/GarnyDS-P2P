# Собирает установщик GarnyDS (Inno Setup) в оформлении приложения.
#
# Запуск: powershell -ExecutionPolicy Bypass -File tools\build_installer.ps1
#
# Что делает:
#   1. берёт версию из APP_VERSION (app/main.py);
#   2. при необходимости пересобирает dist\GarnyDS\GarnyDS.exe (tools\build.ps1);
#   3. ставит Inno Setup, если компилятора ещё нет (tools\ensure_inno.ps1);
#   4. рисует фирменные картинки мастера (tools\make_installer_assets.py);
#   5. компилирует tools\installer.iss -> dist\GarnyDS-<версия>-setup.exe.
#
# Лог: tools\installer_build_log.txt

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

trap {
    $line = ('[{0}] ОШИБКА: {1} (строка {2})' -f (Get-Date -Format 'HH:mm:ss'), $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding utf8
    exit 1
}

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Tools = Join-Path $Root 'tools'
$Dist = Join-Path $Root 'dist'
$LogFile = Join-Path $Tools 'installer_build_log.txt'
$IssFile = Join-Path $Tools 'installer.iss'
$Exe = Join-Path $Dist 'GarnyDS\GarnyDS.exe'
$Internal = Join-Path $Dist 'GarnyDS\_internal'

if (Test-Path -LiteralPath $LogFile) { Remove-Item -LiteralPath $LogFile -Force }

function Write-Log([string]$Message) {
    $line = ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message)
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding utf8
}

Write-Log '=== GarnyDS: сборка установщика ==='

# ------------------------------- Версия ------------------------------------ #
$versionLine = Select-String -LiteralPath (Join-Path $Root 'app\main.py') -Pattern '^APP_VERSION = "([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)"'
if (-not $versionLine) { throw 'в app/main.py не найден APP_VERSION' }
$version = $versionLine.Matches[0].Groups[1].Value
Write-Log ("версия приложения: {0}" -f $version)

# ---------------------- Готова ли onedir-сборка ----------------------------- #
$needBuild = $true
if ((Test-Path -LiteralPath $Exe) -and (Test-Path -LiteralPath $Internal)) {
    $exeTime = (Get-Item -LiteralPath $Exe).LastWriteTimeUtc
    $sources = Get-ChildItem -LiteralPath (Join-Path $Root 'app') -Recurse -File -Include *.py,*.html,*.css,*.js,*.png,*.ico,*.svg,*.woff2 -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\__pycache__\\' }
    $newest = ($sources | Measure-Object -Property LastWriteTimeUtc -Maximum).Maximum
    $needBuild = ($null -ne $newest) -and ($newest -gt $exeTime)
    Write-Log ("GarnyDS.exe: {0}, исходники: {1}" -f $exeTime.ToLocalTime(), $newest.ToLocalTime())
}

if ($needBuild) {
    Write-Log 'пересборка dist\GarnyDS (tools/build.ps1)'
    & (Join-Path $Tools 'build.ps1')
    if (-not (Test-Path -LiteralPath $Exe)) { throw 'dist\GarnyDS\GarnyDS.exe не собран' }
    if (-not (Test-Path -LiteralPath $Internal)) { throw 'dist\GarnyDS\_internal не собран' }
} else {
    Write-Log 'сборка новее исходников — пересборка не нужна'
}

# ------------------------- Компилятор Inno Setup ---------------------------- #
Write-Log 'проверка Inno Setup'
$iscc = (& (Join-Path $Tools 'ensure_inno.ps1') | Select-Object -Last 1)
if (-not (Test-Path -LiteralPath $iscc)) { throw ("ISCC.exe не найден: {0}" -f $iscc) }
Write-Log ("ISCC: {0}" -f $iscc)

# ---------------------------- Оформление мастера ---------------------------- #
Write-Log 'картинки установщика: python tools/make_installer_assets.py'
& python (Join-Path $Tools 'make_installer_assets.py') | ForEach-Object { Write-Log $_ }
if ($LASTEXITCODE -ne 0) { throw 'не удалось подготовить картинки установщика' }

# ------------------------------- Компиляция -------------------------------- #
if (-not (Test-Path -LiteralPath $Dist)) {
    New-Item -ItemType Directory -Path $Dist -Force | Out-Null
}

$setup = Join-Path $Dist ("GarnyDS-{0}-setup.exe" -f $version)
if (Test-Path -LiteralPath $setup) { Remove-Item -LiteralPath $setup -Force }

Write-Log ("ISCC: {0} /DAppVersion={1}" -f $IssFile, $version)
$compileLog = Join-Path $Tools 'installer_compile_log.txt'
& $iscc "/DAppVersion=$version" "/Q" $IssFile > $compileLog 2>&1
$code = $LASTEXITCODE
if (Test-Path -LiteralPath $compileLog) {
    Get-Content -LiteralPath $compileLog | ForEach-Object { Write-Log $_ }
}
if ($code -ne 0) { throw ("компиляция установщика завершилась кодом {0}" -f $code) }
if (-not (Test-Path -LiteralPath $setup)) { throw ("установщик не появился: {0}" -f $setup) }

$size = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB, 1)
Write-Log ("готово: {0} ({1} МБ)" -f $setup, $size)
Write-Log '=== Сборка установщика завершена ==='
exit 0
