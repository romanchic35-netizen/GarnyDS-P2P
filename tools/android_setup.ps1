# Скачивает инструменты для сборки APK GarnyDS (Chaquopy + встроенный сервер).
#
#   JDK 17 (Temurin)        -> %LOCALAPPDATA%\GarnyDS-Android\jdk
#   Android cmdline-tools   -> %LOCALAPPDATA%\GarnyDS-Android\sdk
#   platform-tools, android-35, build-tools 35.0.0
#   Gradle 8.11.1           -> %LOCALAPPDATA%\GarnyDS-Android\gradle
#
# Скрипт идемпотентный: повторный запуск ничего не скачивает заново.
# Лог: tools\android_setup_log.txt
#
# Запуск: powershell -ExecutionPolicy Bypass -File tools\android_setup.ps1

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Любая необработанная ошибка должна попасть в лог и в код возврата: скрипт
# запускают отдельным окном, и без этого причина падения теряется.
trap {
    $line = ('[{0}] ОШИБКА: {1} (строка {2})' -f (Get-Date -Format 'HH:mm:ss'), $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
    Write-Host $line
    Add-Content -LiteralPath (Join-Path $PSScriptRoot 'android_setup_log.txt') -Value $line -Encoding utf8
    exit 1
}

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Tools = Join-Path $Root 'tools'
$LogFile = Join-Path $Tools 'android_setup_log.txt'
$Base = Join-Path $env:LOCALAPPDATA 'GarnyDS-Android'
$JdkDir = Join-Path $Base 'jdk'
$SdkDir = Join-Path $Base 'sdk'
$GradleDir = Join-Path $Base 'gradle'
$Downloads = Join-Path $Base 'downloads'

$JdkUrl = 'https://api.adoptium.net/v3/binary/latest/17/ga/windows/x64/jdk/hotspot/normal/eclipse'
$SdkUrl = 'https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip'
$GradleUrl = 'https://services.gradle.org/distributions/gradle-8.11.1-bin.zip'

function Write-Log([string]$Message) {
    $line = ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message)
    Write-Host $line
    Add-Content -LiteralPath $LogFile -Value $line -Encoding utf8
}

