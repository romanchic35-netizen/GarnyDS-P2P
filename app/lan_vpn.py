"""GarnyDS - виртуальная LAN для кооперативных игр на чистом WireGuard.

Модуль НЕ содержит бинарников и ничего не скачивает. Нужен ровно один
внешний файл:

  * ``wireguard.exe`` — официальный клиент WireGuard для Windows x64.

Отдельный ``wintun.dll`` НЕ требуется: официальный ``wireguard.exe`` сам
разворачивает встроенный драйвер виртуального адаптера (L3) при установке
службы туннеля (``/installtunnelservice``). Файл драйвера ищется только для
диагностики (:func:`find_wintun_dll`) и никогда не блокирует включение LAN.

``wireguard.exe`` ищется универсально (см. :func:`find_wireguard_exe`):
ручной путь, выбранный пользователем, папка ``lan_modules/`` рядом с
GarnyDS.exe, ``PATH``, реестр Windows (служба ``WireGuardManager`` и записи
удаления) и стандартные папки ``Program Files``.

Схема работы:
  * хост комнаты генерирует пару ключей X25519, поднимает адаптер
    ``garnyds_lan`` с адресом 10.10.0.1/24 и слушает UDP 51820 (порт
    пробрасывается на роутере через upnp_helper.py);
  * каждому участнику, включившему тумблер, хост выдаёт готовый конфиг:
    свой приватный ключ, адрес 10.10.0.x/32, публичный ключ хоста,
    Endpoint = <IP хоста>:51820 и PersistentKeepalive = 15;
  * участник сохраняет конфиг в %TEMP%/garnyds_wg и поднимает такой же
    адаптер командой ``wireguard.exe /installtunnelservice``;
  * виртуальный IPv4 (10.10.0.x) показывается на карточке участника;
  * ``udp_relay.py`` дублирует LAN-broadcast пакеты между 10.10.0.x, чтобы
    старые игры находили лобби во вкладке «Локальная сеть»;
  * на компьютере хоста включается пересылка пакетов (``netsh interface
    ipv4 set interface garnyds_lan forwarding=enabled``) и правила firewall
    для подсети 10.10.0.0/24 и UDP-портов игрового моста: без этого в
    топологии «звезда» участники видели бы только хоста, но не друг друга;
  * адаптеру ``garnyds_lan`` сразу задаётся метрика 5 (маршрут 10.10.0.0/24
    приоритетнее физической сети) и профиль сети Private, иначе Windows
    режет входящий broadcast правилами общедоступного профиля.
    При выключении тумблера настройки возвращаются в исходное состояние.

Всё временное (конфиги, ключи) живёт в %TEMP%/garnyds_wg и удаляется при
выключении тумблера и при выходе из программы (вместе с адаптером).
"""

from __future__ import annotations

import atexit
import base64
import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:  # UPnP уже используется основным приложением
    import upnp_helper
except Exception:  # noqa: BLE001
    upnp_helper = None  # type: ignore[assignment]

try:  # ретранслятор UDP Broadcast лежит рядом (в сборке — hiddenimports)
    import udp_relay
except Exception:  # noqa: BLE001
    udp_relay = None  # type: ignore[assignment]

APP_NAME = "GarnyDS"
# Единственный обязательный внешний файл: клиент WireGuard. Драйвер wintun
# у официального клиента встроен и разворачивается самим wireguard.exe.
REQUIRED_FILES: Tuple[str, ...] = ("wireguard.exe",)
TUNNEL_NAME = "garnyds_lan"
# Сколько ждать появления виртуального адреса 10.10.0.x после установки службы.
# wireguard.exe возвращает 0 раньше, чем адаптер получает IP: без ожидания
# участники попадали в сеть, которой ещё нет, и игры не находили друг друга.
# 35 секунд: на первом включении клиент разворачивает драйвер адаптера, и это
# регулярно занимало больше прежних 10 секунд — включение объявлялось ошибкой.
TUNNEL_WAIT_SECONDS = 35.0
# Шаг опроса ipconfig: 0.4 с хватает, чтобы поймать адрес сразу после старта.
TUNNEL_POLL_INTERVAL = 0.4
# Сколько ждать фактического удаления службы туннеля перед повторной установкой:
# installtunnelservice сразу после uninstalltunnelservice возвращал ошибку,
# потому что служба ещё существовала, и пользователь видел ложное сообщение
# «запустите от администратора».
TUNNEL_STOP_WAIT_SECONDS = 8.0
# Сколько раз пробовать installtunnelservice: первая попытка может попасть в
# момент остановки предыдущей службы.
TUNNEL_INSTALL_ATTEMPTS = 3
# Ожидание адреса при обновлении конфига хоста (добавили участника): короткое,
# потому что адаптер уже поднят и перезапуск службы занимает пару секунд.
TUNNEL_SYNC_WAIT_SECONDS = 8.0
WG_PORT = 51820
LAN_PREFIX = "10.10.0"
HOST_IP = "10.10.0.1"
GUEST_IP_FIRST = 2
MAX_PEERS = 32
VIRTUAL_IP_RE = re.compile(r"^10\.10\.0\.(\d{1,3})$")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
# Метрика интерфейса туннеля: маршрут 10.10.0.0/24 должен быть приоритетнее
# физической сети, иначе ответы игр уходят не в виртуальный адаптер.
TUNNEL_METRIC = 5
# Имя правила firewall для служебного канала и игровых UDP-портов.
FIREWALL_RULE_SUBNET = "GarnyDS LAN relay"
FIREWALL_RULE_PORTS = "GarnyDS LAN ports"
CONFIG_IP_RE = re.compile(r"^\s*Address\s*=\s*([0-9]{1,3}(?:\.[0-9]{1,3}){3})", re.MULTILINE)
CONFIG_KEY_RE = re.compile(r"^\s*PrivateKey\s*=\s*([A-Za-z0-9+/=]{40,48})", re.MULTILINE)


def game_ports() -> Tuple[int, ...]:
    """UDP-порты моста: служебный канал ретранслятора + типовые игровые."""
    if udp_relay is None:
        return (8099,)
    try:
        ports = [int(port) for port in udp_relay.env_ports()]
    except Exception:  # noqa: BLE001
        ports = []
    relay_port = int(getattr(udp_relay, "RELAY_PORT", 8099) or 8099)
    unique = {relay_port}
    for port in ports:
        if 0 < port < 65536:
            unique.add(port)
    return tuple(sorted(unique))


def ports_argument() -> str:
    """Строка localport=… для netsh: перечисление игровых UDP-портов."""
    return ",".join(str(port) for port in game_ports())



# --------------------------------------------------------------------------- #
#  Пути: папка модулей рядом с GarnyDS.exe (или корень проекта из исходников)
# --------------------------------------------------------------------------- #
def app_base_dir() -> Path:
    """Каталог приложения: папка .exe для сборки, корень проекта для исходников."""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        return Path(base or os.getcwd())
    return Path(__file__).resolve().parent.parent


def modules_dir() -> Path:
    """Папка lan_modules; GARNYDS_LAN_MODULES переопределяет путь (тесты)."""
    override = str(os.environ.get("GARNYDS_LAN_MODULES") or "").strip()
    if override:
        return Path(override).expanduser()
    return app_base_dir() / "lan_modules"


