# Сборка dist\GarnyDS\ (onedir: GarnyDS.exe + _internal\).
# Запуск из корня проекта: powershell -NoProfile -ExecutionPolicy Bypass -File tools\build.ps1
# (запускать в обычной консоли: PyInstaller печатает прогресс в вывод, сборка ~60 c)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

# Python берём из PATH: путь к интерпретатору у каждого свой.
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    Write-Host 'Python не найден в PATH. Установите Python 3.10+ и повторите сборку.'
    exit 1
}

$log = Join-Path $root 'tools\build_log.txt'
"=== Сборка: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===" | Set-Content -LiteralPath $log -Encoding utf8

# Прошлые сборки (в том числе onefile dist\GarnyDS.exe) удаляются, чтобы рядом
# не осталось двух разных версий программы.
$oldOnefile = Join-Path $root 'dist\GarnyDS.exe'
if (Test-Path -LiteralPath $oldOnefile) {
    Remove-Item -LiteralPath $oldOnefile -Force
    Add-Content -LiteralPath $log -Value 'удалён прежний onefile: dist\GarnyDS.exe' -Encoding utf8
}
$oldDir = Join-Path $root 'dist\GarnyDS'
if (Test-Path -LiteralPath $oldDir) {
    Remove-Item -LiteralPath $oldDir -Recurse -Force
    Add-Content -LiteralPath $log -Value 'удалена прежняя папка: dist\GarnyDS' -Encoding utf8
}

$arguments = @(
    '-m', 'PyInstaller',
    '--noconfirm',
    '--clean',
    # Режим экономии ресурсов (проверяет tools/perf_mode_check.py):
    # optimize=1 — байткод без докстрингов и assert (меньше и быстрее),
    # --noupx — без сжатия UPX (UPX распаковывает секции при каждом запуске
    # и заметно замедляет старт программы).
    '--optimize', '1',
    '--noupx',
    # onedir: программа ставится папкой (GarnyDS.exe + _internal\), поэтому при
    # запуске не распаковывает себя в %TEMP%\_MEI* и стартует заметно быстрее.
    '--onedir',
    '--windowed',
    # Служба туннеля WireGuard и драйвер wintun.dll требуют прав администратора,
    # raw-сокеты UDP-ретранслятора тоже: сборка сразу запрашивает UAC.
    '--uac-admin',
    '--name', 'GarnyDS',
    '--icon', 'app/static/icon.ico',
    '--add-data', 'app/static;static',
    '--hidden-import', 'uvicorn.logging',
    '--hidden-import', 'uvicorn.loops.auto',
    '--hidden-import', 'uvicorn.protocols.http.auto',
    '--hidden-import', 'uvicorn.protocols.websockets.auto',
    '--hidden-import', 'uvicorn.protocols.websockets.websockets_sansio_impl',
    '--hidden-import', 'uvicorn.lifespan.on',
    '--hidden-import', 'webview.platforms.edgechromium',
    '--hidden-import', 'clr',
    '--hidden-import', 'cryptography',
    '--hidden-import', 'cryptography.hazmat.backends.openssl',
    '--hidden-import', 'cryptography.hazmat.primitives.asymmetric.rsa',
    '--hidden-import', 'cryptography.hazmat.primitives.asymmetric.x25519',
    '--hidden-import', 'cryptography.hazmat.primitives.serialization',
    '--hidden-import', 'cryptography.x509',
    '--hidden-import', 'upnp_helper',
    # Виртуальная LAN: wireguard.exe/wintun.dll НЕ упаковываются. Официальный
    # клиент WireGuard ищется в системе (реестр, PATH, Program Files) или
    # указывается вручную; драйвер туннеля ставит сам wireguard.exe.
    '--hidden-import', 'lan_vpn',
    '--hidden-import', 'udp_relay',
    # Кинозал: интернет-ссылки разбираются на сервере через yt-dlp, поэтому
    # пакет и его ленивые экстракторы обязаны попасть в сборку.
    '--hidden-import', 'yt_dlp',
    '--hidden-import', 'yt_dlp.extractor.lazy_extractors',
    # Почта: приглашения по SMTP/IMAP. Модуль подключается мягко (без
    # cryptography он просто не грузится), поэтому PyInstaller должен видеть
    # его явно, вместе с используемыми в нём пакетами стандартной библиотеки.
    '--hidden-import', 'email_invite',
    '--hidden-import', 'smtplib',
    '--hidden-import', 'imaplib',
    '--hidden-import', 'email',
    '--hidden-import', 'email.policy',
    '--hidden-import', 'email.message',
    '--hidden-import', 'email.utils',
    # Автообновление: проверка релиза GitHub, загрузка и запуск установщика.
    '--hidden-import', 'updater',
    'app/main.py'
)

$outLog = Join-Path $root 'tools\build_out.txt'
$errLog = Join-Path $root 'tools\build_err.txt'
$proc = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $root `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru -Wait
$code = $proc.ExitCode
if (Test-Path $errLog) {
    Get-Content -LiteralPath $errLog | Add-Content -LiteralPath $log -Encoding utf8
}
if (Test-Path $outLog) {
    Get-Content -LiteralPath $outLog | Add-Content -LiteralPath $log -Encoding utf8
}
$exe = Join-Path $root 'dist\GarnyDS\GarnyDS.exe'
$internal = Join-Path $root 'dist\GarnyDS\_internal'
if ((Test-Path $exe) -and (Test-Path $internal) -and $code -eq 0) {
    # Кинозал: ffmpeg.exe кладётся рядом с GarnyDS.exe (см. app/cinema_transcode.py),
    # поэтому MKV/HEVC/AC-3 играются без установки чего-либо в систему.
    $ffmpegSrc = Join-Path $root 'tools\ffmpeg'
    $ffmpegDst = Join-Path $root 'dist\GarnyDS'
    $ffmpegExe = Join-Path $ffmpegSrc 'ffmpeg.exe'
    if (Test-Path -LiteralPath $ffmpegExe) {
        Copy-Item -LiteralPath $ffmpegExe -Destination $ffmpegDst -Force
        Add-Content -LiteralPath $log -Value 'ffmpeg.exe скопирован в папку сборки (перекодирование кинозала)' -Encoding utf8
    } else {
        Add-Content -LiteralPath $log -Value 'ПРЕДУПРЕЖДЕНИЕ: tools\ffmpeg\ffmpeg.exe не найден — кинозал сыграет только MP4/H.264' -Encoding utf8
    }
    # GPL v3: рядом с ffmpeg.exe должна лежать лицензия и памятка об источнике.
    foreach ($extra in @('LICENSE.txt', 'README.txt')) {
        $extraSrc = Join-Path $ffmpegSrc $extra
        if (Test-Path -LiteralPath $extraSrc) {
            Copy-Item -LiteralPath $extraSrc -Destination $ffmpegDst -Force
        }
    }
    $info = Get-Item $exe
    $total = (Get-ChildItem -LiteralPath (Join-Path $root 'dist\GarnyDS') -Recurse -File |
        Measure-Object -Property Length -Sum).Sum
    $size = [math]::Round($info.Length / 1MB, 1)
    $totalMb = [math]::Round($total / 1MB, 1)
    Add-Content -LiteralPath $log -Value "=== OK: $($info.FullName) ($size МБ), папка сборки $totalMb МБ ===" -Encoding utf8
} else {
    Add-Content -LiteralPath $log -Value "=== ОШИБКА: код $code, dist\GarnyDS\GarnyDS.exe или _internal отсутствует ===" -Encoding utf8
}

Add-Content -LiteralPath $log -Value '=== Сборка завершена ===' -Encoding utf8
