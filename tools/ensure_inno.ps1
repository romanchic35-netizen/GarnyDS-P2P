# Готовит компилятор установщика Inno Setup (ISCC.exe).
#
# Если Inno Setup уже установлен — ничего не делает. Иначе скачивает
# официальный 64-битный инсталлятор 7.1.1 и ставит его только для текущего
# пользователя (без прав администратора) в %LOCALAPPDATA%\GarnyDS-Build\inno.
#
# Запуск: powershell -ExecutionPolicy Bypass -File tools\ensure_inno.ps1
# Печатает путь к ISCC.exe последней строкой.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Base = Join-Path $env:LOCALAPPDATA 'GarnyDS-Build'
$Downloads = Join-Path $Base 'downloads'
$InnoDir = Join-Path $Base 'inno'
$SetupFile = Join-Path $Downloads 'innosetup-7.1.1-x64.exe'
$InnoUrl = 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe'

function Find-Iscc {
    $candidates = @(
        (Join-Path $InnoDir 'ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 7\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        'C:\Program Files\Inno Setup 7\ISCC.exe',
        'C:\Program Files (x86)\Inno Setup 7\ISCC.exe',
        'C:\Program Files\Inno Setup 6\ISCC.exe',
        'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
    )
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path) { return $path }
    }
    return ''
}

$iscc = Find-Iscc
if ($iscc) {
    Write-Host ("ISCC уже есть: {0}" -f $iscc)
    Write-Output $iscc
    exit 0
}

foreach ($dir in @($Base, $Downloads, $InnoDir)) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

if (-not (Test-Path -LiteralPath $SetupFile)) {
    Write-Host ("скачивание Inno Setup: {0}" -f $InnoUrl)
    $temp = $SetupFile + '.part'
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    # curl.exe идёт по редиректам GitHub и сообщает код ошибки.
    & curl.exe -S -L --fail --retry 3 --retry-delay 2 -o $temp $InnoUrl
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $temp)) {
        throw ("не удалось скачать Inno Setup (код {0})" -f $LASTEXITCODE)
    }
    Move-Item -LiteralPath $temp -Destination $SetupFile -Force
}
$size = [math]::Round((Get-Item -LiteralPath $SetupFile).Length / 1MB, 1)
Write-Host ("инсталлятор Inno Setup: {0} ({1} МБ)" -f $SetupFile, $size)

Write-Host 'тихая установка Inno Setup для текущего пользователя'
$install = Start-Process -FilePath $SetupFile `
    -ArgumentList @(
        '/VERYSILENT',
        '/SUPPRESSMSGBOXES',
        '/NORESTART',
        '/CURRENTUSER',
        ('/DIR="{0}"' -f $InnoDir),
        '/LOG=' + (Join-Path $Base 'inno_setup_log.txt')
    ) -PassThru -Wait -NoNewWindow
if ($install.ExitCode -ne 0) {
    throw ("установка Inno Setup завершилась кодом {0}" -f $install.ExitCode)
}

$iscc = Find-Iscc
if (-not $iscc) {
    throw ('ISCC.exe не найден после установки; ищите его в {0}' -f $InnoDir)
}
Write-Host ("ISCC готов: {0}" -f $iscc)
Write-Output $iscc