def client_installed() -> bool:
    """Установлен ли официальный клиент WireGuard (служба WireGuardManager)."""
    if os.name != "nt":
        return False
    try:
        import winreg
    except Exception:  # noqa: BLE001
        return False
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services\WireGuardManager",
            0,
            winreg.KEY_READ,
        )
    except OSError:
        return False
    try:
        winreg.CloseKey(key)
    except OSError:
        pass
    return True


def module_state() -> Dict[str, Any]:
    """Состояние внешних модулей: только найденный wireguard.exe.

    Папка lan_modules при этом НЕ создаётся: проверка только читает файловую
    систему и реестр. ``ready`` = найден ``wireguard.exe``. Драйвер wintun
    отдельным файлом не нужен: официальный клиент разворачивает его сам,
    поэтому ``wintun`` (путь к найденному файлу) — лишь диагностика.
    """
    folder = modules_dir()
    exists = folder.is_dir()
    exe_path = find_wireguard_exe()
    wintun_path = find_wintun_dll(exe_path)
    installed = client_installed()
    files: List[Dict[str, Any]] = []
    missing: List[str] = []
    for name in REQUIRED_FILES:
        path = str(exe_path or "")
        present = bool(path)
        size = 0
        if present:
            try:
                size = int(Path(path).stat().st_size)
            except OSError:
                size = 0
        files.append(
            {
                "name": name,
                "present": present,
                "size": size,
                "path": path,
                "optional": False,
            }
        )
        if not present:
            missing.append(name)
    return {
        "path": str(folder),
        "exists": exists,
        "files": files,
        "missing": missing,
        "ready": not missing,
        "platformOk": os.name == "nt",
        "manual": True,
        "clientInstalled": installed,
        "wintun": wintun_path,
        "wintunEmbedded": bool(installed and exe_path and not wintun_path),
        "exe": wireguard_exe_state(),
    }


def ensure_modules_dir() -> Path:
    """Создаёт lan_modules только по требованию пользователя."""
    folder = modules_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return folder
    return folder


def open_modules_dir() -> str:
    """Создаёт папку (если нужно) и открывает её в Проводнике."""
    folder = ensure_modules_dir()
    if os.name == "nt" and not os.environ.get("GARNYDS_LAN_NO_OPEN"):
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except OSError:
            pass
    return str(folder)


def temp_dir(name: str = "garnyds_wg") -> Path:
    """Временная папка модуля в %TEMP% (создаётся при вызове)."""
    folder = Path(tempfile.gettempdir()) / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def _remove_tree(folder: Path) -> None:
    try:
        shutil.rmtree(str(folder), ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
#  Универсальный поиск wireguard.exe (без фиксированного пути C:)
# --------------------------------------------------------------------------- #
_saved_exe_lock = threading.Lock()
_saved_exe_path = ""
_exe_cache_lock = threading.Lock()
_exe_cache: Dict[str, Any] = {"key": None, "path": ""}
_EXE_COMMAND_RE = re.compile(r'^\s*"([^"]+\.exe)"|^\s*([^\s]+\.exe)', re.IGNORECASE)
_DISPLAY_ICON_INDEX_RE = re.compile(r",\s*-?\d+\s*$")


def set_exe_path(path: str) -> str:
    """Запоминает путь к wireguard.exe, выбранный пользователем вручную.

    Возвращает сохранённый путь (пустая строка — файла по пути нет).
    """
    global _saved_exe_path
    text = str(path or "").strip().strip('"')
    if text:
        try:
            if not Path(text).is_file():
                text = ""
        except OSError:
            text = ""
    with _saved_exe_lock:
        _saved_exe_path = text
    _reset_exe_cache()
    return text


def saved_exe_path() -> str:
    """Путь, выбранный пользователем вручную (может быть пустым)."""
    with _saved_exe_lock:
        return _saved_exe_path


def _reset_exe_cache() -> None:
    with _exe_cache_lock:
        _exe_cache["key"] = None
        _exe_cache["path"] = ""


def exe_from_command(value: str) -> str:
    """Путь к .exe из командной строки реестра: '"C:\\...\\wireguard.exe" /manager'."""
    text = str(value or "").strip()
    if not text:
        return ""
    match = _EXE_COMMAND_RE.match(text)
    if not match:
        return ""
    return (match.group(1) or match.group(2) or "").strip()


def _display_icon_path(value: str) -> str:
    """Путь к .exe из DisplayIcon: 'C:\\Program Files\\WireGuard\\wireguard.exe,0'."""
    text = str(value or "").strip().strip('"')
    if not text:
        return ""
    text = _DISPLAY_ICON_INDEX_RE.sub("", text).strip().strip('"')
    if not text.lower().endswith(".exe"):
        return ""
    try:
        return text if Path(text).is_file() else ""
    except OSError:
        return ""


def _registry_candidates() -> List[Tuple[str, str]]:
    """wireguard.exe из реестра: служба WireGuardManager и записи удаления."""
    result: List[Tuple[str, str]] = []
    if os.name != "nt":
        return result
    try:
        import winreg
    except Exception:  # noqa: BLE001
        return result

    service = r"SYSTEM\CurrentControlSet\Services\WireGuardManager"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, service, 0, winreg.KEY_READ) as key:
            image = str(winreg.QueryValueEx(key, "ImagePath")[0] or "")
    except OSError:
        image = ""
    if image:
        path = exe_from_command(image)
        if path:
            result.append((path, "реестр: служба WireGuardManager"))

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    views = [winreg.KEY_READ]
    for flag in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        if hasattr(winreg, flag):
            views.append(winreg.KEY_READ | getattr(winreg, flag))
    seen: set = set()
    for view in views:
        try:
            root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, uninstall, 0, view)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if name in seen:
                    continue
                seen.add(name)
                try:
                    sub = winreg.OpenKey(root, name)
                except OSError:
                    continue
                with sub:
                    try:
                        display = str(winreg.QueryValueEx(sub, "DisplayName")[0] or "")
                    except OSError:
                        continue
                    if "wireguard" not in display.lower():
                        continue
                    try:
                        location = str(winreg.QueryValueEx(sub, "InstallLocation")[0] or "")
                    except OSError:
                        location = ""
                    if location.strip().strip('"'):
                        try:
                            candidate = Path(location.strip().strip('"')) / "wireguard.exe"
                        except OSError:
                            candidate = None
                        if candidate is not None and candidate.is_file():
                            result.append((str(candidate), "реестр: %s" % display))
                    try:
                        icon = str(winreg.QueryValueEx(sub, "DisplayIcon")[0] or "")
                    except OSError:
                        icon = ""
                    icon_path = _display_icon_path(icon)
                    if icon_path:
                        result.append((icon_path, "реестр: %s" % display))
    return result


def _default_folders() -> List[str]:
    """Стандартные каталоги установки клиента WireGuard для Windows."""
    folders: List[str] = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        root = str(os.environ.get(variable) or "").strip()
        if not root:
            continue
        text = str(Path(root) / "WireGuard" / "wireguard.exe")
        if text not in folders:
            folders.append(text)
    return folders


def _is_wireguard_exe(path: str) -> bool:
    """Существующий .exe по указанному пути (регистр и кавычки не важны)."""
    text = str(path or "").strip().strip('"')
    if not text or not text.lower().endswith(".exe"):
        return False
    try:
        return Path(text).is_file()
    except OSError:
        return False


def _system_search_enabled() -> bool:
    """Системный поиск (PATH, реестр, Program Files); тесты отключают его env-переменной."""
    return not bool(os.environ.get("GARNYDS_LAN_NO_SYSTEM_EXE"))


