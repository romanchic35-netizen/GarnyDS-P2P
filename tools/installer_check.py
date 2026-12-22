"""Проверка собранного установщика dist\\GarnyDS-<версия>-setup.exe без запуска.

Скрипт читает ресурс VersionInfo через Windows API (version.dll) и сверяет:
  * версию установщика с APP_VERSION в app/main.py;
  * что onedir-сборка dist\\GarnyDS (GarnyDS.exe + _internal) новее исходников;
  * что установщик упаковал папку сборки, а не одиночный exe;
  * что tools\\installer.iss не разошёлся с версией приложения;
  * что запуск программы после установки идёт через shellexec: GarnyDS.exe собран
    с --uac-admin (манифест requireAdministrator), а записи [Run] с postinstall
    по умолчанию выполняются без повышения (runasoriginaluser) — CreateProcess
    возвращал код 740 и галочка «Запустить GarnyDS» не работала;
  * что мастер оформлен в палитре приложения: PNG-картинки мастера нужных
    размеров, фон страниц для светлой и тёмной темы Windows, фирменные цвета
    и стиль мастера (tools\\make_installer_assets.py + styles.css).

Запуск: python tools/installer_check.py
Отчёт: tools/installer_check.txt
"""

from __future__ import annotations

import ctypes
import pathlib
import re
import struct
import sys
from ctypes import wintypes

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN_PY = ROOT / "app" / "main.py"
ISS = ROOT / "tools" / "installer.iss"
ASSETS = ROOT / "tools" / "installer"
GENERATOR = ROOT / "tools" / "make_installer_assets.py"
LOGO = ROOT / "app" / "bear_ico.png"
DIST = ROOT / "dist"
APP_DIR = DIST / "GarnyDS"
EXE = APP_DIR / "GarnyDS.exe"
INTERNAL = APP_DIR / "_internal"
OUT = ROOT / "tools" / "installer_check.txt"

# Ожидаемые картинки мастера: имя -> размеры в пикселях. Крупная картинка
# (164x314) и картинка заголовка (55x55) — стандарт Inno Setup; фон страниц
# рисуется 2x от 150% DPI в пропорции 497:360 (Inno растягивает его сам).
EXPECTED_IMAGES = {
    "wizard-large.png": (164, 314),
    "wizard-small.png": (55, 55),
    "back-light.png": (1193, 864),
    "back-dark.png": (1193, 864),
}

# Директивы оформления в tools/installer.iss (палитра логотипа).
EXPECTED_DIRECTIVES = {
    "WizardStyle": ("modern", "dynamic", "windows11", "hidebevels"),
    "WizardBackImageFile": ("installer\\back-light.png",),
    "WizardBackImageFileDynamicDark": ("installer\\back-dark.png",),
    "WizardBackColor": ("#f4fbfc",),
    "WizardBackColorDynamicDark": ("#081734",),
    "WizardImageFile": ("installer\\wizard-large.png",),
    "WizardSmallImageFile": ("installer\\wizard-small.png",),
}

lines: list[str] = []
failed = 0


def report(text: str, ok: bool = True) -> None:
    global failed
    lines.append(("ОК   " if ok else "FAIL ") + text)
    if not ok:
        failed += 1


def app_version() -> str:
    found = re.search(r'^APP_VERSION = "([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)"', MAIN_PY.read_text(encoding="utf-8"), re.M)
    return found.group(1) if found else ""


class _FixedFileInfo(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wintypes.DWORD),
        ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD),
        ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD),
        ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD),
        ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD),
        ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


def file_version(path: pathlib.Path) -> str:
    """Версия из ресурса VersionInfo (пустая строка, если ресурса нет)."""
    try:
        version = ctypes.WinDLL("version")
    except OSError:
        return ""
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.VerQueryValueW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]

    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return ""
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, data):
        return ""
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()
    if not version.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        return ""
    if not pointer.value or length.value < ctypes.sizeof(_FixedFileInfo):
        return ""
    info = _FixedFileInfo.from_address(pointer.value)
    parts = (
        (info.dwFileVersionMS >> 16) & 0xFFFF,
        info.dwFileVersionMS & 0xFFFF,
        (info.dwFileVersionLS >> 16) & 0xFFFF,
        info.dwFileVersionLS & 0xFFFF,
    )
    return ".".join(str(part) for part in parts)


