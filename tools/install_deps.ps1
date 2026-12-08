# Ставит зависимости настольной версии GarnyDS (Python 3.10+ должен быть в PATH).
# Запуск из корня проекта: powershell -ExecutionPolicy Bypass -File tools\install_deps.ps1
$ErrorActionPreference = 'Continue'

$log = Join-Path $PSScriptRoot 'install_deps.log'
$marker = Join-Path $PSScriptRoot 'install_DONE.txt'
if (Test-Path -LiteralPath $marker) { Remove-Item -LiteralPath $marker -Force }
Set-Content -LiteralPath $log -Value "START $(Get-Date -Format o)"

# Python берём из PATH: путь к интерпретатору у каждого свой.
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    Add-Content -LiteralPath $log -Value 'Python не найден в PATH'
    Write-Host 'Python не найден в PATH. Установите Python 3.10+ и повторите.'
    exit 1
}
Add-Content -LiteralPath $log -Value "python: $python"

# Те же пакеты, что в requirements.txt; pyinstaller нужен только для сборки exe.
$packages = @(
    'fastapi',
    'uvicorn[standard]',
    'websockets',
    'pywebview',
    'pythonnet',
    'cryptography',
    'psutil',
    'python-chess',
    'yt-dlp',
    'pyinstaller'
)

foreach ($pkg in $packages) {
    Add-Content -LiteralPath $log -Value "=== installing $pkg ==="
    & $python -m pip install $pkg --disable-pip-version-check --no-input 2>&1 |
        Add-Content -LiteralPath $log
    Add-Content -LiteralPath $log -Value "=== exit code: $LASTEXITCODE for $pkg ==="
}

& $python -c "import fastapi, uvicorn, webview, websockets, cryptography, psutil, chess, yt_dlp, PyInstaller; print('ALL OK')" 2>&1 |
    Add-Content -LiteralPath $log
Set-Content -LiteralPath $marker -Value "DONE $(Get-Date -Format o)"
Write-Host "готово, журнал: $log"