def find_wireguard_exe() -> str:
    """Ищет wireguard.exe: ручной путь → lan_modules → PATH → реестр → Program Files.

    Возвращает путь к существующему файлу или пустую строку. Результат
    кэшируется до смены ручного пути или папки модулей.
    """
    saved = saved_exe_path()
    system = _system_search_enabled()
    key = (saved, str(modules_dir()), os.name, system)
    with _exe_cache_lock:
        if _exe_cache["key"] == key:
            return str(_exe_cache["path"] or "")
    candidates: List[str] = []
    if saved:
        candidates.append(saved)
    candidates.append(str(modules_dir() / "wireguard.exe"))
    if system:
        for name in ("wireguard.exe", "wireguard"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
                break
        candidates.extend(path for path, _source in _registry_candidates())
        candidates.extend(_default_folders())
    result = ""
    for path in candidates:
        if _is_wireguard_exe(path):
            result = str(Path(path))
            break
    if result:
        with _exe_cache_lock:
            _exe_cache["key"] = key
            _exe_cache["path"] = result
    else:
        # «Не найден» не кэшируем: файл могут положить в lan_modules следом.
        _reset_exe_cache()
    return result


def _exe_source(path: str) -> str:
    """Откуда взят wireguard.exe — для подсказки в интерфейсе."""
    text = str(path or "")
    if not text:
        return ""
    normalized = os.path.normcase(text)
    saved = saved_exe_path()
    if saved and os.path.normcase(saved) == normalized:
        return "выбран вручную"
    local = modules_dir() / "wireguard.exe"
    if os.path.normcase(str(local)) == normalized:
        return "папка lan_modules"
    for name in ("wireguard.exe", "wireguard"):
        found = shutil.which(name)
        if found and os.path.normcase(str(found)) == normalized:
            return "переменная PATH"
    for candidate, source in _registry_candidates():
        if os.path.normcase(candidate) == normalized:
            return source
    return "стандартная папка установки"


def wireguard_exe_state() -> Dict[str, Any]:
    """Путь к wireguard.exe, признак находки и источник (для интерфейса)."""
    path = find_wireguard_exe()
    return {
        "path": path,
        "found": bool(path),
        "source": _exe_source(path),
        "saved": saved_exe_path(),
        "wintun": find_wintun_dll(path),
    }


def find_wintun_dll(exe_path: str = "") -> str:
    """wintun.dll: рядом с wireguard.exe, затем в lan_modules (включая wintun-*.dll)."""
    folders: List[Path] = []
    text = str(exe_path or "").strip().strip('"')
    if text:
        try:
            folders.append(Path(text).resolve().parent)
        except OSError:
            folders.append(Path(text).parent)
    folders.append(modules_dir())
    for folder in folders:
        direct = folder / "wintun.dll"
        try:
            if direct.is_file():
                return str(direct)
            matches = sorted(folder.glob("wintun*.dll"))
        except OSError:
            matches = []
        for item in matches:
            try:
                if item.is_file():
                    return str(item)
            except OSError:
                continue
    return ""


def _ask_webview_exe() -> str:
    """Диалог выбора файла через pywebview (основное окно GarnyDS)."""
    try:
        import webview
    except Exception:  # noqa: BLE001
        return ""
    windows = list(getattr(webview, "windows", []) or [])
    window = windows[0] if windows else None
    if window is None:
        return ""
    try:
        result = window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("Клиент WireGuard (wireguard.exe;*.exe)",),
        )
    except Exception:  # noqa: BLE001
        return ""
    if not result:
        return ""
    if isinstance(result, (list, tuple)):
        result = result[0] if result else ""
    return str(result or "").strip()


def _ask_tkinter_exe() -> str:
    """Запасной диалог выбора файла, если pywebview недоступен (--server-only)."""
    try:
        import tkinter
        from tkinter import filedialog
    except Exception:  # noqa: BLE001
        return ""
    root = None
    chosen = ""
    try:
        root = tkinter.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass
        chosen = filedialog.askopenfilename(
            title="Выберите wireguard.exe",
            filetypes=[
                ("wireguard.exe", "wireguard.exe"),
                ("Программы", "*.exe"),
                ("Все файлы", "*.*"),
            ],
        )
    except Exception:  # noqa: BLE001
        chosen = ""
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
    return str(chosen or "").strip()


def ask_wireguard_exe() -> str:
    """Системный диалог выбора wireguard.exe: pywebview, затем tkinter."""
    path = _ask_webview_exe()
    if not path:
        path = _ask_tkinter_exe()
    return path


# --------------------------------------------------------------------------- #
#  Ключи X25519 (WireGuard) и текстовые конфиги
# --------------------------------------------------------------------------- #
def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.b64decode(str(text or "").strip().encode("ascii", "ignore"))


def _clamp(raw: bytes) -> bytes:
    """Приведение ключа к формату X25519 (как wg genkey)."""
    data = bytearray(raw[:32].ljust(32, b"\x00"))
    data[0] &= 248
    data[31] = (data[31] & 127) | 64
    return bytes(data)


def generate_private_key() -> str:
    """32 случайных байта в base64 — приватный ключ WireGuard."""
    return _b64encode(_clamp(os.urandom(32)))


def public_key_from_private(private_key: str) -> str:
    """Публичный ключ из приватного (кривая X25519 через cryptography)."""
    raw = _b64decode(private_key)
    if len(raw) != 32:
        raise RuntimeError("ключ WireGuard должен быть длиной 32 байта")
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            "для ключей WireGuard нужна библиотека cryptography (%s)" % exc
        ) from exc
    key = X25519PrivateKey.from_private_bytes(raw)
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return _b64encode(public)


def generate_keypair() -> Tuple[str, str]:
    """Пара (приватный, публичный) для адаптера WireGuard."""
    private_key = generate_private_key()
    return private_key, public_key_from_private(private_key)


def build_host_config(
    private_key: str,
    address: str = HOST_IP,
    listen_port: int = WG_PORT,
    peers: Optional[Sequence[Tuple[str, str]]] = None,
) -> str:
    """Конфиг хоста: свой адрес /24 и по одному [Peer] на участника."""
    lines = [
        "# GarnyDS: временный конфиг хоста виртуальной LAN",
        "[Interface]",
        "PrivateKey = %s" % private_key,
        "Address = %s/24" % address,
        "ListenPort = %d" % int(listen_port),
        "",
    ]
    for public_key, ip in peers or []:
        lines.extend(
            [
                "[Peer]",
                "PublicKey = %s" % public_key,
                "AllowedIPs = %s/32" % ip,
                "",
            ]
        )
    return "\n".join(lines)


def build_guest_config(
    private_key: str,
    address: str,
    host_public_key: str,
    endpoint: str,
    keepalive: int = 15,
) -> str:
    """Конфиг участника: адрес /32, публичный ключ и IP хоста, keepalive."""
    return "\n".join(
        [
            "# GarnyDS: временный конфиг участника виртуальной LAN",
            "[Interface]",
            "PrivateKey = %s" % private_key,
            "Address = %s/32" % address,
            "",
            "[Peer]",
            "PublicKey = %s" % host_public_key,
            "Endpoint = %s" % endpoint,
            "AllowedIPs = %s.0/24" % LAN_PREFIX,
            "PersistentKeepalive = %d" % int(keepalive),
            "",
        ]
    )


def config_virtual_ip(text: str) -> str:
    """Первый Address = 10.10.0.x из текста конфига."""
    match = CONFIG_IP_RE.search(str(text or ""))
    if not match:
        return ""
    candidate = match.group(1)
    return candidate if VIRTUAL_IP_RE.match(candidate) else ""