function New-Dir([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Get-File([string]$Url, [string]$Target) {
    if (Test-Path -LiteralPath $Target) {
        $size = [math]::Round((Get-Item -LiteralPath $Target).Length / 1MB, 1)
        Write-Log ("уже скачано: {0} ({1} МБ)" -f (Split-Path -Leaf $Target), $size)
        return
    }
    Write-Log ("скачивание: {0}" -f $Url)
    $temp = $Target + '.part'
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    # curl.exe есть в Windows 10/11: он корректно проходит цепочку редиректов
    # GitHub (services.gradle.org -> release-assets) и сообщает код ошибки.
    $curl = Get-Command 'curl.exe' -ErrorAction SilentlyContinue
    if ($curl) {
        $errFile = $Target + '.curl.txt'
        if (Test-Path -LiteralPath $errFile) { Remove-Item -LiteralPath $errFile -Force }
        $process = Start-Process -FilePath $curl.Source `
            -ArgumentList @('-L', '--fail', '--retry', '3', '--retry-delay', '3', '-o', $temp, $Url) `
            -WindowStyle Hidden -PassThru -Wait -RedirectStandardError $errFile
        if ($process.ExitCode -ne 0) {
            $details = ''
            if (Test-Path -LiteralPath $errFile) {
                $details = ((Get-Content -LiteralPath $errFile -Tail 5) -join ' ').Trim()
            }
            throw ('curl код {0}: {1}' -f $process.ExitCode, $details)
        }
    } else {
        $client = New-Object System.Net.WebClient
        $client.Headers.Add('User-Agent', 'GarnyDS-Setup')
        try {
            $client.DownloadFile($Url, $temp)
        } finally {
            $client.Dispose()
        }
    }
    Move-Item -LiteralPath $temp -Destination $Target -Force
    $size = [math]::Round((Get-Item -LiteralPath $Target).Length / 1MB, 1)
    Write-Log ("готово: {0} ({1} МБ)" -f (Split-Path -Leaf $Target), $size)
}

function Expand-Zip([string]$Zip, [string]$Target) {
    New-Dir $Target
    Write-Log ("распаковка: {0}" -f (Split-Path -Leaf $Zip))
    Expand-Archive -LiteralPath $Zip -DestinationPath $Target -Force
}

New-Dir $Base
New-Dir $Downloads
New-Dir $Tools
Write-Log '=== GarnyDS: подготовка Android-инструментов ==='
Write-Log ("каталог: {0}" -f $Base)

# ------------------------------- JDK 17 ------------------------------------ #
$JavaExe = Join-Path $JdkDir 'bin\java.exe'
if (Test-Path -LiteralPath $JavaExe) {
    Write-Log ("JDK уже установлен: {0}" -f $JdkDir)
} else {
    $zip = Join-Path $Downloads 'temurin-jdk17.zip'
    Get-File $JdkUrl $zip
    $tmp = Join-Path $Downloads 'jdk-extract'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    Expand-Zip $zip $tmp
    $inner = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
    if (-not $inner) { throw 'в архиве JDK нет каталога' }
    if (Test-Path -LiteralPath $JdkDir) { Remove-Item -LiteralPath $JdkDir -Recurse -Force }
    Move-Item -LiteralPath $inner.FullName -Destination $JdkDir
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log ("JDK 17 установлен: {0}" -f $JdkDir)
}
$env:JAVA_HOME = $JdkDir
$env:PATH = (Join-Path $JdkDir 'bin') + ';' + $env:PATH

# --------------------------- Android cmdline-tools -------------------------- #
$LatestTools = Join-Path $SdkDir 'cmdline-tools\latest'
$SdkManager = Join-Path $LatestTools 'bin\sdkmanager.bat'
if (Test-Path -LiteralPath $SdkManager) {
    Write-Log 'cmdline-tools уже установлены'
} else {
    $zip = Join-Path $Downloads 'commandlinetools-win.zip'
    Get-File $SdkUrl $zip
    $tmp = Join-Path $Downloads 'cmdline-extract'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    Expand-Zip $zip $tmp
    New-Dir (Join-Path $SdkDir 'cmdline-tools')
    if (Test-Path -LiteralPath $LatestTools) { Remove-Item -LiteralPath $LatestTools -Recurse -Force }
    Move-Item -LiteralPath (Join-Path $tmp 'cmdline-tools') -Destination $LatestTools
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log ("cmdline-tools установлены: {0}" -f $LatestTools)
}

Write-Log ("JAVA_HOME={0}" -f $env:JAVA_HOME)


# ------------------------- Пакеты SDK и лицензии ---------------------------- #
$env:ANDROID_HOME = $SdkDir
$env:ANDROID_SDK_ROOT = $SdkDir
Write-Log 'принятие лицензий Android SDK'
# sdkmanager спрашивает подтверждение лицензий в stdin: ответы отдаём файлом,
# иначе Start-Process не сможет работать без окна.
$YesFile = Join-Path $Downloads 'yes.txt'
Set-Content -LiteralPath $YesFile -Value ((1..60 | ForEach-Object { 'y' }) -join "`r`n") -Encoding ascii

function Invoke-SdkManager([string[]]$SdkArgs, [string]$Tag) {
    $out = Join-Path $Downloads ('sdk-' + $Tag + '.out.txt')
    $err = Join-Path $Downloads ('sdk-' + $Tag + '.err.txt')
    $proc = Start-Process -FilePath $SdkManager -ArgumentList $SdkArgs `
        -RedirectStandardInput $YesFile -RedirectStandardOutput $out `
        -RedirectStandardError $err -NoNewWindow -PassThru -Wait
    foreach ($file in @($out, $err)) {
        if (Test-Path -LiteralPath $file) {
            Get-Content -LiteralPath $file | Where-Object { $_.Trim() } | ForEach-Object {
                Add-Content -LiteralPath $LogFile -Value $_ -Encoding utf8
            }
        }
    }
    Write-Log ("sdkmanager {0}: код {1}" -f $Tag, $proc.ExitCode)
    return $proc.ExitCode
}

Invoke-SdkManager @('--licenses', ("--sdk_root=" + $SdkDir)) 'licenses' | Out-Null
$packages = @(
    'platform-tools',
    'platforms;android-35',
    'build-tools;35.0.0'
)
foreach ($package in $packages) {
    Write-Log ("пакет SDK: {0}" -f $package)
    Invoke-SdkManager @(("--sdk_root=" + $SdkDir), $package) ($package -replace '[^a-zA-Z0-9]+', '-') | Out-Null
}
$PlatformJar = Join-Path $SdkDir 'platforms\android-35\android.jar'
if (-not (Test-Path -LiteralPath $PlatformJar)) {
    throw ('platforms;android-35 не установился — android.jar не найден в ' + $SdkDir)
}

Write-Log 'пакеты SDK готовы (platform-tools, platforms;android-35, build-tools;35.0.0)'

# -------------------------------- Gradle ------------------------------------ #
$GradleExe = Join-Path $GradleDir 'bin\gradle.bat'
if (Test-Path -LiteralPath $GradleExe) {
    Write-Log ("Gradle уже установлен: {0}" -f $GradleDir)
} else {
    $zip = Join-Path $Downloads 'gradle-8.11.1-bin.zip'
    Get-File $GradleUrl $zip
    $tmp = Join-Path $Downloads 'gradle-extract'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    Expand-Zip $zip $tmp
    $inner = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
    if (-not $inner) { throw 'в архиве Gradle нет каталога' }
    if (Test-Path -LiteralPath $GradleDir) { Remove-Item -LiteralPath $GradleDir -Recurse -Force }
    Move-Item -LiteralPath $inner.FullName -Destination $GradleDir
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log ("Gradle 8.11.1 установлен: {0}" -f $GradleDir)
}

# ----------------------------- local.properties ----------------------------- #
$AndroidDir = Join-Path $Root 'android'
New-Dir $AndroidDir
$LocalProps = Join-Path $AndroidDir 'local.properties'
$sdkValue = $SdkDir -replace '\\', '/'
Set-Content -LiteralPath $LocalProps -Value ("sdk.dir={0}" -f $sdkValue) -Encoding ascii
Write-Log ("local.properties: sdk.dir={0}" -f $SdkDir)

Write-Log '=== Инструменты готовы ==='
Write-Log ("JAVA_HOME={0}" -f $JdkDir)
Write-Log ("ANDROID_HOME={0}" -f $SdkDir)
Write-Log ("GRADLE={0}" -f $GradleExe)
exit 0