def png_info(path: pathlib.Path) -> tuple[int, int, bool]:
    """Размеры PNG и признак альфа-канала, прочитанные из заголовка IHDR.

    Pillow здесь не нужен: достаточно первых 29 байт файла, поэтому проверка
    работает и без установленных зависимостей приложения.
    """
    with path.open("rb") as handle:
        header = handle.read(29)
    if len(header) < 29 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return (0, 0, False)
    width, height = struct.unpack(">II", header[16:24])
    color_type = header[25]
    return (width, height, color_type in (4, 6))


def newest_source() -> float:
    newest = 0.0
    for pattern in ("*.py", "*.html", "*.css", "*.js", "*.png", "*.ico"):
        for path in (ROOT / "app").rglob(pattern):
            if "__pycache__" in path.parts:
                continue
            newest = max(newest, path.stat().st_mtime)
    return newest


def check_directives(iss: str) -> None:
    """Сверяет директивы оформления мастера в installer.iss."""
    for name, expected in EXPECTED_DIRECTIVES.items():
        found = re.search(r"^" + re.escape(name) + r"=(.+)$", iss, re.M)
        value = found.group(1).strip() if found else ""
        if not value:
            report(f"installer.iss: {name}", False)
            continue
        missing = [token for token in expected if token.lower() not in value.lower()]
        suffix = " (нет: " + ", ".join(missing) + ")" if missing else ""
        report(f"installer.iss: {name} = {value}{suffix}", not missing)


def run_entries(iss: str) -> list[str]:
    """Записи секции [Run] из installer.iss (без пустых строк и комментариев)."""
    entries: list[str] = []
    in_run = False
    for raw in iss.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_run = line.lower() == "[run]"
            continue
        if in_run and line and not line.startswith(";"):
            entries.append(line)
    return entries


def check_assets() -> None:
    """Проверяет наличие, размеры, свежесть и формат PNG-картинок мастера."""
    generator_time = GENERATOR.stat().st_mtime if GENERATOR.is_file() else 0.0
    logo_time = LOGO.stat().st_mtime if LOGO.is_file() else 0.0
    for name, (width, height) in EXPECTED_IMAGES.items():
        path = ASSETS / name
        if not path.is_file():
            report(f"оформление: tools/installer/{name}", False)
            continue
        real_width, real_height, alpha = png_info(path)
        size_kb = path.stat().st_size / 1024
        report(
            f"оформление: {name} — PNG {real_width}x{real_height}, {size_kb:.1f} КБ",
            (real_width, real_height) == (width, height) and path.stat().st_size > 500,
        )
        report(f"оформление: {name} с альфа-каналом", alpha)
        fresh = path.stat().st_mtime
        report(
            f"оформление: {name} новее генератора и логотипа",
            fresh >= generator_time and fresh >= logo_time,
        )

    stale = sorted(path.name for path in ASSETS.glob("*.bmp")) if ASSETS.is_dir() else []
    report("в tools/installer нет устаревших BMP", not stale)
    if stale:
        report("устаревшие файлы: " + ", ".join(stale), False)