def config_private_key(text: str) -> str:
    """PrivateKey из текста конфига (нужен для повторного запуска туннеля)."""
    match = CONFIG_KEY_RE.search(str(text or ""))
    return match.group(1) if match else ""


def validate_guest_config(text: str) -> Tuple[str, str]:
    """Проверяет конфиг от хоста: (Address, PrivateKey) или RuntimeError."""
    raw = str(text or "").strip()
    if "[Interface]" not in raw or "[Peer]" not in raw:
        raise RuntimeError("хост передал некорректный конфиг WireGuard")
    ip = config_virtual_ip(raw)
    if not ip:
        raise RuntimeError("в конфиге от хоста нет адреса 10.10.0.x")
    key = config_private_key(raw)
    if not key:
        raise RuntimeError("в конфиге от хоста нет приватного ключа")
    return ip, key


def peer_ip(index: int) -> str:
    """Адрес участника по порядковому номеру: 10.10.0.2, .3, …"""
    number = GUEST_IP_FIRST + max(0, int(index))
    if number > 254:
        number = 254
    return "%s.%d" % (LAN_PREFIX, number)


def is_admin() -> bool:
    """Запущен ли процесс с правами администратора (Windows)."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def service_state(name: str = TUNNEL_NAME) -> str:
    """Состояние службы туннеля: running, stopped, missing или unknown.

    Нужно, чтобы не переустанавливать службу, которая ещё удаляется, и чтобы
    отличать «прав нет» от «служба жива, но адаптер ещё не получил адрес».
    """
    if os.name != "nt":
        return "unknown"
    try:
        result = subprocess.run(
            ["sc", "query", str(name)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if int(result.returncode) != 0:
        return "missing"
    text = (result.stdout or b"").decode("latin-1", "replace").upper()
    if "RUNNING" in text:
        return "running"
    if "STOPPED" in text or "STOP_PENDING" in text:
        return "stopped"
    if "START_PENDING" in text or "CONTINUE_PENDING" in text:
        return "running"
    return "unknown"


def wait_for_service_gone(
    name: str = TUNNEL_NAME, timeout: float = TUNNEL_STOP_WAIT_SECONDS
) -> bool:
    """Ждёт фактического удаления службы: True — службы больше нет."""
    if os.name != "nt":
        return True
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if service_state(name) == "missing":
            return True
        time.sleep(TUNNEL_POLL_INTERVAL)
    return service_state(name) == "missing"


def wait_for_tunnel_address(address: str, timeout: float = TUNNEL_WAIT_SECONDS) -> bool:
    """Ждёт появления адреса 10.10.0.x в системе после установки службы туннеля.

    Официальный wireguard.exe поднимает адаптер асинхронно: команда
    ``/installtunnelservice`` уже вернула 0, а IP ещё не назначен. Опрашиваем
    ``ipconfig`` до ``timeout`` секунд (по умолчанию 10). True — адрес найден.
    """
    target = str(address or "").strip()
    if os.name != "nt" or not target:
        return False
    deadline = time.monotonic() + max(0.5, float(timeout))
    while True:
        try:
            result = subprocess.run(
                ["ipconfig"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                creationflags=CREATE_NO_WINDOW,
            )
            # Вывод ipconfig в OEM-кодировке; цифры и точки от неё не зависят.
            text = result.stdout.decode("latin-1", "replace") if result.stdout else ""
        except (OSError, subprocess.SubprocessError):
            text = ""
        if text and target in text:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(TUNNEL_POLL_INTERVAL)


# --------------------------------------------------------------------------- #
#  Виртуальная сеть: хост-сервер WireGuard или участник
# --------------------------------------------------------------------------- #
class TunnelNotReadyError(RuntimeError):
    """Служба туннеля установлена, но адрес 10.10.0.x так и не появился.

    Туннель при этом не снимается: чаще всего адаптер garnyds_lan отключён в
    «Сетевых подключениях» или служба стартовала позже. Пользователь
    исправляет причину и нажимает «Подключить» ещё раз — старая служба при
    этом просто переустанавливается.
    """


class LanNetwork:
    """Одна виртуальная сеть на процесс: хост (сервер) или участник (клиент)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._action_lock = threading.RLock()
        self._role = ""
        self._enabled = False
        self._step = "idle"
        self._error = ""
        # Подтверждён ли виртуальный адрес 10.10.0.x в системе после установки
        # службы туннеля: по нему интерфейс показывает «готово».
        self._tunnel_ready = False
        self._virtual_ip = ""
        self._host_endpoint = ""
        self._private_key = ""
        self._public_key = ""
        self._config_path: Optional[Path] = None
        self._work: Optional[Path] = None
        self._peers: Dict[str, Dict[str, str]] = {}
        self._upnp_gateway = None
        self._upnp_local_ip = ""
        self._upnp_result: Dict[str, Any] = {}
        self._relay = None
        self._room_ips: List[str] = []
        self._host_candidates: List[str] = []
        self._forwarding_on = False
        self._firewall_on = False
        self._logger: Callable[[str], None] = lambda _message: None
        self._started_at = 0.0

    # ------------------------------------------------------------ служебное
    def set_logger(self, logger: Callable[[str], None]) -> None:
        self._logger = logger

    def _log(self, message: str) -> None:
        try:
            self._logger(message)
        except Exception:  # noqa: BLE001
            pass

    @property
    def enabled(self) -> bool:
        return bool(self._enabled)

    @property
    def role(self) -> str:
        return self._role

    @property
    def virtual_ip(self) -> str:
        return self._virtual_ip

    @property
    def host_endpoint(self) -> str:
        return self._host_endpoint

    def status(self) -> Dict[str, Any]:
        """Полное состояние для интерфейса (без запуска процессов)."""
        with self._lock:
            relay_stats = self._relay.stats() if self._relay is not None else {}
            peers = [
                {"ip": item.get("ip", ""), "publicKey": item.get("public", "")}
                for item in self._peers.values()
            ]
            data = {
                "enabled": self._enabled,
                "role": self._role,
                "step": self._step,
                "error": self._error,
                "tunnelReady": bool(self._tunnel_ready),
                "virtualIp": self._virtual_ip,
                "hostEndpoint": self._host_endpoint,
                "listenPort": WG_PORT,
                "tunnelName": TUNNEL_NAME,
                "startedAt": self._started_at,
                "upnp": dict(self._upnp_result or {}),
                "relay": relay_stats,
                "roomIps": list(self._room_ips),
                "peers": peers,
                "guestIps": sorted(item.get("ip", "") for item in self._peers.values()),
            }
        data["modules"] = module_state()
        data["exe"] = wireguard_exe_state()
        return data

    def summary(self) -> Dict[str, Any]:
        """Короткая информация для welcome-сообщения комнаты."""
        with self._lock:
            return {
                "enabled": self._enabled,
                "role": self._role,
                "virtualIp": self._virtual_ip,
                "hostEndpoint": self._host_endpoint,
            }

    # ------------------------------------------------------------- процессы
    def _exe(self) -> Path:
        """Найденный wireguard.exe (ручной путь, lan_modules, PATH, реестр, Program Files)."""
        found = find_wireguard_exe()
        if found:
            return Path(found)
        return modules_dir() / "wireguard.exe"

    def _run(self, args: Sequence[str], timeout: float = 60.0) -> Tuple[int, str]:
        """Запускает wireguard.exe со скрытым окном консоли."""
        found = find_wireguard_exe()
        if not found:
            return (
                1,
                "wireguard.exe не найден: установите клиент WireGuard для Windows "
                "или укажите путь к wireguard.exe вручную",
            )
        try:
            result = subprocess.run(
                [found, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return 1, "таймаут команды wireguard.exe"
        except OSError as exc:
            return 1, str(exc)
        output = result.stdout.decode("utf-8", "replace") if result.stdout else ""
        return int(result.returncode), output

    def _install_error_text(self, code: Any, output: str) -> str:
        """Текст ошибки установки службы: про права — только если прав нет."""
        detail = str(output or "").strip()[:300] or str(code)
        text = "wireguard.exe не установил службу туннеля (%s)." % detail
        if is_admin():
            text += (
                " Права администратора есть, значит причина другая: закройте "
                "другие копии GarnyDS и окно клиента WireGuard, затем повторите."
            )
        else:
            text += " Запустите GarnyDS от имени администратора."
        return text

    def _tunnel_not_ready_text(self, address: str) -> str:
        """Текст ошибки «адрес 10.10.0.x не появился» с честной причиной."""
        target = str(address or HOST_IP)
        if service_state() == "running":
            return (
                "WireGuard поднимает адаптер %s дольше обычного, но служба уже "
                "установлена — нажмите кнопку ещё раз, установка продолжится."
                % target
            )
        text = (
            "WireGuard не поднял виртуальный интерфейс %s за %d секунд: служба "
            "туннеля не запущена." % (target, int(TUNNEL_WAIT_SECONDS))
        )
        if is_admin():
            return (
                text
                + " Проверьте, что клиент WireGuard установлен, а адаптер %s не "
                "отключён в «Сетевых подключениях»." % TUNNEL_NAME
            )
        return (
            text
            + " Проверьте, что GarnyDS запущен от имени администратора, клиент "
            "WireGuard установлен, а адаптер %s не отключён в «Сетевых "
            "подключениях»." % TUNNEL_NAME
        )

    def _install_tunnel(self, config_path: Path, wait_seconds: float = 0.0) -> bool:
        """wireguard.exe /installtunnelservice — поднимает адаптер garnyds_lan.

        Отдельный wintun.dll не нужен: официальный клиент разворачивает
        встроенный драйвер сам. Перед установкой ждём фактического удаления
        прежней службы: wireguard.exe не успевает снять её сразу, и повторная
        установка возвращала ошибку (интерфейс писал про администратора).
        После установки ждём появления виртуального адреса, чтобы интерфейс
        сразу показывал зелёный статус LAN. Затем включаем пересылку между
        участниками: без неё в звезде работал бы только канал «участник ↔ хост».
        """
        self._uninstall_tunnel()
        wait_for_service_gone(TUNNEL_NAME)
        # Небольшая пауза: драйвер адаптера освобождается после удаления службы.
        if os.name == "nt" and service_state() != "missing":
            time.sleep(0.6)
        code, output = self._run(["/installtunnelservice", str(config_path)], 90)
        attempt = 1
        while code != 0 and attempt < TUNNEL_INSTALL_ATTEMPTS:
            self._log(
                "LAN: повтор установки службы (%s): %s"
                % (attempt, str(output or "").strip()[:200] or code)
            )
            attempt += 1
            wait_for_service_gone(TUNNEL_NAME, 4.0)
            time.sleep(0.8)
            code, output = self._run(["/installtunnelservice", str(config_path)], 90)
        if code != 0:
            raise RuntimeError(self._install_error_text(code, output))
        address = ""
        try:
            address = config_virtual_ip(Path(config_path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            address = ""
        timeout = float(wait_seconds) if wait_seconds else float(TUNNEL_WAIT_SECONDS)
        ready = False
        if address:
            if wait_for_tunnel_address(address, timeout):
                ready = True
                self._log("LAN: виртуальный интерфейс %s поднят" % address)
            else:
                self._log(
                    "LAN: служба установлена, адрес %s не появился за %d с"
                    % (address, int(timeout))
                )
        self._prepare_tunnel_interface()
        self._enable_star_forwarding()
        with self._lock:
            self._tunnel_ready = ready
        return ready

    def _uninstall_tunnel(self) -> None:
        """wireguard.exe /uninstalltunnelservice garnyds_lan (ошибки не критичны)."""
        self._disable_star_forwarding()
        if not self._exe().is_file():
            return
        try:
            self._run(["/uninstalltunnelservice", TUNNEL_NAME], 60)
        except Exception:  # noqa: BLE001
            pass

    # --------------------------------------------- пересылка «звезда» (гость↔гость)
    @staticmethod
    def _run_netsh(args: Sequence[str], timeout: float = 20.0) -> Tuple[int, str]:
        """netsh со скрытым окном консоли: (код возврата, вывод)."""
        if os.name != "nt":
            return 1, "только Windows"
        try:
            result = subprocess.run(
                ["netsh", *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, str(exc)
        output = result.stdout.decode("utf-8", "replace") if result.stdout else ""
        return int(result.returncode), output

    @staticmethod
    def _run_powershell(command: str, timeout: float = 25.0) -> Tuple[int, str]:
        """PowerShell со скрытым окном консоли: (код возврата, вывод)."""
        if os.name != "nt":
            return 1, "только Windows"
        try:
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    command,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, str(exc)
        output = result.stdout.decode("utf-8", "replace") if result.stdout else ""
        return int(result.returncode), output

    def _prepare_tunnel_interface(self) -> None:
        """Метрика и профиль сети туннеля: приоритет маршрута и firewall.

        Без низкой метрики ответы игр уходят в физический шлюз, а не в
        виртуальный адаптер. Без профиля Private Windows считает новый
        адаптер общедоступной сетью и режет входящий broadcast правилами
        Public-профиля.
        """
        if os.name != "nt":
            return
        code = 1
        output = ""
        for _attempt in range(4):
            code, output = self._run_netsh(
                [
                    "interface",
                    "ipv4",
                    "set",
                    "interface",
                    TUNNEL_NAME,
                    "metric=%d" % TUNNEL_METRIC,
                ]
            )
            if code == 0:
                break
            time.sleep(0.7)
        if code == 0:
            self._log(
                "LAN: метрика %s = %d, маршрут %s.0/24 в приоритете"
                % (TUNNEL_NAME, TUNNEL_METRIC, LAN_PREFIX)
            )
        else:
            self._log(
                "LAN: метрику %s задать не удалось: %s"
                % (TUNNEL_NAME, str(output).strip()[:200] or code)
            )
        command = (
            "Set-NetConnectionProfile -InterfaceAlias '%s' "
            "-NetworkCategory Private -ErrorAction Stop" % TUNNEL_NAME
        )
        for _attempt in range(3):
            code, output = self._run_powershell(command)
            if code == 0:
                break
            time.sleep(0.8)
        if code == 0:
            self._log("LAN: профиль сети %s переключён на Private" % TUNNEL_NAME)
        else:
            self._log(
                "LAN: профиль сети %s не изменён: %s"
                % (TUNNEL_NAME, str(output).strip()[:200] or code)
            )

    def _ensure_firewall(self) -> bool:
        """Правила firewall: подсеть 10.10.0.0/24 и UDP-порты игрового моста."""
        if os.name != "nt":
            return False
        codes: List[int] = []
        code, output = self._run_netsh(
            [
                "advfirewall",
                "firewall",
                "add",
                "rule",
                "name=%s" % FIREWALL_RULE_SUBNET,
                "dir=in",
                "action=allow",
                "protocol=any",
                "localip=%s.0/24" % LAN_PREFIX,
                "remoteip=%s.0/24" % LAN_PREFIX,
                "profile=any",
                "enable=yes",
            ]
        )
        codes.append(code)
        if code == 0:
            self._log("LAN: правило firewall для виртуальной подсети добавлено")
        else:
            self._log(
                "LAN: правило firewall подсети не добавлено: %s"
                % (str(output).strip()[:200] or code)
            )
        code, output = self._run_netsh(
            [
                "advfirewall",
                "firewall",
                "add",
                "rule",
                "name=%s" % FIREWALL_RULE_PORTS,
                "dir=in",
                "action=allow",
                "protocol=UDP",
                "localport=%s" % ports_argument(),
                "profile=any",
                "enable=yes",
            ]
        )
        codes.append(code)
        if code == 0:
            self._log(
                "LAN: правило firewall для UDP-портов добавлено (%d портов)"
                % len(game_ports())
            )
        else:
            self._log(
                "LAN: правило firewall портов не добавлено: %s"
                % (str(output).strip()[:200] or code)
            )
        return any(item == 0 for item in codes)

    def _enable_star_forwarding(self) -> None:
        """Включает пересылку пакетов между участниками виртуальной сети.

        Адаптер wintun работает на L3, а Windows не пересылает чужие пакеты без
        явного разрешения: без forwarding хост не передаст пакет от 10.10.0.2 к
        10.10.0.3. Разрешаем forwarding на интерфейсе туннеля и добавляем
        правила firewall: подсеть 10.10.0.0/24 и UDP-порты игрового моста
        (broadcast участника приходит на хост уже с адреса 10.10.0.x).
        """
        if os.name != "nt":
            return
        self._firewall_on = self._ensure_firewall()
        code = 1
        output = ""
        # Интерфейс появляется через 1–3 секунды после установки службы.
        for _attempt in range(4):
            code, output = self._run_netsh(
                [
                    "interface",
                    "ipv4",
                    "set",
                    "interface",
                    TUNNEL_NAME,
                    "forwarding=enabled",
                ]
            )
            if code == 0:
                break
            time.sleep(0.7)
        self._forwarding_on = code == 0
        if code != 0:
            self._log(
                "LAN: пересылку между участниками включить не удалось: %s"
                % (str(output).strip()[:200] or code)
            )
            return
        self._log("LAN: пересылка между участниками включена (%s)" % TUNNEL_NAME)

    def _disable_star_forwarding(self) -> None:
        """Снимает forwarding и правила firewall (только если включали сами)."""
        had_forwarding = bool(self._forwarding_on)
        firewall_on = bool(self._firewall_on)
        if not had_forwarding and not firewall_on:
            return
        self._forwarding_on = False
        self._firewall_on = False
        if os.name != "nt":
            return
        if had_forwarding:
            self._run_netsh(
                [
                    "interface",
                    "ipv4",
                    "set",
                    "interface",
                    TUNNEL_NAME,
                    "forwarding=disabled",
                ]
            )
        if firewall_on:
            for name in (FIREWALL_RULE_SUBNET, FIREWALL_RULE_PORTS):
                self._run_netsh(
                    ["advfirewall", "firewall", "delete", "rule", "name=%s" % name]
                )
        self._log("LAN: пересылка между участниками выключена")

    @staticmethod
    def _write_config(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path

    @staticmethod
    def _pick_host(candidates: Sequence[str]) -> str:
        """Предпочтительный адрес хоста: виртуальная сеть, затем домашняя.

        Для игры из разных городов важнее адрес виртуальной локальной сети
        (26.x, 25.x, 10.147.x, 10.242.x): он доступен участнику в другом
        городе, в отличие от 192.168.x.x. Если таких адресов нет, берём
        обычный локальный.
        """
        best = ""
        best_score = -1
        for ip in candidates or []:
            text = str(ip or "").strip()
            if not text or text.startswith(
                ("127.", "169.254.", "100.64.", "198.18.", "198.19.")
            ):
                continue
            score = 1
            if text.startswith("26."):
                score = 40  # виртуальная сеть
            elif text.startswith(("10.147.", "10.242.")):
                score = 38  # виртуальная сеть
            elif text.startswith("25."):
                score = 36  # виртуальная сеть
            elif text.startswith("192.168."):
                score = 30
            elif text.startswith("10."):
                score = 25
            elif text.startswith("172."):
                score = 20
            if score > best_score:
                best_score = score
                best = text
        return best

    # ------------------------------------------------------------------ UPnP
    def _open_upnp(self, candidates: Sequence[str]) -> None:
        """Пробрасывает UDP 51820 на роутере хоста (upnp_helper.py)."""
        if upnp_helper is None:
            self._log("LAN: upnp_helper недоступен — порт %d не проброшен" % WG_PORT)
            self._upnp_result = {"ok": False, "message": "модуль UPnP не загружен"}
            return
        ips = [str(ip).strip() for ip in candidates or [] if str(ip).strip()]
        try:
            gateway = upnp_helper.find_gateway(ips)
        except Exception as exc:  # noqa: BLE001
            self._log("LAN: поиск UPnP-шлюза не удался: %s" % exc)
            self._upnp_result = {"ok": False, "message": str(exc)}
            return
        if gateway is None:
            self._upnp_result = {
                "ok": False,
                "message": "роутер не ответил на SSDP M-SEARCH",
            }
            self._log("LAN: UPnP-шлюз не найден, порт %d не проброшен" % WG_PORT)
            return
        local_ip = upnp_helper.pick_local_ip(getattr(gateway, "host", ""), ips)
        external_ip = upnp_helper.get_external_ip(gateway)
        ok, error = upnp_helper.add_port_mapping(
            gateway,
            WG_PORT,
            local_ip or "0.0.0.0",
            WG_PORT,
            "UDP",
            "%s-%d" % (APP_NAME, WG_PORT),
        )
        self._upnp_gateway = gateway if ok else None
        self._upnp_local_ip = local_ip
        self._upnp_result = {
            "ok": bool(ok),
            "protocol": "UDP",
            "port": WG_PORT,
            "localIp": local_ip,
            "externalIp": external_ip,
            "message": "" if ok else (error or "UPnP отказал в пробросе"),
        }
        self._log(
            "LAN: UPnP UDP %d ok=%s external=%s message=%s"
            % (WG_PORT, ok, external_ip or "-", error or "-")
        )

    def _close_upnp(self) -> None:
        """Удаляет правило UDP 51820 с роутера."""
        gateway = self._upnp_gateway
        self._upnp_gateway = None
        self._upnp_local_ip = ""
        if gateway is None or upnp_helper is None:
            self._upnp_result = {}
            return
        try:
            upnp_helper.delete_port_mapping(gateway, WG_PORT, "UDP")
            self._log("LAN: правило UPnP UDP %d удалено" % WG_PORT)
        except Exception as exc:  # noqa: BLE001
            self._log("LAN: UPnP удаление не удалось: %s" % exc)
        self._upnp_result = {}

    # ------------------------------------------------------------ ретранслятор
    def set_room_ips(self, ips: Sequence[str]) -> None:
        """Адреса участников комнаты (из WebSocket) для UDP-ретранслятора."""
        cleaned: List[str] = []
        for ip in ips or []:
            text = str(ip or "").strip()
            if VIRTUAL_IP_RE.match(text) and text not in cleaned:
                cleaned.append(text)
        if not cleaned:
            # Пустой список приходит при первом lan_state, пока участники ещё
            # не прислали свои адреса: уже известные адреса не теряем.
            return
        with self._lock:
            self._room_ips = cleaned

    def _relay_peers(self) -> List[str]:
        """Виртуальные адреса остальных участников для дублирования broadcast.

        Источников два: адреса, присланные участниками комнаты (lan_ip), и
        адреса, уже выданные хостом в WireGuard-конфигах. Пока список комнаты
        пуст, ретранслятор хоста считал, что пиров нет, и его broadcast уходил
        в никуда — участник не видел созданное лобби.
        """
        result: List[str] = []
        own = self._virtual_ip
        with self._lock:
            role = self._role
            candidates = list(self._room_ips)
            candidates.extend(item.get("ip", "") for item in self._peers.values())
        # Участник всегда знает хост по адресу 10.10.0.1: дублировать пакеты
        # есть куда даже до первого lan_ip от хоста.
        if role == "guest":
            candidates.append(HOST_IP)
        for ip in candidates:
            text = str(ip or "").strip()
            if text and text != own and text not in result:
                result.append(text)
        return result

    def _start_relay(self) -> None:
        if udp_relay is None:
            self._log("LAN: модуль udp_relay недоступен — ретранслятор выключен")
            return
        self._relay = udp_relay.UdpBroadcastRelay(
            peers=self._relay_peers,
            log=self._log,
            # Транзит «участник → хост → остальные»: без него в звезде гости
            # не видят лобби друг друга, а потерянный хостом пакет исчезает.
            transit=lambda: self._role == "host",
        )
        stats = self._relay.start()
        self._log(
            "LAN: UDP-ретранслятор режим=%s портов=%s целей=%s ошибка=%s"
            % (
                stats.get("mode") or "-",
                stats.get("ports"),
                ", ".join(list(stats.get("peers") or [])) or "-",
                stats.get("error") or "-",
            )
        )

    def _stop_relay(self) -> None:
        if self._relay is None:
            return
        try:
            self._relay.stop()
        except Exception as exc:  # noqa: BLE001
            self._log("LAN: ретранслятор: %s" % exc)
        self._relay = None

    # --------------------------------------------------------------- включение
    def enable(
        self,
        role: str = "host",
        candidates: Optional[Sequence[str]] = None,
        config: str = "",
    ) -> Dict[str, Any]:
        """Включает виртуальную LAN: хост поднимает сервер, гость — клиент."""
        state = module_state()
        if not state["ready"]:
            return {
                "ok": False,
                "needsFiles": True,
                "error": "Клиент WireGuard не найден: установите WireGuard для Windows "
                "или укажите путь к wireguard.exe",
                "path": state.get("path", ""),
                "exe": state.get("exe") or {},
                "modules": state,
            }
        if os.name != "nt":
            return {
                "ok": False,
                "error": "Виртуальная LAN поддерживается только в Windows",
                "modules": state,
            }
        with self._action_lock:
            # Повторный клик после неудачной попытки не должен сносить уже
            # поднятую службу: иначе WireGuard каждый раз ставит адаптер заново,
            # а гонка «удаление/установка» давала ложную ошибку про права.
            with self._lock:
                was_enabled = bool(self._enabled)
            if was_enabled:
                self._disable_locked("restart")
            try:
                if str(role) == "host":
                    self._enable_host(list(candidates or []))
                else:
                    self._enable_guest(str(config or ""))
            except TunnelNotReadyError as exc:
                # Служба поднята, адреса нет: туннель оставляем, чтобы
                # пользователь исправил причину и нажал «Подключить» снова.
                message = str(exc) or "виртуальный адрес WireGuard не появился"
                self._log("LAN: %s" % message)
                with self._lock:
                    self._step = "error"
                    self._error = message
                    self._enabled = False
                result = self.status()
                result["ok"] = False
                result["error"] = message
                result["tunnelReady"] = False
                return result
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or "Не удалось включить виртуальную LAN"
                self._log("LAN: ошибка включения: %s" % message)
                # Работающую службу не снимаем: следующая попытка подхватит её
                # без повторной установки драйвера адаптера.
                if service_state() != "running":
                    self._disable_locked("failed")
                with self._lock:
                    self._step = "error"
                    self._error = message
                return {"ok": False, "error": message, "modules": module_state()}
            result = self.status()
            result["ok"] = True
            return result

    def _step_now(self, step: str) -> None:
        with self._lock:
            self._step = step

    def _enable_host(self, candidates: List[str]) -> None:
        """Ключи хоста, конфиг 10.10.0.1/24, адаптер, UPnP UDP 51820."""
        with self._lock:
            self._role = "host"
            self._step = "keys"
            self._error = ""
            self._enabled = False
            self._peers = {}
        private_key, public_key = generate_keypair()
        work = temp_dir("garnyds_wg")
        config_path = work / ("%s.conf" % TUNNEL_NAME)
        with self._lock:
            self._private_key = private_key
            self._public_key = public_key
            self._work = work
            self._config_path = config_path
        self._write_config(config_path, build_host_config(private_key, HOST_IP))
        self._step_now("tunnel")
        # Ждём адаптер блокирующе: пока адреса 10.10.0.1 нет в системе, комната
        # уже раздаёт конфиги, а туннеля нет — участники подключаются в пустоту.
        if not self._install_tunnel(config_path):
            raise TunnelNotReadyError(self._tunnel_not_ready_text(HOST_IP))

        host_ip = self._pick_host(candidates)
        with self._lock:
            self._host_candidates = [
                str(item).strip() for item in (candidates or []) if str(item).strip()
            ]
        if host_ip:
            self._host_endpoint = "%s:%d" % (host_ip, WG_PORT)
        self._step_now("upnp")
        self._open_upnp(candidates)
        external_ip = str(self._upnp_result.get("externalIp") or "").strip()
        if self._upnp_result.get("ok") and external_ip:
            self._host_endpoint = "%s:%d" % (external_ip, WG_PORT)
        if not self._host_endpoint:
            self._host_endpoint = "%s:%d" % (HOST_IP, WG_PORT)

        with self._lock:
            self._virtual_ip = HOST_IP
            self._step = "ready"
            self._enabled = True
            self._started_at = time.time()
        self._start_relay()
        self._log(
            "LAN: хост готов, виртуальный IP %s, endpoint %s"
            % (HOST_IP, self._host_endpoint)
        )

    def _enable_guest(self, config: str) -> None:
        """Сохраняет конфиг от хоста и поднимает адаптер с адресом 10.10.0.x."""
        address, _private_key = validate_guest_config(config)
        with self._lock:
            self._role = "guest"
            self._step = "tunnel"
            self._error = ""
            self._enabled = False
            self._peers = {}
            self._virtual_ip = ""
        work = temp_dir("garnyds_wg")
        config_path = work / ("%s.conf" % TUNNEL_NAME)
        with self._lock:
            self._work = work
            self._config_path = config_path
        self._write_config(config_path, config)
        if not self._install_tunnel(config_path):
            raise TunnelNotReadyError(self._tunnel_not_ready_text(address))
        endpoint = ""
        for line in str(config).splitlines():
            if line.strip().lower().startswith("endpoint"):
                endpoint = line.split("=", 1)[-1].strip()
                break
        with self._lock:
            self._virtual_ip = address
            self._host_endpoint = endpoint
            self._step = "ready"
            self._enabled = True
            self._started_at = time.time()
        self._start_relay()
        self._log("LAN: участник подключён, виртуальный IP %s" % address)

    def _sync_host_config(self) -> None:
        """Перезаписывает конфиг хоста с новым списком [Peer] и перезапускает службу."""
        with self._lock:
            peers = [
                (item.get("public", ""), item.get("ip", ""))
                for item in self._peers.values()
            ]
            private_key = self._private_key
            config_path = self._config_path
        if config_path is None or not private_key:
            return
        self._write_config(
            config_path, build_host_config(private_key, HOST_IP, WG_PORT, peers)
        )
        # Адаптер уже поднят: короткое ожидание, чтобы выдача конфига участнику
        # не висела полминуты на перезапуске службы.
        self._install_tunnel(config_path, TUNNEL_SYNC_WAIT_SECONDS)

    @staticmethod
    def _addr_family(ip: str) -> str:
        """Канал адреса: виртуальная сеть (26/25/10.147), LAN или внешний.

        Семейства разделены по подсетям, а не сведены в одно: участник из
        виртуальной сети 26.x должен получить адрес хоста того же сегмента,
        иначе endpoint будет для него недоступен.
        """
        text = str(ip or "").strip()
        if text.startswith("26."):
            return "vpn-26"
        if text.startswith(("10.147.", "10.242.")):
            return "vpn-10"
        if text.startswith("25."):
            return "vpn-25"
        if text.startswith(("192.168.", "10.", "172.")):
            return "lan"
        return "public"

    def _endpoint_for(self, guest_ip: str) -> str:
        """Адрес хоста, доступный конкретному участнику.

        Участник из виртуальной сети 26.x должен видеть адрес хоста из той же
        подсети, участник другой виртуальной сети — адрес своего сегмента,
        участник локальной сети — домашний адрес хоста. Иначе гость из другого
        города получил бы недоступный 192.168.x.x, а гость в той же квартире —
        виртуальный адрес, которого у него нет.
        """
        guest = str(guest_ip or "").strip()
        with self._lock:
            endpoint = self._host_endpoint
            candidates = list(self._host_candidates)
        if not guest or not candidates:
            return endpoint
        target = self._addr_family(guest)
        if target == "public":
            # Внешний участник: подходит внешний адрес (UPnP) или общий endpoint.
            return endpoint
        matching = [ip for ip in candidates if self._addr_family(ip) == target]
        picked = self._pick_host(matching) if matching else ""
        if picked:
            return "%s:%d" % (picked, WG_PORT)
        return endpoint

    def peer_config(self, peer_id: str, guest_ip: str = "") -> Dict[str, Any]:
        """Готовый персональный конфиг участника (10.10.0.x) от имени хоста."""
        key = str(peer_id or "").strip()
        if not key:
            return {"ok": False, "config": "", "error": "неизвестный участник"}
        with self._action_lock:
            with self._lock:
                if not (self._enabled and self._role == "host"):
                    return {
                        "ok": False,
                        "config": "",
                        "error": "Хост не включил виртуальную LAN",
                    }
                endpoint = self._endpoint_for(guest_ip)
                existing = self._peers.get(key)
                index = len(self._peers)
                public_key = self._public_key
            if not endpoint or not public_key:
                return {
                    "ok": False,
                    "config": "",
                    "error": "хост не готов к подключениям",
                }
            if existing is not None:
                private_key = str(existing.get("private", ""))
                ip = str(existing.get("ip", ""))
                guest_public = str(existing.get("public", ""))
            else:
                if index >= MAX_PEERS:
                    return {
                        "ok": False,
                        "config": "",
                        "error": "в виртуальной сети нет свободных адресов",
                    }
                ip = peer_ip(index)
                private_key, guest_public = generate_keypair()
            config = build_guest_config(private_key, ip, public_key, endpoint)
            with self._lock:
                self._peers[key] = {
                    "private": private_key,
                    "public": guest_public,
                    "ip": ip,
                }
            try:
                self._sync_host_config()
            except Exception as exc:  # noqa: BLE001
                self._log("LAN: конфиг хоста не обновлён: %s" % exc)
                return {"ok": False, "config": "", "error": str(exc)}
            self._log("LAN: участнику %s выдан адрес %s" % (key, ip))
            return {
                "ok": True,
                "config": config,
                "virtualIp": ip,
                "endpoint": endpoint,
                "error": "",
            }

    def drop_peer(self, peer_id: str) -> bool:
        """Убирает участника из конфига хоста (он выключил тумблер или вышел)."""
        key = str(peer_id or "").strip()
        if not key:
            return False
        with self._action_lock:
            with self._lock:
                if not (self._enabled and self._role == "host"):
                    return False
                removed = self._peers.pop(key, None)
            if removed is None:
                return False
            try:
                self._sync_host_config()
            except Exception as exc:  # noqa: BLE001
                self._log("LAN: конфиг хоста не обновлён: %s" % exc)
            self._log("LAN: участник %s удалён из сети" % key)
            return True

    # --------------------------------------------------------------- выключение
    def disable(self, reason: str = "") -> Dict[str, Any]:
        """Полная очистка: адаптер, UDP-ретранслятор, UPnP, временные файлы."""
        with self._action_lock:
            return self._disable_locked(reason)

    def _disable_locked(self, reason: str = "") -> Dict[str, Any]:
        with self._lock:
            active = bool(
                self._enabled
                or self._role
                or self._config_path is not None
                or self._relay is not None
            )
            self._step = "stopping" if active else "idle"
        if not active:
            with self._lock:
                self._step = "idle"
            return {"ok": True, "active": False}

        self._log("LAN: выключение (%s)" % (reason or "по кнопке"))
        self._stop_relay()
        self._uninstall_tunnel()
        self._close_upnp()

        with self._lock:
            work = self._work
            self._work = None
            self._config_path = None
        if work is not None:
            _remove_tree(work)
        _remove_tree(temp_dir("garnyds_wg"))

        with self._lock:
            self._role = ""
            self._enabled = False
            self._error = ""
            self._step = "idle"
            self._virtual_ip = ""
            self._host_endpoint = ""
            self._host_candidates = []
            self._forwarding_on = False
            self._firewall_on = False
            self._tunnel_ready = False
            self._private_key = ""
            self._public_key = ""
            self._peers = {}
            self._room_ips = []
            self._started_at = 0.0
        self._log("LAN: выключено, временные файлы удалены")
        return {"ok": True, "active": True}


# --------------------------------------------------------------------------- #
#  Единственный экземпляр на процесс + гарантированная очистка при выходе
# --------------------------------------------------------------------------- #
_network_lock = threading.Lock()
_network: Optional[LanNetwork] = None
_shutdown_done = False


def network() -> LanNetwork:
    """Ленивый синглтон: не создаёт папок и служб до первого обращения."""
    global _network
    with _network_lock:
        if _network is None:
            _network = LanNetwork()
        return _network


def shutdown(reason: str = "exit") -> Dict[str, Any]:
    """Останавливает виртуальную сеть при закрытии окна/процесса (идемпотентно)."""
    global _shutdown_done
    with _network_lock:
        instance = _network
        if instance is None or _shutdown_done:
            return {"ok": True, "skipped": True}
        _shutdown_done = True
    try:
        return instance.disable(reason)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _atexit_shutdown() -> None:
    try:
        shutdown("atexit")
    except Exception:  # noqa: BLE001
        pass


atexit.register(_atexit_shutdown)

