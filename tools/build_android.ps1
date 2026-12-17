# Собирает APK GarnyDS (Chaquopy + встроенный Python-сервер).
#
# Предварительно один раз: powershell -ExecutionPolicy Bypass -File tools\android_setup.ps1
# Запуск:                 powershell -ExecutionPolicy Bypass -File tools\build_android.ps1
#
# Результат: dist\GarnyDS-<версия>-android.apk (версия — из APP_VERSION)
# Лог:       tools\android_build_log.txt

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Падение должно попасть в лог: скрипт запускают отдельным окном.
trap {
    $line = ('[{0}] ОШИБКА: {1} (строка {2})' -f (Get-Date -Format 'HH:mm:ss'), $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
    Write-Host $line
    Add-Content -LiteralPath (Join-Path $PSScriptRoot 'android_build_log.txt') -Value $line -Encoding utf8
    exit 1
}

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Tools = Join-Path $Root 'tools'
$LogFile = Join-Path $Tools 'android_build_log.txt'
$GradleLog = Join-Path $Tools 'android_gradle_log.txt'
$GradleErr = Join-Path $Tools 'android_gradle_error.txt'
$Base = Join-Path $env:LOCALAPPDATA 'GarnyDS-Android'
$JdkDir = Join-Path $Base 'jdk'
$SdkDir = Join-Path $Base 'sdk'
$GradleDir = Join-Path $Base 'gradle'
$GradleExe = Join-Path $GradleDir 'bin\gradle.bat'
$AndroidDir = Join-Path $Root 'android'
$DistDir = Join-Path $Root 'dist'
$ApkSource = Join-Path $AndroidDir 'app\build\outputs\apk\debug\app-debug.apk'
# Версия APK берётся из APP_VERSION, чтобы имя файла не расходилось с приложением.
$MainPy = Join-Path $Root 'app\main.py'
$VersionMatch = Select-String -LiteralPath $MainPy -Pattern '^APP_VERSION = "([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)"' | Select-Object -First 1
if (-not $VersionMatch) { throw "APP_VERSION не найден в app\main.py" }
$AppVersion = $VersionMatch.Matches[0].Groups[1].Value
$ApkTarget = Join-Path $DistDir ('GarnyDS-{0}-android.apk' -f $AppVersion)

if (Test-Path -LiteralPath $LogFile) { Remove-Item -LiteralPath $LogFile -Force }

function Write-Log([string]$Message) {
    $line = ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message)
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding utf8
}

function Stop-With-Hint([string]$Message) {
    Write-Log $Message
    Write-Log 'сначала выполните: powershell -ExecutionPolicy Bypass -File tools\android_setup.ps1'
    exit 1
}

Write-Log '=== GarnyDS: сборка APK ==='

# ------------------------------ Проверки ----------------------------------- #
$JavaExe = Join-Path $JdkDir 'bin\java.exe'
if (-not (Test-Path -LiteralPath $JavaExe)) { Stop-With-Hint 'нет JDK 17' }
if (-not (Test-Path -LiteralPath $GradleExe)) { Stop-With-Hint 'нет Gradle' }
$PlatformJar = Join-Path $SdkDir 'platforms\android-35\android.jar'
if (-not (Test-Path -LiteralPath $PlatformJar)) { Stop-With-Hint 'нет platforms;android-35' }
if (-not (Test-Path -LiteralPath (Join-Path $AndroidDir 'settings.gradle.kts'))) {
    Stop-With-Hint 'нет каталога android с проектом Gradle'
}

# local.properties перезаписываем всегда: путь SDK берётся из настроек скрипта.
$sdkValue = $SdkDir -replace '\\', '/'
Set-Content -LiteralPath (Join-Path $AndroidDir 'local.properties') `
    -Value ('sdk.dir={0}' -f $sdkValue) -Encoding ascii
Write-Log ("SDK: {0}" -f $SdkDir)
Write-Log ("JDK: {0}" -f $JdkDir)

# ------------------------- Иконки и окружение ------------------------------- #
# Python печатает по-русски; без явной настройки кодировки лог получает мусор
# вида "╨▒╨░╨╣╤В" (консоль сборки работает в кодовой странице 866).
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # Окно могло быть запущено без консоли — на сборку это не влияет.
}
Write-Log 'иконки запуска: python tools/make_android_icons.py'
& python (Join-Path $Tools 'make_android_icons.py') | ForEach-Object { Write-Log $_ }
if ($LASTEXITCODE -ne 0) { Write-Log 'не удалось подготовить иконки'; exit 1 }

$env:JAVA_HOME = $JdkDir
$env:ANDROID_HOME = $SdkDir
$env:ANDROID_SDK_ROOT = $SdkDir
$env:PATH = '{0};{1};{2}' -f (Join-Path $JdkDir 'bin'), (Join-Path $SdkDir 'platform-tools'), $env:PATH
$env:GRADLE_USER_HOME = Join-Path $Base 'gradle-home'

# -------------------------------- Gradle ----------------------------------- #
foreach ($file in @($GradleLog, $GradleErr)) {
    if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
}
Write-Log 'gradle assembleDebug (первая сборка скачивает зависимости Chaquopy)'

$started = Get-Date
$process = Start-Process -FilePath $GradleExe `
    -ArgumentList @('--no-daemon', '--stacktrace', 'assembleDebug') `
    -WorkingDirectory $AndroidDir `
    -RedirectStandardOutput $GradleLog `
    -RedirectStandardError $GradleErr `
    -NoNewWindow -PassThru -Wait
$code = $process.ExitCode
$elapsed = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
Write-Log ("gradle завершён с кодом {0} за {1} мин" -f $code, $elapsed)

if ($code -ne 0) {
    foreach ($file in @($GradleLog, $GradleErr)) {
        if (Test-Path -LiteralPath $file) {
            Write-Log ("--- {0} (последние 40 строк) ---" -f (Split-Path -Leaf $file))
            Get-Content -LiteralPath $file -Tail 40 | ForEach-Object { Write-Log $_ }
        }
    }
    exit $code
}

if (-not (Test-Path -LiteralPath $ApkSource)) {
    Write-Log ("APK не найден: {0}" -f $ApkSource)
    exit 1
}

if (-not (Test-Path -LiteralPath $DistDir)) {
    New-Item -ItemType Directory -Path $DistDir -Force | Out-Null
}
Copy-Item -LiteralPath $ApkSource -Destination $ApkTarget -Force
$size = [math]::Round((Get-Item -LiteralPath $ApkTarget).Length / 1MB, 1)
Write-Log ("APK готов: {0} ({1} МБ)" -f $ApkTarget, $size)
Write-Log ('установка на телефон: adb install -r "dist\GarnyDS-{0}-android.apk"' -f $AppVersion)
exit 0