def main() -> int:
    version = app_version()
    setup = DIST / f"GarnyDS-{version}-setup.exe"
    report(f"=== Проверка установщика GarnyDS {version} ===")
    report(f"main.py: APP_VERSION = {version}", bool(version))
    report(f"установщик существует: {setup.name}", setup.is_file())

    if setup.is_file():
        size_mb = setup.stat().st_size / (1024 * 1024)
        report(f"установщик не пустой ({size_mb:.1f} МБ)", size_mb > 20.0)
        setup_version = file_version(setup)
        report(f"VersionInfo установщика: {setup_version}", setup_version == f"{version}.0")
        payload = setup.read_bytes()
        # Содержимое архива сжато LZMA2, поэтому имя GarnyDS.exe ищется только
        # в метаданных установщика (они лежат открытым UTF-16).
        report(
            "в установщике есть метаданные GarnyDS",
            "GarnyDS".encode("utf-16-le") in payload,
        )
        if EXE.is_file():
            report(
                "установщик упаковал папку сборки (а не один exe)",
                setup.stat().st_size > 20.0 * 1024 * 1024,
            )

    if EXE.is_file():
        build_size = sum(path.stat().st_size for path in APP_DIR.rglob("*") if path.is_file())
        report(
            f"папка сборки dist\\GarnyDS ({build_size / (1024 * 1024):.1f} МБ)",
            build_size > 20.0 * 1024 * 1024,
        )
        report("в сборке есть папка _internal", INTERNAL.is_dir())
        report(
            "сборка новее исходников",
            EXE.stat().st_mtime >= newest_source(),
        )
        if setup.is_file():
            report(
                "установщик новее сборки",
                setup.stat().st_mtime >= EXE.stat().st_mtime,
            )
    else:
        report("dist\\GarnyDS\\GarnyDS.exe существует", False)

    iss = ISS.read_text(encoding="utf-8-sig") if ISS.is_file() else ""
    report("tools/installer.iss существует", bool(iss))
    if iss:
        fallback = re.search(r'#define AppVersion "([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)"', iss)
        report(
            f"installer.iss: версия по умолчанию {version}",
            bool(fallback) and fallback.group(1) == version,
        )
        report("installer.iss: берёт папку сборки из dist",
               "..\\dist\\{#AppDir}\\*" in iss and "recursesubdirs" in iss)
        report("installer.iss: чистит прошлую _internal при обновлении",
               "[InstallDelete]" in iss
               and 'filesandordirs; Name: "{app}\\_internal"' in iss)
        report("installer.iss: ярлык на рабочем столе", "{autodesktop}" in iss)
        report("installer.iss: права администратора", "PrivilegesRequired=admin" in iss)
        report("installer.iss: нет ссылок на BMP", ".bmp" not in iss.lower())
        runs = run_entries(iss)
        report("installer.iss: программа запускается после установки", len(runs) >= 2)
        # GarnyDS.exe собран с --uac-admin: манифест требует повышения прав.
        exe_admin = EXE.is_file() and b"requireAdministrator" in EXE.read_bytes()
        report("сборка GarnyDS.exe требует прав администратора (--uac-admin)", exe_admin)
        # Записи [Run] с пост-инсталляцией по умолчанию идут с правами исходного
        # пользователя без повышения (runasoriginaluser), и CreateProcess для
        # такого exe падал с кодом 740. shellexec запускает программу через
        # оболочку — она сама показывает запрос UAC по манифесту.
        no_shell = [entry for entry in runs if "shellexec" not in entry.lower()]
        report(
            "installer.iss: запуск после установки через shellexec (без него код 740)",
            bool(runs) and not no_shell,
        )
        for entry in no_shell:
            report("installer.iss: запись [Run] без shellexec — " + entry, False)
        check_directives(iss)
        # Первая страница мастера описывает программу словами README, а не
        # стандартным текстом установщика.
        welcome = re.search(r"WelcomeLabel2\.Caption :=(.+?);", iss, re.S)
        welcome_text = welcome.group(1) if welcome else ""
        report(
            "installer.iss: описание программы на первой странице",
            "видеочат" in welcome_text and "мини-игры" in welcome_text,
        )
        report("installer.iss: без выдуманных функций", "ИИ" not in welcome_text)

    check_assets()

    report("")
    report(f"ИТОГ: {'всё ок' if failed == 0 else 'ошибок ' + str(failed)}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
