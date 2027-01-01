"""GarnyDS - групповой голосовой и видеочат через локальную/виртуальную сеть.

Архитектура:
  * локальный FastAPI/uvicorn сервер (0.0.0.0:8000) раздаёт HTML/JS интерфейс,
    выполняет роль WebSocket-сигналинга для WebRTC и ведёт текстовый чат;
  * рядом поднимается второй, «файловый» HTTP-сервер (0.0.0.0:8001) с CORS:
    он отдаёт файлы прямо с диска отправителя по ссылке /download/<file_id>,
    поэтому файлы не копируются и не пересылаются через сигналинг;
  * окно приложения создаётся pywebview (движок Edge WebView2) и грузит
    интерфейс с https://127.0.0.1:<port> — сервер сам генерирует самоподписанные
    cert.pem/key.pem (cryptography), поэтому getUserMedia/getDisplayMedia
    работают и в .exe, и в обычном браузере по https;
  * гость подключается своим WebSocket'ом к wss://<IP хоста>:8000/ws,
    видеозвонок идёт напрямую между компьютерами по WebRTC (host-кандидаты
    виртуальной локальной сети / VPN-туннеля / LAN);
  * при «Создать комнату» сервер поднимает встроенный микро-STUN (UDP 8002)
    и пробрасывает порты комнаты (сигналинг 8000, раздатчик файлов 8001 и
    STUN 8002) на роутере через UPnP (``upnp_helper.py``, чистый Python без
    бинарных зависимостей), сравнивает внешний IP роутера с публичным IP и при
    «белом» адресе показывает прямой IP для подключения без программ
    виртуальной сети;
  * «белый/серый IP» определяется каскадом: сначала опрос роутера по LAN
    (UPnP GetExternalIPAddress, работает без интернета), затем параллельный
    опрос пула STUN (``stun_server.py``, RFC 5389, таймаут 1.5 с), а список
    серверов можно изменить в главном меню («Сетевые серверы (STUN)»);
  * при выходе все правила UPnP удаляются (DeletePortMapping), а STUN-сервер
    останавливается вместе с комнатой.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import copy
import ctypes
import datetime
import gzip
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import random
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlencode, urljoin, urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocketState

try:  # игровой модуль лежит рядом с main.py (в сборке — hiddenimports)
    import games as games_module

    GAMES_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    games_module = None  # type: ignore[assignment]
    GAMES_IMPORT_ERROR = str(exc)

try:  # автоматический проброс портов на роутере (чистый Python, без miniupnpc)
    import upnp_helper

    UPNP_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    upnp_helper = None  # type: ignore[assignment]
    UPNP_IMPORT_ERROR = str(exc)

try:  # виртуальная LAN: внешние wireguard.exe/wintun.dll + udp_relay.py
    import lan_vpn

    LAN_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    lan_vpn = None  # type: ignore[assignment]
    LAN_IMPORT_ERROR = str(exc)

try:  # встроенный микро-STUN сервер (RFC 5389) и клиент пула STUN
    import stun_server

    STUN_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    stun_server = None  # type: ignore[assignment]
    STUN_IMPORT_ERROR = str(exc)

try:  # приглашения по почте: SMTP/IMAP из стандартной библиотеки
    import email_invite

    EMAIL_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    email_invite = None  # type: ignore[assignment]
    EMAIL_IMPORT_ERROR = str(exc)

try:  # автообновление с GitHub Releases: только стандартная библиотека
    import updater

    UPDATER_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    updater = None  # type: ignore[assignment]
    UPDATER_IMPORT_ERROR = str(exc)

try:  # кинозал: перекодирование фильмов через ffmpeg.exe (MKV, HEVC, AC-3…)
    import cinema_transcode

    CINEMA_TRANSCODE_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    cinema_transcode = None  # type: ignore[assignment]
    CINEMA_TRANSCODE_IMPORT_ERROR = str(exc)

try:  # кинозал: онлайн-каталог фильмов (Rutube, VK Видео, HDVB)
    import cinema_aggregator
    from cinema_aggregator import net as cinema_catalog_net

    CINEMA_CATALOG_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    cinema_aggregator = None  # type: ignore[assignment]
    cinema_catalog_net = None  # type: ignore[assignment]
    CINEMA_CATALOG_IMPORT_ERROR = str(exc)

try:  # кинозал: пул keep-alive соединений прокси потока (стандартная библиотека)
    import cinema_proxy

    CINEMA_PROXY_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    cinema_proxy = None  # type: ignore[assignment]
    CINEMA_PROXY_IMPORT_ERROR = str(exc)


APP_NAME = "GarnyDS"
APP_TITLE = "GarnyDS"
APP_VERSION = "4.5.10"
# Смартфонная сборка (Chaquopy): сервер работает внутри APK, поэтому настольная
# обвязка Windows отключается — именованный мьютекс, правила брандмауэра и
# второй IPv6-слушатель. Флаг выставляет garnyds_android.py до импорта main.
IS_ANDROID = os.environ.get("GARNYDS_ANDROID", "").strip() == "1"
# HTML-оболочка APK открывает страницу с параметром shell=android: по нему
# app.js включает мобильную раскладку и прячет недоступное на телефоне.
ANDROID_SHELL_QUERY = "shell=android"
# Единственный экземпляр программы: именованный мьютекс Windows. Повторный
# запуск не открывает второе окно (иначе два процесса делят порты 8000–8002,
# перезаписывают правила UPnP и конфликтуют за кэш WebView2), а разворачивает
# уже работающее окно и выходит.
APP_MUTEX_NAME = "Global\\GarnyDS_SingleInstance_Mutex"
APP_MUTEX_NAME_FALLBACK = "Local\\GarnyDS_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
# Минимальный комфортный размер окна: при меньшей ширине карточки главного меню
# превращались в узкие столбики, а содержимое вылезало за границы карточек.
WINDOW_MIN_SIZE = (540, 620)
# Плавающее окно настольной партии: компактное окно поверх всех окон, чтобы
# ходить в игру и параллельно заниматься другими делами. Минимальный размер —
# тот, при котором доска ещё помещается целиком.
MINI_WINDOW_SIZE = (430, 620)
MINI_WINDOW_MIN_SIZE = (340, 460)
# Отступ окна партии от правого нижнего угла экрана.
MINI_WINDOW_MARGIN = 24
# Заголовок окна партии. Слова APP_NAME в нём нет намеренно: по заголовку
# activate_existing_window() ищет главное окно программы.
MINI_WINDOW_TITLE = "Окно партии"
# Окно, открытое без стола: тот же игровой зал целиком (выбор игры, создание
# стола, список столов). Ключ окна в списке открытых окон и его заголовок.
# Ключ проходит MINI_TABLE_RE, поэтому живёт в одном списке с окнами столов.
MINI_LOBBY_KEY = "lobby"
MINI_LOBBY_TITLE = "Окно игр"
# Номер стола с сервера — короткий hex (uuid4().hex[:8]); всё остальное в
# адресе окна отвергаем, чтобы ?table= нельзя было подменить чем угодно.
MINI_TABLE_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
# Запасной профиль WebView2 в %TEMP% (с привязкой к PID). Создаётся только если
# основной профиль занят или недоступен для записи, и удаляется при закрытии.
WEBVIEW_PROFILE_TMP_PREFIX = "garnyds-webview-"
# Последняя опубликованная версия: внешний манифест (GARNYDS_LATEST_URL),
# файл latest_version.json в каталоге данных или значение ниже.
# Запасное значение равно текущей версии: если манифест недоступен, приложение
# не сравнивает себя с устаревшей цифрой и не пишет «эта новее».
# /api/version читает источник заново (с коротким кэшем), поэтому цифра
# версии в главном меню обновляется без перезапуска приложения.
LATEST_VERSION_FALLBACK = APP_VERSION
LATEST_VERSION_URL = os.environ.get("GARNYDS_LATEST_URL", "").strip()
LATEST_VERSION_TTL = 30.0
DEFAULT_PORT = 8000
PORT_ATTEMPTS = 10
# Раздатчик файлов у каждого участника: первый свободный порт начиная с 8001.
SHARE_PORT_BASE = 8001
SHARE_PORT_ATTEMPTS = 20
# Встроенный STUN-сервер хоста: UDP 8002 (или свободный room_port + 2).
STUN_HOST_PORT_BASE = 8002
STUN_HOST_PORT_ATTEMPTS = 2
# Общий бюджет каскадного определения IP и одиночного запроса STUN.
IP_DETECT_TIMEOUT = 6.0
STUN_PROBE_TIMEOUT = 1.5
# Внешняя проверка открытых портов (TCP снаружи): короткий бюджет, чтобы
# плашка «перезагрузите роутер» появлялась сразу, а не через полминуты.
EXTERNAL_PROBE_TIMEOUT = 1.5
MAX_STUN_SERVERS = 24
# Базовые + расширенный пул резервных STUN-серверов (используется, пока
# пользователь не изменил список в блоке «Сетевые серверы (STUN)»).
DEFAULT_STUN_SERVERS: List[str] = [
    "stun:stun.sipnet.ru:3478",
    "stun:stun.yandex.ru:3478",
    "stun:stun.sipnet.net:3478",
    "stun:stun.zadarma.com:3478",
    "stun:stun.mangotele.com:3478",
    "stun:stun.arbuz.ru:3478",
    "stun:stun.comtube.ru:3478",
    "stun:stun.cloudflare.com:3478",
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.voip.blackberry.com:3478",
    "stun:stun.antisip.com:3478",
    "stun:stun.flashdance.cx:3478",
]
IP_STATUS_UNKNOWN = (
    "IP не определён (UPnP и STUN недоступны) — добавьте рабочий STUN-сервер "
    "в настройках ниже или откройте порты 8000–8002 вручную"
)
# Запасная проверка формата, если модуль stun_server недоступен.
STUN_FALLBACK_RE = re.compile(r"^stun:[a-z0-9][a-z0-9\-.]*(?::\d{1,5})?$")
# Групповой чат по схеме WebRTC Mesh: каждый участник соединяется с каждым.
MAX_PEERS = 8
DEFAULT_PEER_NAME = "Гость"
# Аватарки участников: восемь встроенных SVG-зверей. Номер аватарки выдаёт
# сервер комнаты (-1 в настройках = «Авто», выбрать случайную).
AVATAR_COUNT = 8
MAX_NAME_LENGTH = 24
MAX_ROOM_PASSWORD = 64
MAX_CHAT_LENGTH = 2000
MAX_FILE_NAME = 120
MAX_GAME_TABLES = 12
MAX_TABLE_LOG = 40
TABLE_IDLE_SECONDS = 6 * 3600
BOT_MOVE_LIMIT = 400
# Бот «думает» как человек: перед каждым ходом пауза от 1 до 3 секунд,
# иначе его ответы приходят быстрее, чем игрок успевает прочитать стол.
BOT_THINK_SECONDS = (1.0, 3.0)
# Защита от флуда: одно WebSocket-сообщение не больше 64 КБ.
MAX_WS_MESSAGE_BYTES = 64 * 1024
MAX_WS_MESSAGE_CHARS = MAX_WS_MESSAGE_BYTES - 2048
# Brute-force: 3 неверных пароля с одного IP -> блокировка на 15 минут.
LOGIN_FAIL_LIMIT = 3
LOGIN_FAIL_WINDOW = 10 * 60
LOGIN_BAN_SECONDS = 15 * 60
# Бан участника хостом (пункт «кикнуть и забанить»): сутки на IP.
HOST_BAN_SECONDS = 24 * 60 * 60
# file_id из secrets.token_urlsafe(32) — подобрать перебором невозможно.
FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
# Кинозал: интернет-ссылка разрешается в прямой поток через yt-dlp,
# после чего все участники смотрят один и тот же <video> и синхронизируются.
CINEMA_URL_MAX = 4096
CINEMA_RESOLVE_TTL = 1800
# yt-dlp иногда «зависает» на защите площадки: общий предел ожидания,
# после которого участник получает понятную ошибку вместо вечного спиннера.
CINEMA_RESOLVE_TIMEOUT = 45.0
CINEMA_MANIFEST_MAX_BYTES = 4 * 1024 * 1024
# Прокси кинозала: подключение к CDN ограничено по времени, а заголовки
# источника (Referer/Cookie) запоминаются по контексту ctx — один фильм — один
# контекст, поэтому потоки разных площадок не путают подписи друг друга.
CINEMA_PROXY_CONNECT_TIMEOUT = 8.0
CINEMA_PROXY_READ_TIMEOUT = 30.0
CINEMA_PROXY_CTX_MAX = 256
CINEMA_DIRECT_EXTENSIONS = (
    ".mp4",
    ".m4v",
    ".webm",
    ".mkv",
    ".mov",
    ".ogv",
    ".ogg",
    ".flv",
    ".ts",
    ".avi",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".m2ts",
    ".mts",
    ".vob",
    ".3gp",
    ".divx",
)
# Технический идентификатор потока зрителя: по нему сервер гасит только его
# ffmpeg (перемотка, закрытие кинозала), не трогая потоки остальных.
CINEMA_SID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
CINEMA_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"
)
CINEMA_URI_ATTR_RE = re.compile(r'(URI=")([^"]+)(")')
# Служебные типы WS-сообщений: клиент не может их подделать (спуфинг событий).
# "moderate" сюда не входит: это команда хоста, её обрабатывает сервер (только loopback).
RESERVED_SIGNALS = frozenset(
    {
        "welcome",
        "peer-joined",
        "peer-left",
        "peer-renamed",
        "peer-avatar",
        "room-full",
        "bad-password",
        "banned",
        "kicked",
        "games-tables",
        "game-table",
        "hello-ack",
        "lan_connect",
        "file_stop",
    }
)

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# --------------------------------------------------------------------------- #
#  Пути и логирование
# --------------------------------------------------------------------------- #
def resource_dir() -> Path:
    """Каталог со статикой: рядом со скриптом или внутри сборки (onedir: _internal)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    # Смартфон: переменной %APPDATA% там нет, каталог данных передаёт оболочка
    # APK (внутренняя память приложения — доступна без разрешений).
    override = os.environ.get("GARNYDS_DATA_DIR", "").strip()
    if override:
        folder = Path(override)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return folder
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    folder = Path(base) / APP_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = Path.home() / f".{APP_NAME.lower()}"
        folder.mkdir(parents=True, exist_ok=True)
    return folder


UPLOADS_DIR_NAME = "uploads"
# Скачанные обновления: установщик лежит здесь до запуска, а после установки
# папка полностью очищается при старте новой версии.
UPDATES_DIR_NAME = "updates"
# Копии фильмов кинозала (загрузка хостом) живут в uploads сутки: сами файлы
# чата сервер не хранит — они идут потоком от отправителя.
UPLOADS_MAX_AGE = 24 * 60 * 60
# Запас свободного места, который сервер не отдаёт под копии загруженных
# фильмов: диск не должен заполниться целиком — иначе перестанут работать
# журналы, сертификаты и сама комната.
# Фиксированные 512 МБ отказывали в приёме даже мелкого файла, когда на диске
# оставалось меньше «файл + 512 МБ». Теперь резерв — 64 МБ или десятая часть
# свободного места (что меньше), поэтому 413 приходит только при реальной
# нехватке.
UPLOAD_FREE_RESERVE = 64 * 1024 * 1024
# Предел 512 МБ относится только к загрузке фильма кинозала через браузер
# (/api/files/upload): там файл копируется в uploads, и такой размер ещё
# помещается на диск хоста. В окне программы фильм и файлы чата передаются
# по исходному пути (/api/files/register) или через WS-туннель без лимита.
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
# Картинки из буфера обмена и скриншоты (Ctrl+V в чате): живут только в
# оперативной памяти сервера комнаты и на диск не пишутся вообще. В чате
# держатся только последние CHAT_IMAGE_LIMIT картинок — ровно столько же
# хранит лента участников, всё более старое вытесняется сразу.
CHAT_IMAGE_LIMIT = 5
CHAT_IMAGE_MAX_BYTES = 6 * 1024 * 1024
CHAT_IMAGE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
CHAT_IMAGE_TOO_BIG = "Картинка больше 6 МБ — пришлите картинку поменьше"
# Исходник с диска для превращения в превью чата (перетаскивание из проводника
# в окне программы): файл только читается в память вкладки, на диск ничего не
# пишется. Лимит выше 6 МБ, потому что сжимает картинку уже сама вкладка.
CHAT_IMAGE_LOCAL_MAX_BYTES = 64 * 1024 * 1024
# Сколько ждём ответа от компьютера участника при проксировании его файла.
# Адреса проверяются параллельно, поэтому таймаут — общий на весь перебор:
# недоступный адрес не должен задерживать файл и подвешивать кинозал.
FILE_PROXY_TIMEOUT = 12.0
# Резервный путь файлов: поток через WebSocket комнаты. Порты участника могут
# быть закрыты снаружи (чужой роутер, VPN без проброса), но исходящее
# WS-соединение уже установлено — по нему байты и идут. Копий на диске нет:
# сервер отдаёт получателю ровно то, что владелец прочитал у себя.
FILE_TUNNEL_CHUNK = 48 * 1024
# Размер кадра ограничен лимитом WS (64 КБ), поэтому кусок 48 КБ + 32 байта
# с номером передачи помещается в один бинарный кадр.
FILE_TUNNEL_TICKET_BYTES = 32
# Очередь между владельцем и получателем: при переполнении чтение из сокета
# останавливается (backpressure), поэтому память не растёт бесконечно.
FILE_TUNNEL_QUEUE_CHUNKS = 24
# Ожидание первого куска: неответивший владелец не должен держать вкладку.
FILE_TUNNEL_TIMEOUT = 20.0
# Молчание посреди передачи (нет новых кусков) — туннель закрывается.
FILE_TUNNEL_IDLE = 45.0
# Сколько помним, что прямой путь к владельцу не работал: иначе перемотка в
# кинозале каждый раз ждала бы полный таймаут перебора адресов.
FILE_DIRECT_COOLDOWN = 120.0
# Сколько ждём прямой путь, когда есть резерв: быстрее переключаемся на WS.
FILE_DIRECT_FAST_TIMEOUT = 6.0
# Чтение потока большого файла: короткий таймаут перебора адресов не должен
# рвать долгую передачу — победившему сокету даём щедрый таймаут на чтение.
FILE_STREAM_TIMEOUT = 300.0


def upload_free_reserve(free_space: int) -> int:
    """Сколько места оставить свободным при приёме копии файла.

    Резерв не больше десятой части свободного объёма: на большом диске он не
    мешает, а на почти заполненном не превращается в запрет любого файла.
    """
    free = max(0, int(free_space))
    return min(UPLOAD_FREE_RESERVE, free // 10)


def uploads_dir() -> Path:
    """Папка загрузок кинозала: копии фильмов, выбранных хостом."""
    folder = data_dir() / UPLOADS_DIR_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def cleanup_uploads(max_age: float = UPLOADS_MAX_AGE) -> int:
    """Удаляет старые копии загрузок кинозала из uploads."""
    folder = uploads_dir()
    if not folder.is_dir():
        return 0
    now = time.time()
    removed = 0
    try:
        entries = list(folder.iterdir())
    except OSError:
        return 0
    for item in entries:
        try:
            if not item.is_file():
                continue
            if now - item.stat().st_mtime < max_age:
                continue
            item.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    if removed:
        log(f"временные загрузки: удалено файлов {removed}")
    return removed


def cleanup_update_leftovers(attempts: int = 15, delay: float = 2.0) -> int:
    """Полностью очищает папку скачанных обновлений при старте программы.

    После установки обновления в папке остаётся сам установщик (и, бывает,
    недокачанный ``.part``): удалить его изнутри установки нельзя — Inno Setup
    ещё держит файл. Поэтому чистит уже новая версия при старте; если файл
    ещё занят, попытка повторяется через ``delay`` секунд (всего ``attempts``).
    Несуществующую папку функция не создаёт. Возвращает число оставшихся файлов.
    """
    if updater is None:
        return 0
    folder = data_dir() / UPDATES_DIR_NAME
    if not folder.is_dir():
        return 0
    tries = max(1, int(attempts))
    leftover = 0
    for attempt in range(tries):
        try:
            leftover = int(updater.cleanup_downloads(folder, APP_VERSION))
        except Exception as exc:  # noqa: BLE001 - уборка не должна ломать старт
            log(f"Обновление: очистка папки загрузок не удалась: {exc}")
            return 0
        if not leftover:
            return 0
        if attempt + 1 < tries:
            time.sleep(delay)
    log(f"Обновление: папка загрузок очистится при следующем запуске (осталось {leftover})")
    return leftover


def static_dir() -> Path:
    """Каталог статики: GARNYDS_STATIC_DIR переопределяет путь.

    В APK python-исходники упакованы в assets и не лежат на диске, поэтому
    оболочка Android заранее распаковывает файлы интерфейса во внутреннюю
    память приложения и передаёт этот каталог переменной окружения.
    """
    override = os.environ.get("GARNYDS_STATIC_DIR", "").strip()
    if override:
        return Path(override)
    return resource_dir() / "static"


STATIC_DIR = static_dir()
CONFIG_FILE = data_dir() / "config.json"
LOG_FILE = data_dir() / "garnyds.log"
LATEST_VERSION_FILE = data_dir() / "latest_version.json"
_latest_version_cache: Dict[str, Any] = {"stamp": 0.0, "version": "", "source": ""}

_log_lock = threading.Lock()


class _NullStream:
    """Заглушка потока вывода: у windowed-сборки нет ни stdout, ни stderr."""

    encoding = "utf-8"
    errors = "replace"

    def write(self, data: str) -> int:
        return len(data or "")

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def fileno(self) -> int:
        raise OSError("поток вывода недоступен")

    def close(self) -> None:
        pass

    @property
    def buffer(self) -> "_NullStream":
        return self


def ensure_standard_streams() -> None:
    """Подменяет отсутствующие stdout/stderr (pythonw, --windowed).

    uvicorn при настройке логирования вызывает ``sys.stdout.isatty()``,
    и при ``None`` падает с AttributeError ещё до старта сервера.
    """
    if sys.stdout is None:
        sys.stdout = _NullStream()  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _NullStream()  # type: ignore[assignment]


# Журнал держим в одном открытом файле: открыть/закрыть его на каждой строке —
# это лишние системные вызовы на каждый ping и каждый кадр статистики.
LOG_MAX_BYTES = 2 * 1024 * 1024
_log_handle: Optional[Any] = None
_log_handle_size = 0


def _open_log_handle() -> Optional[Any]:
    """Открывает журнал на дозапись и запоминает его размер."""
    global _log_handle, _log_handle_size
    try:
        _log_handle = open(LOG_FILE, "a", encoding="utf-8")
        try:
            _log_handle_size = LOG_FILE.stat().st_size
        except OSError:
            _log_handle_size = 0
    except OSError:
        _log_handle = None
        _log_handle_size = 0
    return _log_handle


def _rotate_log() -> None:
    """Переносит переросший журнал в ``garnyds.log.1`` (старый архив удаляется).

    Вызывается под ``_log_lock``. Хранится не больше двух файлов: журнал нужен
    только для разбора последних событий, а не как архив на сотни мегабайт.
    """
    global _log_handle, _log_handle_size
    if _log_handle is not None:
        try:
            _log_handle.close()
        except OSError:
            pass
        _log_handle = None
    backup = LOG_FILE.with_name(LOG_FILE.name + ".1")
    try:
        if backup.exists():
            backup.unlink()
        LOG_FILE.replace(backup)
    except OSError:
        pass
    _open_log_handle()


def log(message: str) -> None:
    """Логирование в файл и в stderr (у windowed-сборки консоли нет)."""
    global _log_handle, _log_handle_size
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass
    payload = line + "\n"
    try:
        with _log_lock:
            handle = _log_handle or _open_log_handle()
            if handle is None:
                return
            handle.write(payload)
            handle.flush()
            _log_handle_size += len(payload)
            if _log_handle_size > LOG_MAX_BYTES:
                _rotate_log()
    except (OSError, ValueError):
        # Файл могли удалить или профиль стал недоступен — переоткроем позже.
        _log_handle = None
        _log_handle_size = 0


# Журнал обновлений пишется в тот же main.log, что и остальные сообщения.
if updater is not None:
    try:
        updater.set_logger(log)
    except Exception as exc:  # noqa: BLE001 - журнал не критичен
        print(f"Журнал обновлений не подключён: {exc}", file=sys.stderr)

# Что сделать перед заменой файлов установщиком: окно закрывает main().
_UPDATE_EXIT_HOOKS: List[Any] = []


def register_update_exit(func: Any) -> None:
    """Регистрирует закрытие окна и серверов перед установкой обновления."""
    if callable(func) and func not in _UPDATE_EXIT_HOOKS:
        _UPDATE_EXIT_HOOKS.append(func)


def run_update_exit_hooks() -> None:
    """Вызывается из фонового потока обновления после запуска установщика."""
    for func in list(_UPDATE_EXIT_HOOKS):
        try:
            func()
        except Exception as exc:  # noqa: BLE001 - приложение уже могло закрыться
            log(f"Обновление: выход перед установкой не удался: {exc}")


# --------------------------------------------------------------------------- #
#  Версия приложения и проверка доступного обновления
# --------------------------------------------------------------------------- #
def parse_version(value: str) -> tuple:
    """Превращает «1.5.2» или «4.2.3.2» в сравниваемый кортеж из 4 чисел.

    Кортеж всегда добивается нулями до четырёх элементов: иначе «4.2.3» и
    «4.2.3.0» давали бы разную длину, а «4.2.3.2» и «4.2.3» сравнивались бы
    как разные версии при равных первых трёх числах.
    """
    parts: List[int] = []
    for chunk in str(value or "").replace("-", ".").replace("_", ".").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def compare_versions(current: str, latest: str) -> str:
    """Возвращает update / actual / newer для текущей версии относительно доступной."""
    if parse_version(latest) > parse_version(current):
        return "update"
    if parse_version(latest) < parse_version(current):
        return "newer"
    return "actual"


def read_version_source() -> tuple:
    """Доступная версия из внешнего манифеста, файла рядом с данными или запасная."""
    now = time.time()
    cached = _latest_version_cache
    if cached["version"] and now - float(cached["stamp"]) < LATEST_VERSION_TTL:
        return str(cached["version"]), str(cached["source"])
    version, source = "", ""
    if LATEST_VERSION_URL:
        try:
            request = urllib.request.Request(
                LATEST_VERSION_URL,
                headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                raw = response.read().decode("utf-8", "replace")
            payload = json.loads(raw or "{}")
            if isinstance(payload, dict):
                version = str(
                    payload.get("version") or payload.get("latest") or ""
                ).strip()
            elif isinstance(payload, str):
                version = payload.strip()
            if version:
                source = "url"
        except Exception as exc:  # noqa: BLE001 - сеть бывает недоступна
            log(f"Проверка обновлений недоступна: {exc}")
    if not version:
        try:
            if LATEST_VERSION_FILE.is_file():
                raw = LATEST_VERSION_FILE.read_text(encoding="utf-8")
                payload = json.loads(raw or "{}")
                if isinstance(payload, dict):
                    version = str(
                        payload.get("version") or payload.get("latest") or ""
                    ).strip()
                elif isinstance(payload, str):
                    version = payload.strip()
                if version:
                    source = "file"
        except (OSError, ValueError) as exc:
            log(f"Файл версии не прочитан: {exc}")
    if not version:
        version, source = LATEST_VERSION_FALLBACK, "default"
    cached["stamp"] = now
    cached["version"] = version
    cached["source"] = source
    return version, source


def version_payload() -> Dict[str, Any]:
    """Данные для главного меню: текущая версия, доступная и статус сравнения."""
    latest, source = read_version_source()
    status = compare_versions(APP_VERSION, latest)
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "current": APP_VERSION,
        "latest": latest,
        "status": status,
        "source": source,
        "updateAvailable": status == "update",
    }


# --------------------------------------------------------------------------- #
#  HTTPS: самоподписанные сертификаты для камеры/микрофона
# --------------------------------------------------------------------------- #
CERT_FILE_NAME = "cert.pem"
KEY_FILE_NAME = "key.pem"
CERT_META_NAME = "cert.meta.json"
CERT_DIR_NAME = "certs"
CERT_VALID_DAYS = 3650
# Версия схемы сертификата: при смене значения сертификат перевыпускается.
# v3 — нейтральный сертификат: в теме только CN=localhost, без названия
# программы и без имени компьютера.
CERT_SCHEME = "localhost-ecdsa-p256-tls12-v3"
TLS_MIN_VERSION = "TLSv1.2"
# Нейтральное имя в сертификате: одинаковое у всех установок.
CERT_COMMON_NAME = "localhost"


def cert_dir() -> Path:
    """Каталог, где лежат сгенерированные cert.pem и key.pem."""
    folder = data_dir() / CERT_DIR_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = data_dir()
    return folder


def _certificate_sans() -> List[Any]:
    """SAN для сертификата: localhost, локальные IPv4 и все глобальные IPv6.

    Имя ПК не попадает в сертификат: он нейтральный и одинаковый у всех
    установок, а вход в интерфейс идёт по https://127.0.0.1:<порт>.
    Глобальный IPv6 добавляется, чтобы гости, зашедшие по ссылке
    ``https://[IPv6]:port/``, не получали ошибку имени в сертификате.
    """
    from cryptography import x509

    names: List[Any] = [x509.DNSName("localhost")]
    addresses = ["127.0.0.1"]
    addresses.extend(collect_ipv4_addresses())
    seen = set()
    for ip in addresses:
        if not _valid_ipv4(ip) or ip in seen:
            continue
        seen.add(ip)
        names.append(x509.IPAddress(ipaddress.ip_address(ip)))
    for ipv6 in collect_ipv6_addresses():
        if ipv6 in seen:
            continue
        try:
            names.append(x509.IPAddress(ipaddress.IPv6Address(ipv6)))
        except ValueError:
            continue
        seen.add(ipv6)
    return names


def _cert_meta_path() -> Path:
    return cert_dir() / CERT_META_NAME


def _cert_passes_checks(cert_path: Path, key_path: Path) -> bool:
    """Сертификат годен: ключ RSA >= 2048 / ECDSA P-256, SAN и срок > 14 дней.

    Дополнительно сверяется ``CERT_SCHEME``: после обновления схемы старые
    файлы перевыпускаются автоматически (мета пишется рядом).
    """
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec, rsa
    except Exception:  # noqa: BLE001
        return False
    try:
        meta = json.loads(_cert_meta_path().read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return False
    if not isinstance(meta, dict) or meta.get("scheme") != CERT_SCHEME:
        return False
    # Глобальные IPv6 могли появиться или смениться (DHCPv6, новый префикс
    # провайдера): тогда SAN устарел и сертификат перевыпускается. Сравниваем
    # весь список адресов, а не только первый, — в SAN теперь входят все.
    expected_v6 = sorted(collect_ipv6_addresses())
    saved_v6 = meta.get("ipv6Addresses")
    if saved_v6 is None:
        saved_v6 = [meta.get("ipv6")] if meta.get("ipv6") else []
    if not isinstance(saved_v6, (list, tuple)):
        saved_v6 = [saved_v6]
    saved_list = sorted(str(item) for item in saved_v6 if str(item or "").strip())
    if saved_list != expected_v6:
        return False
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        certificate = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except Exception:  # noqa: BLE001
        return False
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            return False
    elif isinstance(key, ec.EllipticCurvePrivateKey):
        if not isinstance(key.curve, ec.SECP256R1):
            return False
    else:
        return False
    try:
        expires = certificate.not_valid_after_utc
    except AttributeError:  # cryptography < 42
        expires = certificate.not_valid_after.replace(tzinfo=datetime.timezone.utc)
    if expires - datetime.datetime.now(datetime.timezone.utc) < datetime.timedelta(days=14):
        return False
    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except Exception:  # noqa: BLE001
        return False
    return bool(san.value.get_values_for_type(x509.DNSName))


def ensure_certificates() -> Optional[tuple]:
    """Генерирует (или обновляет) самоподписанные сертификаты cert.pem/key.pem.

    Ключ — ECDSA P-256 (быстрее RSA и короче handshake). Сертификат валиден
    10 лет, тема и издатель — только ``CN=localhost`` (без названия программы
    и имени компьютера), SAN — localhost и локальные IPv4, EKU serverAuth.
    Возвращает ``(cert_path, key_path)`` либо ``None``, если библиотека
    ``cryptography`` недоступна или файлы записать не удалось.
    """
    if IS_ANDROID:
        # В APK интерфейс открывается по http://127.0.0.1: браузер считает
        # петлевой адрес доверенным, поэтому TLS с самоподписанным сертификатом
        # не нужен, а его проверка в WebView только мешала бы.
        return None
    cert_path = cert_dir() / CERT_FILE_NAME
    key_path = cert_dir() / KEY_FILE_NAME
    if (
        cert_path.is_file()
        and key_path.is_file()
        and cert_path.stat().st_size
        and key_path.stat().st_size
        and _cert_passes_checks(cert_path, key_path)
    ):
        return cert_path, key_path
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except Exception as exc:  # noqa: BLE001
        log(f"HTTPS недоступен: нет библиотеки cryptography ({exc})")
        return None
    try:
        key = ec.generate_private_key(ec.SECP256R1())
        subject = issuer = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, CERT_COMMON_NAME)]
        )
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=CERT_VALID_DAYS))
            .add_extension(x509.SubjectAlternativeName(_certificate_sans()), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        _cert_meta_path().write_text(
            json.dumps(
                {
                    "scheme": CERT_SCHEME,
                    "key": "ECDSA P-256",
                    "tls": [TLS_MIN_VERSION, "TLSv1.3"],
                    "ipv6": global_ipv6_address(),
                    "ipv6Addresses": collect_ipv6_addresses(),
                    "created": now.isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось создать самоподписанный сертификат: {exc}")
        return None
    log(f"HTTPS сертификат обновлён (ECDSA P-256, TLS 1.2/1.3): {cert_path}")
    return cert_path, key_path


def rotate_certificates() -> Optional[tuple]:
    """Удаляет старые cert.pem/key.pem/meta и выпускает новую пару на запуск.

    Свежий сертификат при каждом старте программы: тема нейтральная
    (``CN=localhost``), отпечаток не сохраняется между запусками.
    """
    folder = cert_dir()
    for name in (CERT_FILE_NAME, KEY_FILE_NAME, CERT_META_NAME):
        path = folder / name
        try:
            if path.is_file():
                path.unlink()
        except OSError as exc:
            log(f"HTTPS: не удалось удалить {name}: {exc}")
    with _tls_context_lock:
        _tls_context_cache["context"] = None
        _tls_context_cache["stamp"] = 0.0
        _tls_context_cache["files"] = None
    return ensure_certificates()


def build_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    """SSL-контекст сервера: только TLS 1.2 и TLS 1.3, стойкие шифры.

    Отключены сжатие (CRIME), TLS 1.0/1.1 и слабые наборы (RC4/3DES/MD5),
    включён приоритет серверных шифров.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    options = ssl.OP_CIPHER_SERVER_PREFERENCE
    options |= getattr(ssl, "OP_NO_COMPRESSION", 0)
    options |= getattr(ssl, "OP_NO_TLSv1", 0)
    options |= getattr(ssl, "OP_NO_TLSv1_1", 0)
    options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    context.options |= options
    context.set_ciphers(
        "ECDHE+AESGCM:ECDHE+CHACHA20:DHE+AESGCM:!aNULL:!eNULL:!MD5:!RC4:!3DES:!DSS"
    )
    context.load_cert_chain(str(cert_path), str(key_path))
    return context


_tls_context_lock = threading.Lock()
_tls_context_cache: Dict[str, Any] = {"stamp": 0.0, "files": None, "context": None}


def server_ssl_context() -> Optional[ssl.SSLContext]:
    """Кэшированный TLS-контекст для uvicorn (сигналинг и файловый сервер)."""
    certificates = ensure_certificates()
    if not certificates:
        return None
    cert_path, key_path = certificates
    try:
        stamp = max(cert_path.stat().st_mtime, key_path.stat().st_mtime)
    except OSError:
        stamp = 0.0
    with _tls_context_lock:
        cached = _tls_context_cache
        if (
            cached["context"] is not None
            and cached["stamp"] == stamp
            and cached["files"] == (str(cert_path), str(key_path))
        ):
            return cached["context"]  # type: ignore[return-value]
        try:
            context = build_ssl_context(cert_path, key_path)
        except Exception as exc:  # noqa: BLE001
            log(f"HTTPS: не удалось собрать SSL-контекст: {exc}")
            return None
        cached["context"] = context
        cached["stamp"] = stamp
        cached["files"] = (str(cert_path), str(key_path))
        log(f"HTTPS: только {TLS_MIN_VERSION}–TLSv1.3, сертификат {cert_path.name}")
        return context


def apply_tls(config: Any) -> bool:
    """Подставляет TLS-контекст (только TLS 1.2/1.3) в uvicorn.Config."""
    context = server_ssl_context()
    if context is None:
        return False
    try:
        # load() нужен, чтобы Server.run не пересоздал context по своим опциям.
        config.load()
    except Exception:  # noqa: BLE001
        pass
    config.ssl = context
    return True


_insecure_ssl_cache: Dict[str, Any] = {"context": None}


def insecure_ssl_context() -> ssl.SSLContext:
    """Контекст без проверки сертификата: только для локального самоподписанного HTTPS.

    Используется прокси кинозала и скачиванием файлов с компьютеров участников
    (их сертификат самоподписанный). Для внешних адресов — обычная проверка.
    """
    context = _insecure_ssl_cache.get("context")
    if context is None:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        _insecure_ssl_cache["context"] = context
    return context


def ssl_context_for_url(url: str) -> ssl.SSLContext:
    """Выбирает SSL-контекст: локальные адреса — самоподписанные, прочие — строго."""
    host = ""
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        host = ""
    if host in {"localhost", "127.0.0.1", "::1"}:
        return insecure_ssl_context()
    try:
        if host and host in collect_ipv4_addresses():
            return insecure_ssl_context()
    except Exception:  # noqa: BLE001
        pass
    return ssl.create_default_context()


def is_certificate_error(exc: BaseException) -> bool:
    """Распознаёт ошибку проверки сертификата внутри цепочки исключений.

    ``urllib`` оборачивает ``ssl.SSLCertVerificationError`` в
    ``urllib.error.URLError`` (поле ``reason``), поэтому проверяем всю цепочку.
    """
    stack: List[BaseException] = [exc]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        text = str(current).lower()
        if "certificate_verify_failed" in text or "certificate verify failed" in text:
            return True
        if isinstance(current, ssl.SSLError) and "certificate" in text:
            return True
        for attribute in ("reason", "__cause__", "__context__"):
            nested = getattr(current, attribute, None)
            if isinstance(nested, BaseException):
                stack.append(nested)
    return False


def open_peer_url(
    url: str,
    timeout: float = 60,
    headers: Optional[Dict[str, str]] = None,
    method: str = "GET",
) -> Any:
    """Открывает ссылку участника: строгая проверка, при самоподписанном — без неё.

    Раздатчик файлов и кинозала у каждого участника работает по своему
    самоподписанному сертификату, поэтому первый запрос идёт с обычной
    проверкой (внешние адреса остаются защищёнными), а при ошибке сертификата
    запрос повторяется без проверки. Иначе скачивание файла с компьютера
    друга падает с ``CERTIFICATE_VERIFY_FAILED``.
    """
    target = str(url or "").strip()
    extra = dict(headers or {})
    try:
        return urllib.request.urlopen(
            urllib.request.Request(target, headers=extra, method=method),
            timeout=timeout,
            context=ssl_context_for_url(target),
        )
    except Exception as exc:  # noqa: BLE001
        if not is_certificate_error(exc):
            raise
        host = ""
        try:
            host = (urlsplit(target).hostname or "").lower()
        except ValueError:
            host = ""
        log(f"TLS: принят самоподписанный сертификат участника {host or target} ({exc})")
    return urllib.request.urlopen(
        urllib.request.Request(target, headers=extra, method=method),
        timeout=timeout,
        context=insecure_ssl_context(),
    )


def relax_stream_timeout(response: Any, timeout: float) -> None:
    """Увеличивает таймаут сокета ответа для долгого чтения потока.

    ``urlopen`` открывает соединение с коротким таймаутом (быстрый перебор
    адресов), но тот же таймаут применяется и к ``read``: на большом файле
    чтение периодически простаивает, и соединение рвётся посреди передачи.
    """
    try:
        fp = getattr(response, "fp", None)
        if fp is not None and hasattr(fp, "settimeout"):
            fp.settimeout(timeout)
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = getattr(getattr(response, "fp", None), "raw", None)
        if raw is not None and hasattr(raw, "settimeout"):
            raw.settimeout(timeout)
    except Exception:  # noqa: BLE001
        pass


def _invoke_ui(control: Any, func: Any) -> Any:
    """Выполняет func в UI-потоке WinForms (иначе диалоги не показываются).

    pywebview вызывает js_api в фоновом потоке, а WinForms-диалоги
    (SaveFileDialog) и tkinter оттуда окно не показывают — нужен message loop
    UI-потока. Тот же приём уже используется для CoreWebView2 в
    ``_attach_webview2_media``.
    """
    try:
        from System import Action
    except Exception:  # noqa: BLE001
        Action = None  # type: ignore[assignment]
    try:
        need_invoke = bool(getattr(control, "InvokeRequired", False))
    except Exception:  # noqa: BLE001
        need_invoke = False
    if Action is None or control is None or not need_invoke:
        return func()
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = func()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    try:
        control.Invoke(Action(run))
    except Exception as exc:  # noqa: BLE001
        log(f"UI-поток: не удалось выполнить вызов в UI-потоке ({exc})")
        return func()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def format_host_for_url(host: str) -> str:
    """Адрес для ссылки: IPv6-литерал должен быть в квадратных скобках."""
    text = str(host or "").strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        return text
    return f"[{text}]" if ":" in text else text


# --------------------------------------------------------------------------- #
#  Код комнаты: короткий код приглашения вместо ссылки
# --------------------------------------------------------------------------- #
# Код живёт только в памяти процесса: в конфиг он не пишется, на диск не
# попадает и меняется при каждом запуске программы (соль из os.urandom).
ROOM_CODE_VERSION = b"room-code-v1"
ROOM_CODE_MASK_LABEL = b"room-code-mask"
ROOM_CODE_SALT_BYTES = 4
ROOM_CODE_PAYLOAD_BYTES = 7  # 4 байта IPv4 + 2 байта порта + 1 байт контрольной суммы
ROOM_CODE_PAYLOAD_BYTES_V6 = 19  # 16 байт IPv6 + 2 байта порта + 1 байт контрольной суммы
ROOM_CODE_CHARS = 15
ROOM_CODE_CHARS_V6 = 31
ROOM_CODE_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ROOM_CODE_RE = re.compile(r"^[0-9A-Za-z]{15}$")
ROOM_CODE_RE_V6 = re.compile(r"^[0-9A-Za-z]{31}$")
# Максимальная длина поля ввода кода в интерфейсе: старые 15-символьные коды
# (IPv4) остаются рабочими, новые IPv6-коды длиннее — 31 символ.
ROOM_CODE_MAX_CHARS = ROOM_CODE_CHARS_V6


def _base62_encode(data: bytes) -> str:
    """Кодирует байты в Base62 (цифры и латинские буквы, без спецсимволов)."""
    number = int.from_bytes(bytes(data), "big")
    if number <= 0:
        return ROOM_CODE_ALPHABET[0]
    base = len(ROOM_CODE_ALPHABET)
    digits: List[str] = []
    while number > 0:
        number, remainder = divmod(number, base)
        digits.append(ROOM_CODE_ALPHABET[remainder])
    return "".join(reversed(digits))


def _base62_decode(text: str) -> Optional[int]:
    """Обратное преобразование Base62; ``None`` при недопустимом символе."""
    number = 0
    base = len(ROOM_CODE_ALPHABET)
    for char in str(text or ""):
        index = ROOM_CODE_ALPHABET.find(char)
        if index < 0:
            return None
        number = number * base + index
    return number


def room_code_mask(salt: bytes, length: int) -> bytes:
    """Маска для адреса: зависит только от соли, поэтому код непостоянен."""
    return hashlib.sha256(ROOM_CODE_MASK_LABEL + bytes(salt)).digest()[:length]


def room_code_checksum(salt: bytes, packed: bytes) -> bytes:
    """Один байт контрольной суммы: ловит опечатку в коде."""
    return hashlib.sha256(ROOM_CODE_VERSION + bytes(salt) + bytes(packed)).digest()[:1]


def encode_room_code(ip: str, port: int, salt: Optional[bytes] = None) -> str:
    """Короткий код комнаты: адрес без открытого IP и со свежей солью.

    ``ip`` и ``port`` кодируются вместе с контрольной суммой и маскируются
    хешем от случайной соли: два кода для одного и того же адреса не
    совпадают, а сам IP в коде не читается. Код только кодирует адрес —
    доступ к комнате по-прежнему защищает пароль комнаты.

    IPv4-адрес даёт прежний 15-символьный код (совместимость со старыми
    кодами), IPv6-адрес — 31-символьный: 16 байт адреса не укладываются в
    старый формат.
    """
    address = str(ip or "").strip()
    if address.startswith("[") and address.endswith("]"):
        address = address[1:-1]
    number = int(port)
    if not 1 <= number <= 65535:
        raise ValueError("нужен порт 1..65535")
    if _valid_ipv4(address):
        packed = ipaddress.IPv4Address(address).packed + number.to_bytes(2, "big")
        chars = ROOM_CODE_CHARS
    else:
        ipv6 = normalize_ipv6(address)
        if not ipv6:
            raise ValueError("нужен корректный IPv4 или IPv6-адрес")
        packed = ipaddress.IPv6Address(ipv6).packed + number.to_bytes(2, "big")
        chars = ROOM_CODE_CHARS_V6
    payload_salt = bytes(salt) if salt else os.urandom(ROOM_CODE_SALT_BYTES)
    if len(payload_salt) != ROOM_CODE_SALT_BYTES:
        raise ValueError("соль должна быть 4 байта")
    plain = packed + room_code_checksum(payload_salt, packed)
    mask = room_code_mask(payload_salt, len(plain))
    masked = bytes(left ^ right for left, right in zip(plain, mask))
    code = _base62_encode(payload_salt + masked)
    if len(code) > chars:
        raise ValueError("код комнаты длиннее допустимого")
    return code.rjust(chars, ROOM_CODE_ALPHABET[0])


def decode_room_code(text: str) -> Optional[tuple]:
    """Разбирает код комнаты в ``(ip, port)`` или возвращает ``None``.

    Принимаются коды двух длин: 15 символов (IPv4, старый формат) и 31
    символ (IPv6). Обрезанный код, опечатка и чужая строка отбрасываются
    по длине, адресу и контрольной сумме.
    """
    candidate = str(text or "").strip()
    if ROOM_CODE_RE.fullmatch(candidate):
        payload_bytes = ROOM_CODE_PAYLOAD_BYTES
    elif ROOM_CODE_RE_V6.fullmatch(candidate):
        payload_bytes = ROOM_CODE_PAYLOAD_BYTES_V6
    else:
        return None
    number = _base62_decode(candidate)
    if number is None or number <= 0:
        return None
    total = ROOM_CODE_SALT_BYTES + payload_bytes
    try:
        raw = number.to_bytes(total, "big")
    except OverflowError:
        return None
    salt = raw[:ROOM_CODE_SALT_BYTES]
    masked = raw[ROOM_CODE_SALT_BYTES:]
    mask = room_code_mask(salt, len(masked))
    plain = bytes(left ^ right for left, right in zip(masked, mask))
    packed, checksum = plain[:-1], plain[-1:]
    if not hmac.compare_digest(checksum, room_code_checksum(salt, packed)):
        return None
    body = packed[:-2]
    port = int.from_bytes(packed[-2:], "big")
    if not 1 <= port <= 65535:
        return None
    if len(body) == 4:
        address = str(ipaddress.IPv4Address(body))
        if not _valid_ipv4(address):
            return None
        return address, port
    if len(body) == 16:
        address = str(ipaddress.IPv6Address(body))
        if not _valid_ipv6(address):
            return None
        return address, port
    return None


class RoomCodeState:
    """Код текущего запуска: только память, без записи в config.json."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ip = ""
        self._port = 0
        self._code = ""

    def code_for(self, ip: str, port: int, refresh: bool = False) -> str:
        """Код для адреса; перевыпускается при смене адреса или ``refresh``."""
        address = str(ip or "").strip()
        # IPv6 приходит из интерфейса в любом виде (со скобками, с scope-id):
        # код выпускается для канонической записи, иначе адрес «меняется»
        # на каждом запросе и код перевыпускается без причины.
        normalized = normalize_ipv6(address)
        if normalized:
            address = normalized
        number = int(port)
        with self._lock:
            if (
                refresh
                or not self._code
                or self._ip != address
                or self._port != number
            ):
                try:
                    self._code = encode_room_code(address, number)
                except ValueError:
                    self._code = ""
                    return ""
                self._ip = address
                self._port = number
            return self._code

    def reset(self) -> None:
        """Забыть код (выход из комнаты или смена адреса)."""
        with self._lock:
            self._ip = ""
            self._port = 0
            self._code = ""


room_code_state = RoomCodeState()


def room_code_target(address: str = "", default_port: int = DEFAULT_PORT) -> tuple:
    """Адрес из подсказки клиента: ``IP:порт``, ``[IPv6]:порт``, ссылка или пусто.

    Клиент присылает тот адрес, который показывает в интерфейсе (внешний
    через UPnP, локальный или глобальный IPv6). Некорректный адрес
    заменяется основным адресом компьютера: сначала IPv4, затем IPv6.
    """
    text = str(address or "").strip()
    if text:
        candidate = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", text)
        candidate = candidate.split("/")[0].strip()
        host, port = split_host_port(candidate)
        port_ok = not port or 1 <= port <= 65535
        normalized = normalize_ipv6(host)
        if normalized and port_ok:
            return normalized, port or int(default_port)
        if _valid_ipv4(host) and port_ok:
            return host, port or int(default_port)
    ips = collect_ipv4_addresses()
    primary = primary_ipv4_address(ips)
    if primary:
        return primary, int(default_port)
    return global_ipv6_address() or "127.0.0.1", int(default_port)


# --------------------------------------------------------------------------- #
#  Кинозал: прямые медиапотоки из интернета
# --------------------------------------------------------------------------- #
def cinema_looks_direct(url: str) -> bool:
    """Ссылка уже указывает на файл или поток: yt-dlp для неё не нужен."""
    lowered = str(url or "").lower()
    path = ""
    try:
        path = urlsplit(lowered).path
    except ValueError:
        path = lowered
    if path.endswith(CINEMA_DIRECT_EXTENSIONS):
        return True
    return ".m3u8" in path


def cinema_kind_for(url: str, protocol: str = "") -> str:
    """HLS-манифест играем через hls.js, всё остальное — обычным <video>."""
    marker = f"{url} {protocol}".lower()
    return "hls" if ("m3u8" in marker or "mpegurl" in marker) else "video"


def cinema_proxy_link(url: str, ctx: str = "") -> str:
    """Ссылка на сегмент/манифест через прокси комнаты.

    ``ctx`` — контекст заголовков источника (Referer/Cookie) в пределах сессии
    сервера: по нему прокси берёт подпись конкретного фильма, а не общий
    заголовок хоста (у площадок на одном CDN подписи разные).
    """
    link = "/api/cinema/proxy?url=" + quote(url, safe="")
    key = str(ctx or "").strip()
    if key:
        link += "&ctx=" + quote(key, safe="")
    return link


def cinema_rewrite_manifest(text: str, base_url: str, ctx: str = "") -> str:
    """Переписывает HLS-манифест так, чтобы сегменты шли через прокси комнаты.

    Иначе браузер тянет сегменты напрямую и упирается в CORS/CDN-подпись.
    ``ctx`` прокидывается во все вложенные ссылки: манифесты вариантов,
    сегменты, ключи ``#EXT-X-KEY`` и карты ``#EXT-X-MAP``.
    """
    lines: List[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            lines.append(
                CINEMA_URI_ATTR_RE.sub(
                    lambda match: match.group(1)
                    + cinema_proxy_link(urljoin(base_url, match.group(2)), ctx)
                    + match.group(3),
                    line,
                )
            )
            continue
        lines.append(cinema_proxy_link(urljoin(base_url, line), ctx))
    return "\n".join(lines) + "\n"


# Первые байты ответа, по которым видно HLS-манифест (даже без .m3u8 в ссылке).
CINEMA_SNIFF_BYTES = 64


def cinema_is_manifest_hint(url: str, content_type: str = "") -> bool:
    """Ссылка или MIME подсказывают HLS: ``.m3u8`` в пути либо ``mpegurl``."""
    if cinema_proxy is not None:
        return cinema_proxy.is_hls_hint(url, content_type)
    kind = str(content_type or "").lower()
    if "mpegurl" in kind:
        return True
    return ".m3u8" in str(url or "").lower()


def cinema_looks_manifest(data: Any) -> bool:
    """Сниф начала ответа: HLS-манифест всегда начинается с ``#EXTM3U``."""
    if cinema_proxy is not None:
        return cinema_proxy.looks_like_manifest(data)
    try:
        raw = bytes(data or b"")
    except (TypeError, ValueError):
        return False
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.lstrip().startswith(b"#EXTM3U")


# --------------------------------------------------------------------------- #
#  Конфигурация (последний код комнаты, громкость)
# --------------------------------------------------------------------------- #
_DEFAULT_CONFIG: Dict[str, Any] = {
    "last_code": "",
    "last_name": "",
    "port": DEFAULT_PORT,
    "volume": 100,
    "room_password": "",
    # Аватарка участника: -1 — «Авто» (сервер выберет случайную), 0..7 — своя.
    "avatar_index": -1,
    "wireguard_exe": "",
    "stun_servers": [],
    # Экономия ресурсов во время игры: включается автоматически, когда на
    # переднем плане запущена игра (см. detect_game_mode). Списки имён
    # процессов расширяются в config.json — пересборка не нужна.
    "perf_auto": True,
    "perf_games": [],
    "perf_ignore": [],
    # Приглашения по почте: схему и шифрование пароля приложения ведёт
    # email_invite.py, здесь только место хранения в config.json.
    "email": {},
    # Онлайн-каталог «Кинозала»: зеркала и токены источников (Rutube, VK, HDVB).
    # Пустой словарь — значения по умолчанию из cinema_aggregator, а переопределять
    # можно без выпуска новой версии: {"hdvb_host": "...", "vk_enabled": true}.
    "cinema_catalog": {},
}

_config_lock = threading.Lock()


def normalize_last_code(value: Any) -> str:
    """Код комнаты из настроек: ровно 15 символов Base62, иначе пустая строка."""
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    if not ROOM_CODE_RE.fullmatch(candidate):
        return ""
    return candidate


def load_config() -> Dict[str, Any]:
    config = dict(_DEFAULT_CONFIG)
    try:
        with _config_lock:
            raw = CONFIG_FILE.read_text(encoding="utf-8")
        saved = json.loads(raw)
        if isinstance(saved, dict):
            config.update({k: v for k, v in saved.items() if k in _DEFAULT_CONFIG})
    except (OSError, ValueError):
        pass
    config["last_code"] = normalize_last_code(config.get("last_code"))
    return config


def save_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    config = load_config()
    for key in _DEFAULT_CONFIG:
        if key in updates:
            config[key] = updates[key]
    try:
        with _config_lock:
            CONFIG_FILE.write_text(
                json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    except OSError as exc:
        log(f"Не удалось сохранить конфигурацию: {exc}")
    return config


# --------------------------------------------------------------------------- #
#  Избранное онлайн-каталога «Кинозал»
# --------------------------------------------------------------------------- #
# Список сохранённых фильмов лежит рядом с настройками (config.json) и
# переживает перезапуск приложения. Поля карточки проверяются по белому
# списку: клиент присылает только то, что нужно, чтобы показать фильм снова.
CINEMA_FAVORITES_FILE = data_dir() / "cinema-favorites.json"
CINEMA_FAVORITES_LIMIT = 200
_CINEMA_FAVORITE_TEXT_FIELDS = (
    ("title", 200),
    ("year", 16),
    ("genre", 120),
    ("rating", 16),
    ("poster", 400),
    ("kind", 16),
    ("link", 400),
    ("overview", 600),
    ("voice", 80),
    ("note", 120),
)
_cinema_favorites_lock = threading.Lock()


def _clean_cinema_favorite(item: Any) -> Optional[Dict[str, Any]]:
    """Карточка избранного: источник и id обязательны, остальное — подписи."""
    if not isinstance(item, dict):
        return None
    source = str(item.get("source") or "").strip().lower()[:16]
    item_id = str(item.get("id") or "").strip()[:200]
    if not source or not item_id:
        return None
    row: Dict[str, Any] = {"source": source, "id": item_id}
    for field, limit in _CINEMA_FAVORITE_TEXT_FIELDS:
        value = item.get(field)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            row[field] = text[:limit]
    for field in ("duration", "published_ts", "views"):
        try:
            number = int(item.get(field) or 0)
        except (TypeError, ValueError):
            number = 0
        if number > 0:
            row[field] = number
    try:
        added = int(item.get("added") or 0)
    except (TypeError, ValueError):
        added = 0
    row["added"] = added if added > 0 else int(time.time() * 1000)
    return row


def load_cinema_favorites() -> List[Dict[str, Any]]:
    """Избранные фильмы с диска: битый файл читается как пустой список."""
    try:
        with _cinema_favorites_lock:
            raw = CINEMA_FAVORITES_FILE.read_text(encoding="utf-8")
        saved = json.loads(raw)
    except (OSError, ValueError):
        return []
    rows = saved.get("items") if isinstance(saved, dict) else saved
    out: List[Dict[str, Any]] = []
    for item in rows if isinstance(rows, list) else []:
        row = _clean_cinema_favorite(item)
        if row is None:
            continue
        if any(
            other["source"] == row["source"] and other["id"] == row["id"]
            for other in out
        ):
            continue
        out.append(row)
        if len(out) >= CINEMA_FAVORITES_LIMIT:
            break
    return out


def save_cinema_favorites(rows: Any) -> List[Dict[str, Any]]:
    """Сохранение избранного: чистка полей, без дублей, не длиннее лимита."""
    clean: List[Dict[str, Any]] = []
    for item in rows if isinstance(rows, list) else []:
        row = _clean_cinema_favorite(item)
        if row is None:
            continue
        if any(
            other["source"] == row["source"] and other["id"] == row["id"]
            for other in clean
        ):
            continue
        clean.append(row)
        if len(clean) >= CINEMA_FAVORITES_LIMIT:
            break
    try:
        with _cinema_favorites_lock:
            CINEMA_FAVORITES_FILE.write_text(
                json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    except OSError as exc:
        log(f"Не удалось сохранить избранное кинозала: {exc}")
    return clean


# --------------------------------------------------------------------------- #
#  Статика: сжатие и заголовки кэширования
# --------------------------------------------------------------------------- #
# app.js весит около 570 КБ, hls.js — 415 КБ, styles.css — почти 200 КБ, и всё
# это уходит в WebView2 при каждом запуске. Текстовые файлы статики сжимаются
# один раз на процесс: готовый gzip держим в памяти (в сумме ~300 КБ) и отдаём
# с Content-Encoding, а браузеру разрешаем держать копию у себя.
STATIC_GZIP_MIN_BYTES = 1024
STATIC_GZIP_LEVEL = 6
_STATIC_GZIP_TYPES = (
    "text/",
    "application/javascript",
    "application/json",
    "application/manifest+json",
    "application/xml",
    "image/svg+xml",
)
_static_gzip_cache: Dict[str, Tuple[float, int, str, bytes]] = {}
_static_gzip_lock = threading.Lock()


def static_cache_control(path: str) -> str:
    """Заголовок кэша для файла статики: вендоры неизменны, остальное — сутки."""
    if "/vendor/" in path:
        return "public, max-age=31536000, immutable"
    return "public, max-age=86400"


def static_gzip_payload(path: str) -> Optional[Tuple[str, bytes]]:
    """Готовый gzip файла статики: ``(media_type, bytes)`` или ``None``.

    Сжимаются только текстовые файлы (JS/CSS/HTML/SVG/JSON): видео, картинки и
    rnnoise.wasm в gzip не нуждаются. Результат кэшируется по mtime и размеру,
    поэтому повторные запросы не читают файл с диска.
    """
    rel = path[len("/static/"):]
    if not rel:
        return None
    try:
        base = STATIC_DIR.resolve()
        target = (STATIC_DIR / rel).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return None
    if not target.is_file():
        return None
    media_type, _encoding = mimetypes.guess_type(target.name)
    media_type = media_type or "application/octet-stream"
    if not any(media_type.startswith(prefix) for prefix in _STATIC_GZIP_TYPES):
        return None
    try:
        info = target.stat()
    except OSError:
        return None
    if info.st_size < STATIC_GZIP_MIN_BYTES:
        return None
    key = str(target)
    with _static_gzip_lock:
        cached = _static_gzip_cache.get(key)
        if cached and cached[0] == info.st_mtime and cached[1] == info.st_size:
            return cached[2], cached[3]
    try:
        raw = target.read_bytes()
    except OSError:
        return None
    try:
        packed = gzip.compress(raw, compresslevel=STATIC_GZIP_LEVEL)
    except (OSError, ValueError):
        return None
    # Сжатие может и увеличить файл (мелкий JS) — тогда отдаём как есть.
    if len(packed) >= len(raw):
        return None
    with _static_gzip_lock:
        _static_gzip_cache[key] = (info.st_mtime, info.st_size, media_type, packed)
    return media_type, packed


# --------------------------------------------------------------------------- #
#  STUN: пул серверов (пользовательский список + базовый пул)
# --------------------------------------------------------------------------- #
def normalize_stun_list(values: Any, limit: int = MAX_STUN_SERVERS) -> List[str]:
    """Нормализует список STUN-серверов: ``stun:host:port`` без дубликатов."""
    result: List[str] = []
    if not isinstance(values, (list, tuple)):
        return result
    for raw in values:
        if not isinstance(raw, str):
            continue
        if stun_server is not None:
            normalized = stun_server.normalize_stun_url(raw)
        else:
            text = raw.strip().lower()
            if not text:
                continue
            if not text.startswith("stun:"):
                text = "stun:" + text.lstrip("/:")
            normalized = text if STUN_FALLBACK_RE.match(text) else ""
        if not normalized or normalized in result:
            continue
        result.append(normalized)
        if len(result) >= limit:
            break
    return result


def default_stun_servers() -> List[str]:
    """Базовый пул STUN-серверов (сброс настроек)."""
    return list(DEFAULT_STUN_SERVERS)


def active_stun_servers() -> List[str]:
    """Активный список: сохранённый пользователем или базовый пул."""
    saved = normalize_stun_list(load_config().get("stun_servers"))
    return saved or default_stun_servers()


def save_stun_servers(values: Any) -> List[str]:
    """Сохраняет пользовательский список STUN-серверов в config.json."""
    normalized = normalize_stun_list(values)
    save_config({"stun_servers": normalized})
    log(
        "STUN: список сохранён (%d серверов%s)"
        % (len(normalized), "" if normalized else ", используется базовый пул")
    )
    return normalized


def probe_external_ports(
    external_ip: str,
    ports: Sequence[int],
    timeout: float = EXTERNAL_PROBE_TIMEOUT,
) -> Dict[str, Any]:
    """Проверяет, реально ли пакеты снаружи доходят до портов комнаты.

    Соединение идёт через собственный роутер (NAT Loopback): если правило
    проброса живо, порт отвечает. ``refused`` — роутер отказывает: типичная
    картина «таблица UPnP зависла», после которой друг не может войти по
    ссылке. ``silent`` — тишина до таймаута: так же ведут себя роутеры без
    NAT Loopback, поэтому интерфейс честно пишет оба варианта и советует
    проверить ссылку с телефона по мобильному интернету.

    Порты проверяются параллельно: общий бюджет — ``timeout`` секунд.
    """
    target = str(external_ip or "").strip()
    info: Dict[str, Any] = {
        "ok": False,
        "reachable": False,
        "refused": False,
        "silent": False,
        "reason": "",
        "ip": target,
        "ports": [],
        "port": 0,
        "elapsed": 0.0,
        "error": "",
    }
    candidates: List[int] = []
    for value in ports or []:
        try:
            port = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < port < 65536 and port not in candidates:
            candidates.append(port)
    if not target or not candidates:
        info["error"] = "нет внешнего адреса или портов для проверки"
        return info

    budget = max(0.3, float(timeout))
    started = time.monotonic()
    outcomes: Dict[int, str] = {}

    def attempt(port: int) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(budget)
        try:
            sock.connect((target, port))
            outcomes[port] = "ok"
        except socket.timeout:
            outcomes[port] = "silent"
        except ConnectionRefusedError:
            outcomes[port] = "refused"
        except OSError as exc:
            # Windows: 10061 «соединение отвергнуто», Linux: ECONNREFUSED.
            refused = getattr(exc, "errno", None) in (10061, 111)
            outcomes[port] = "refused" if refused else "silent"
        finally:
            try:
                sock.close()
            except OSError:
                pass

    workers: List[threading.Thread] = []
    for port in candidates:
        worker = threading.Thread(
            target=attempt, args=(port,), name="GarnyDS-Probe", daemon=True
        )
        worker.start()
        workers.append(worker)
    deadline = started + budget + 0.3
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))

    info["elapsed"] = round(time.monotonic() - started, 2)
    info["ports"] = candidates
    reached = [port for port in candidates if outcomes.get(port) == "ok"]
    denied = [port for port in candidates if outcomes.get(port) == "refused"]
    quiet = [port for port in candidates if outcomes.get(port) == "silent"]
    info["reachable"] = bool(reached)
    info["ok"] = bool(reached)
    info["refused"] = bool(denied) and not reached
    info["silent"] = bool(quiet) and not reached
    if reached:
        info["port"] = reached[0]
    elif denied:
        info["port"] = denied[0]
    elif quiet:
        info["port"] = quiet[0]
    if not reached:
        info["reason"] = "refused" if denied else "silent"
    return info


def compose_ip_status(
    upnp_state: Optional[Dict[str, Any]],
    stun_state: Optional[Dict[str, Any]],
    mapped: bool = False,
    attempted: bool = True,
    external_probe: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Каскад «Белый/Серый IP»: роутер (UPnP) → пул STUN → «не определён».

    ``mapped`` — порт комнаты уже открыт на роутере, ``attempted`` — проброс
    вообще пытались выполнить. Если комната ещё не создавалась, проброса не
    было и пугать пользователя советом «перезагрузите роутер» не нужно.
    """
    upnp_info = dict(upnp_state or {})
    stun_info = dict(stun_state or {})
    external = str(upnp_info.get("externalIp") or "").strip()
    ip = ""
    kind = ""
    source = "none"
    message = IP_STATUS_UNKNOWN

    if external:
        ip = external
        kind = "white" if _status_is_public(external) else "grey"
        source = "upnp"
    else:
        stun_ip = str(stun_info.get("ip") or "").strip() if stun_info.get("ok") else ""
        if stun_ip:
            ip = stun_ip
            kind = "white" if _status_is_public(stun_ip) else "grey"
            source = "stun"

    # Снимок внешней проверки: когда она не выполнялась, поле "ok"
    # отсутствует и статус считается по данным роутера/STUN.
    probe = dict(external_probe or {})
    probed = "ok" in probe
    router_stuck = False
    if kind == "white":
        if source == "upnp":
            if mapped:
                if probed and not probe.get("ok"):
                    router_stuck = True
                else:
                    message = (
                        "Белый IP: %s (подтверждено роутером, вход по ссылке "
                        "доступен)" % ip
                    )
            elif not attempted:
                # Комната ещё не создана: порт открывается вместе с ней, это норма.
                message = (
                    "Белый IP: %s (роутер виден). Порт откроется при создании "
                    "комнаты — вход по ссылке заработает сразу после этого" % ip
                )
            else:
                # Роутер отвечает, но правило не создалось: таблица проброса
                # зависла — лечится только перезагрузкой роутера.
                router_stuck = True
        elif mapped and probed and not probe.get("ok"):
            # STUN видит белый адрес, а порты снаружи не отвечают: правила
            # на роутере есть, но не работают.
            router_stuck = True
        else:
            message = ("Белый IP: %s (подтверждено STUN, вход по ссылке доступен)" % ip)
        if router_stuck:
            kind = "router-reboot"
            message = (
                "Белый IP (%s) доступен, но порты на роутере зависли или "
                "переполнены — перезагрузите роутер (выключите из розетки на "
                "10–15 секунд)" % ip
            )
    elif kind == "grey":
        if source == "upnp":
            message = (
                "Серый IP (%s) — вход по ссылке из браузера недоступен, "
                "используйте Виртуальную LAN" % ip
            )
        else:
            message = (
                "Серый IP (%s) — STUN видит адрес провайдера (CGNAT), "
                "используйте Виртуальную LAN" % ip
            )

    return {
        "ok": bool(ip),
        "ip": ip,
        "kind": kind,
        "source": source,
        "mapped": bool(mapped),
        "attempted": bool(attempted),
        "routerStuck": bool(router_stuck),
        "externalProbe": probe,
        "message": message,
        "upnp": {
            "upnp": bool(upnp_info.get("upnp")),
            "gateway": upnp_info.get("gateway") or "",
            "gatewayName": upnp_info.get("gatewayName") or "",
            "localIp": upnp_info.get("localIp") or "",
            "error": upnp_info.get("error") or "",
            "elapsed": upnp_info.get("elapsed") or 0.0,
        },
        "stun": {
            "ok": bool(stun_info.get("ok")),
            "server": stun_info.get("server") or "",
            "attempted": int(stun_info.get("attempted") or 0),
            "answered": int(stun_info.get("answered") or 0),
            "elapsed": stun_info.get("elapsed") or 0.0,
            "error": stun_info.get("error") or "",
        },
        "checked": time.time(),
    }


def _status_is_public(ip: str) -> bool:
    """Публичный ли IPv4 (``ipaddress.is_global`` + исключение CGNAT)."""
    if stun_server is not None:
        return bool(stun_server.is_public_ipv4(ip))
    if upnp_helper is not None:
        return bool(upnp_helper.is_public_ipv4(ip))
    return False


# --------------------------------------------------------------------------- #
#  Поиск локальных IPv4-адресов
# --------------------------------------------------------------------------- #
_IPV4_RE = re.compile(r"\b((?:\d{1,3}\.){3}\d{1,3})\b")


def _valid_ipv4(value: str) -> bool:
    parts = value.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part.isdigit():
            return False
        number = int(part)
        if number < 0 or number > 255:
            return False
    return True


def _is_usable(ip: str) -> bool:
    return (
        _valid_ipv4(ip)
        and not ip.startswith("127.")
        and not ip.startswith("169.254.")
        and not ip.startswith("0.")
        and ip != "255.255.255.255"
    )


def _psutil_ips() -> List[str]:
    try:
        import psutil  # noqa: WPS433 (мягкая зависимость)
    except Exception:
        return []
    result: List[str] = []
    try:
        for _name, addresses in psutil.net_if_addrs().items():
            for address in addresses:
                if address.family == socket.AF_INET and address.address:
                    result.append(address.address)
    except Exception:
        return []
    return result


def _ipconfig_ips() -> List[str]:
    if os.name != "nt":
        return []
    result: List[str] = []
    try:
        completed = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = completed.stdout or b""
    text = ""
    for encoding in ("oem", "cp866", "cp1251", "utf-8"):
        try:
            text = raw.decode(encoding)
            break
        except (LookupError, UnicodeDecodeError):
            continue
    if not text:
        text = raw.decode("utf-8", errors="ignore")
    for line in text.splitlines():
        if "IPv4" not in line and "IP-" not in line:
            continue
        if "маска" in line.lower() or "mask" in line.lower():
            continue
        if ":" not in line:
            continue
        tail = line.split(":", 1)[1]
        for candidate in _IPV4_RE.findall(tail):
            result.append(candidate)
    return result


def _is_tunnel_ip(ip: str) -> bool:
    """True для подменных адресов TUN-клиентов VPN (Happ, Xray, sing-box).

    Такие адреса выдаёт виртуальный адаптер (198.18.0.0/15): снаружи они
    недоступны, поэтому не годятся ни для приглашения, ни для UPnP-правила.
    """

    return str(ip or "").strip().startswith(("198.18.", "198.19."))


def _socket_ips() -> List[str]:
    result: List[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            result.append(info[4][0])
        for ip in socket.gethostbyname_ex(hostname)[2]:
            result.append(ip)
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.settimeout(0.3)
            probe.connect(("8.8.8.8", 80))
            address = probe.getsockname()[0]
            # При включённом TUN-VPN probe отдаёт подменный адрес 198.18/15 —
            # в список он не попадает.
            if not _is_tunnel_ip(address):
                result.append(address)
        finally:
            probe.close()
    except OSError:
        pass
    return result


def _ip_priority(ip: str) -> int:
    """Порядок адресов в списке: виртуальные сети, затем домашние.

    Подменные адреса TUN-клиентов (198.18/15) и link-local уходят в конец
    списка: ни приглашение, ни файлы по ним не работают, но из списка они
    не удаляются, чтобы не ломать уже выданные ссылки и CORS/проверки хоста.
    """

    if ip.startswith(("198.18.", "198.19.")):
        return 90
    if ip.startswith("169.254."):
        return 95
    if ip.startswith("26."):
        return 0
    if ip.startswith("192.168."):
        return 1
    if ip.startswith("10."):
        return 2
    if ip.startswith("172."):
        try:
            second = int(ip.split(".")[1])
        except (IndexError, ValueError):
            return 6
        return 3 if 16 <= second <= 31 else 6
    if ip.startswith("25."):
        return 4  # виртуальная сеть
    return 5


def collect_ipv4_addresses() -> List[str]:
    candidates: List[str] = []
    candidates.extend(_psutil_ips())
    candidates.extend(_ipconfig_ips())
    candidates.extend(_socket_ips())

    seen = set()
    unique: List[str] = []
    for ip in candidates:
        if not _is_usable(ip) or ip in seen:
            continue
        seen.add(ip)
        unique.append(ip)
    unique.sort(key=lambda value: (_ip_priority(value), value))
    return unique


def primary_ipv4_address(addresses: Optional[Sequence[str]] = None) -> str:
    """Адрес для приглашения и файлов: виртуальная сеть или физический LAN."""

    ips = collect_ipv4_addresses() if addresses is None else list(addresses)
    for ip in ips:
        if not _is_tunnel_ip(ip):
            return ip
    return ""


def tunnel_ipv4_addresses(addresses: Optional[Sequence[str]] = None) -> List[str]:
    """Адреса TUN-клиентов VPN (198.18/15): только для предупреждения в UI."""

    ips = collect_ipv4_addresses() if addresses is None else list(addresses)
    return [ip for ip in ips if _is_tunnel_ip(ip)]


def describe_ip(ip: str) -> str:
    """Подпись адреса для списка «Адрес для подключения».

    Без привязки к бренду: адреса виртуальных сетей и туннелей (26/8, 25/8,
    10.147.x, 10.242.x, CGNAT 100.64/10) — «виртуальная сеть», домашние
    подсети (192.168/16, 10/8, 172.16/12) — «Локальная сеть».
    """

    if ip.startswith(("198.18.", "198.19.")):
        return "туннель (недоступен снаружи)"
    if ip.startswith(("26.", "25.", "100.64.", "10.147.", "10.242.")):
        return "виртуальная сеть"
    if ip.startswith("192.168.") or ip.startswith("10.") or ip.startswith("172."):
        return "Локальная сеть"
    return "Сеть"


# --------------------------------------------------------------------------- #
#  IPv6: глобальный адрес ПК и параллельный (Dual-Stack) доступ
# --------------------------------------------------------------------------- #
# Адреса этих интерфейсов не годятся для приглашения: туннели VPN (Happ,
# WireGuard, Wintun) и служебные адаптеры. Сравнение — по подстроке имени,
# как его отдаёт psutil (например «Happ-Tunnel», «WireGuard Tunnel»).
IPV6_SKIP_INTERFACE_MARKERS = (
    "happ",
    "wireguard",
    "wintun",
    "tailscale",
    "zerotier",
    "openvpn",
    "tap-",
    "tun",
    "vpn",
    "teredo",
    "isatap",
    "6to4",
    "loopback",
)


def _ipv6_supported() -> bool:
    """Есть ли в системе рабочий IPv6: пробный сокет AF_INET6, без сети."""
    if not getattr(socket, "has_ipv6", False):
        return False
    probe = None
    try:
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        probe.bind(("::", 0))
        return True
    except (OSError, AttributeError):
        return False
    finally:
        if probe is not None:
            try:
                probe.close()
            except OSError:
                pass


def normalize_ipv6(value: str) -> Optional[str]:
    """IPv6-адрес без скобок и scope-id (``%12``) либо ``None``."""
    text = str(value or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    text = text.split("%", 1)[0].strip()
    if not text or ":" not in text:
        return None
    try:
        return str(ipaddress.IPv6Address(text))
    except ValueError:
        return None


def _valid_ipv6(value: str) -> bool:
    return normalize_ipv6(value) is not None


def _is_global_ipv6(value: str) -> bool:
    """Годится ли адрес для приглашения снаружи (не link-local и не ULA)."""
    address = normalize_ipv6(value)
    if not address:
        return False
    parsed = ipaddress.IPv6Address(address)
    if parsed.is_link_local or parsed.is_loopback or parsed.is_multicast:
        return False
    if parsed.is_private or parsed.is_reserved or parsed.is_unspecified:
        return False
    return bool(parsed.is_global)


def _skip_ipv6_interface(name: str) -> bool:
    lowered = str(name or "").lower()
    return any(marker in lowered for marker in IPV6_SKIP_INTERFACE_MARKERS)


def _psutil_ipv6_pairs() -> List[tuple]:
    """Пары (имя интерфейса, IPv6-адрес) из psutil; без psutil — пусто."""
    try:
        import psutil  # noqa: WPS433 (мягкая зависимость)
    except Exception:
        return []
    pairs: List[tuple] = []
    try:
        for name, addresses in psutil.net_if_addrs().items():
            for address in addresses:
                if address.family != socket.AF_INET6 or not address.address:
                    continue
                pairs.append((str(name or ""), str(address.address)))
    except Exception:
        return []
    return pairs


def _socket_ipv6_addresses() -> List[str]:
    """Запасной источник: адреса из getaddrinfo по имени компьютера."""
    result: List[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET6, socket.SOCK_STREAM):
            result.append(info[4][0])
    except OSError:
        pass
    return result


def collect_ipv6_addresses() -> List[str]:
    """Глобальные IPv6-адреса ПК: без link-local, ULA и интерфейсов VPN."""
    seen = set()
    unique: List[str] = []
    for name, raw in _psutil_ipv6_pairs():
        if _skip_ipv6_interface(name):
            continue
        address = normalize_ipv6(raw)
        if not address or address in seen or not _is_global_ipv6(address):
            continue
        seen.add(address)
        unique.append(address)
    if not unique:
        for raw in _socket_ipv6_addresses():
            address = normalize_ipv6(raw)
            if not address or address in seen or not _is_global_ipv6(address):
                continue
            seen.add(address)
            unique.append(address)
    return unique


_ipv6_cache_lock = threading.Lock()
_ipv6_cache: Dict[str, Any] = {"stamp": 0.0, "address": ""}
IPV6_CACHE_TTL = 10.0


def global_ipv6_address(refresh: bool = False) -> str:
    """Глобальный IPv6-адрес ПК (первый найденный) или пустая строка.

    Результат кэшируется на 10 секунд: ``psutil`` опрашивает все адаптеры,
    а адрес запрашивается из сертификата, /api/network и ссылок приглашения.
    """
    now = time.monotonic()
    if not refresh:
        with _ipv6_cache_lock:
            stamp = float(_ipv6_cache.get("stamp") or 0.0)
            if stamp and now - stamp < IPV6_CACHE_TTL:
                return str(_ipv6_cache.get("address") or "")
    address = ""
    if _ipv6_supported():
        found = collect_ipv6_addresses()
        address = found[0] if found else ""
    with _ipv6_cache_lock:
        _ipv6_cache["stamp"] = now
        _ipv6_cache["address"] = address
    return address


def host_for_url(host: str) -> str:
    """Хост для ссылки: IPv6 — в квадратных скобках, IPv4 — как есть."""
    text = str(host or "").strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        return text
    address = normalize_ipv6(text)
    return "[%s]" % address if address else text


def address_link(host: str, port: int, path: str = "/") -> str:
    """HTTPS-ссылка на адрес комнаты (IPv6 всегда в квадратных скобках)."""
    name = host_for_url(host)
    if not name:
        return ""
    try:
        number = int(port)
    except (TypeError, ValueError):
        return ""
    if not 1 <= number <= 65535:
        return ""
    return "https://%s:%d%s" % (name, number, path)


def split_host_port(value: str) -> tuple:
    """Разбирает ``host[:port]``, включая ``[IPv6]:port``.

    Возвращает ``(host, port)``; ``port`` равен 0, если он не указан, а у
    «голого» IPv6 без скобок порт не отделяется.
    """
    text = str(value or "").strip()
    if not text:
        return "", 0
    if text.startswith("["):
        end = text.find("]")
        if end <= 0:
            return "", 0
        host = text[1:end]
        tail = text[end + 1:].lstrip(":")
        return host.strip(), int(tail) if tail.strip().isdigit() else 0
    if text.count(":") > 1:
        return normalize_ipv6(text) or "", 0
    host, _, tail = text.partition(":")
    return host.strip(), int(tail) if tail.strip().isdigit() else 0


def ipv6_public_link(port: int, path: str = "/") -> str:
    """Ссылка по глобальному IPv6 (пустая строка, если адреса нет)."""
    address = global_ipv6_address()
    return address_link(address, port, path) if address else ""


def ipv6_payload(port: int) -> Dict[str, Any]:
    """Сведения об IPv6 для интерфейса: адрес, ссылка и доступность.

    Адрес и ссылка отдаются только когда IPv6-слушатель этого порта реально
    поднят (``ipv6_listener_running``): при занятом порте, в APK (там поднят
    только IPv4) и без поддержки IPv6 в системе ссылка была бы нерабочей,
    а интерфейс предлагал бы её как основной канал приглашения.
    Список найденных адресов остаётся в ``addresses`` для диагностики.
    """
    addresses = collect_ipv6_addresses()
    first = addresses[0] if addresses else ""
    listening = bool(first) and ipv6_listener_running(port)
    address = first if listening else ""
    error = ipv6_listen_error(port)
    if not address and not error:
        if IS_ANDROID:
            error = "в APK IPv6-слушатель не поднимается"
        elif not _ipv6_supported():
            error = "IPv6 не поддерживается системой"
        elif not addresses:
            error = "нет глобального IPv6-адреса"
        else:
            error = "IPv6-слушатель не запущен"
    return {
        "available": bool(address),
        "supported": _ipv6_supported(),
        "address": address,
        "addresses": addresses,
        "listening": listening,
        "listenError": error,
        "url": address_link(address, port),
    }


# --------------------------------------------------------------------------- #
#  UPnP: автопроброс портов комнаты на роутере
# --------------------------------------------------------------------------- #
class UpnpController:
    """Пробрасывает порты комнаты (сигналинг + файлы) через UPnP.

    Работает в фоновом потоке запроса: при «Создать комнату» интерфейс
    вызывает ``POST /api/upnp/open``, а при завершении звонка или выходе
    приложения все правила удаляются с роутера (DeletePortMapping).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._action_lock = threading.Lock()
        self._mapper = None
        if upnp_helper is not None:
            self._mapper = upnp_helper.PortMapper()
        self._host_port = DEFAULT_PORT
        self._share_port = 0
        self._stun_port = 0

    def configure(self, host_port: int, share_port: int = 0, stun_port: int = 0) -> None:
        with self._lock:
            self._host_port = int(host_port or DEFAULT_PORT)
            self._share_port = int(share_port or 0)
            self._stun_port = int(stun_port or 0)

    @property
    def ports(self) -> List[int]:
        with self._lock:
            ports = [self._host_port]
            if self._share_port:
                ports.append(self._share_port)
        return [port for port in dict.fromkeys(ports) if 0 < port < 65536]

    @property
    def udp_ports(self) -> List[int]:
        """UDP-порт встроенного STUN-сервера (пробрасывается вместе с TCP)."""
        with self._lock:
            port = self._stun_port
        return [port] if 0 < port < 65536 else []

    @property
    def probe_ports(self) -> List[int]:
        """Внешние TCP-порты комнаты: снаружи проверяются именно они.

        Если порт сервера на роутере занят чужим правилом, UPnP открывает
        резервный внешний порт — проверять надо его, а не порт сервера.
        """
        if self._mapper is None:
            return []
        try:
            state = self._mapper.status()
        except Exception:  # noqa: BLE001
            return []
        ports: List[int] = []
        for item in state.get("ports") or []:
            if str(item.get("protocol") or "TCP").upper() != "TCP":
                continue
            try:
                port = int(item.get("port") or 0)
            except (TypeError, ValueError):
                continue
            if 0 < port < 65536 and port not in ports:
                ports.append(port)
        return ports

    def _failed(self, message: str, error: str = "") -> Dict[str, Any]:
        return {
            "tried": True,
            "ok": False,
            "upnp": False,
            "active": False,
            "whiteIp": False,
            "cgNat": False,
            "kind": "",
            "method": "",
            "publicIp": "",
            "externalIp": "",
            "gateway": "",
            "gatewayName": "",
            "gatewayService": "",
            "gateways": [],
            "localIp": "",
            "ports": [],
            "stunPort": 0,
            "roomPort": 0,
            "roomMapped": False,
            "roomExternalPort": 0,
            "description": APP_NAME,
            "message": message,
            "error": error or UPNP_IMPORT_ERROR,
            "checked": time.time(),
        }

    def open(self) -> Dict[str, Any]:
        """Открывает порты комнаты на роутере (блокирующий вызов)."""
        if self._mapper is None:
            return self._failed(
                "Автопроброс недоступен: модуль UPnP не загружен — используйте любую "
                "программу для виртуальной локальной сети (или встроенный режим "
                "Виртуальная LAN)"
            )
        ports = self.ports
        with self._action_lock:
            try:
                result = self._mapper.open_ports(
                    ports,
                    collect_ipv4_addresses(),
                    "%s room" % APP_NAME,
                    udp_ports=self.udp_ports,
                )
            except Exception as exc:  # noqa: BLE001
                log(f"UPnP: ошибка проброса портов {ports}: {exc}")
                return self._failed(
                    "Автопроброс недоступен (ошибка UPnP) — используйте любую программу "
                    "для виртуальной локальной сети (или встроенный режим Виртуальная LAN)",
                    str(exc),
                )
        log(
            "UPnP: порты %s, ok=%s, method=%s, whiteIp=%s, external=%s, public=%s, "
            "message=%s, error=%s"
            % (
                ports,
                result.get("ok"),
                result.get("method") or "-",
                result.get("whiteIp"),
                result.get("externalIp") or "-",
                result.get("publicIp") or "-",
                result.get("message") or "-",
                result.get("error") or "-",
            )
        )
        # Внутренние порты сервера: по ним интерфейс понимает, что ссылка
        # указывает на этот же сервер (внешний порт может отличаться).
        result["hostPort"] = ports[0] if ports else 0
        result["sharePort"] = ports[1] if len(ports) > 1 else 0
        return result

    def close(self) -> Dict[str, Any]:
        """Удаляет все созданные UPnP-правила (вызывается при выходе)."""
        if self._mapper is None:
            return {"ok": True, "removed": 0, "failed": 0, "ports": []}
        with self._action_lock:
            try:
                result = self._mapper.close()
            except Exception as exc:  # noqa: BLE001
                log(f"UPnP: не удалось закрыть порты: {exc}")
                return {
                    "ok": False,
                    "removed": 0,
                    "failed": 0,
                    "ports": [],
                    "error": str(exc),
                }
        if result.get("removed"):
            log("UPnP: правила удалены с роутера, порты %s" % (result.get("ports") or []))
        return result

    def close_udp(self) -> Dict[str, Any]:
        """Удаляет только UDP-правило встроенного STUN (закрытие комнаты)."""
        if self._mapper is None:
            return {"ok": True, "removed": 0, "failed": 0, "ports": []}
        with self._action_lock:
            try:
                result = self._mapper.close_protocol("UDP")
            except Exception as exc:  # noqa: BLE001
                log(f"UPnP: не удалось закрыть UDP-порт STUN: {exc}")
                return {
                    "ok": False,
                    "removed": 0,
                    "failed": 0,
                    "ports": [],
                    "error": str(exc),
                }
        if result.get("removed"):
            log("UPnP: UDP-правило STUN удалено с роутера")
        return result

    def status(self) -> Dict[str, Any]:
        if self._mapper is None:
            return self._failed(
                "Автопроброс недоступен: модуль UPnP не загружен — используйте любую "
                "программу для виртуальной локальной сети (или встроенный режим "
                "Виртуальная LAN)"
            )
        try:
            state = self._mapper.status()
        except Exception as exc:  # noqa: BLE001
            return self._failed("Автопроброс недоступен: состояние UPnP недоступно", str(exc))
        state["hostPort"] = self._host_port
        state["sharePort"] = self._share_port
        state["stunHostPort"] = self._stun_port
        return state

    def diagnose(self) -> Dict[str, Any]:
        """Диагностика автопроброса: шлюзы, WAN-адрес, таблица правил, NAT-PMP.

        Отчёт показывает, что именно мешает пробросу (UPnP выключен, ошибка
        501, CGNAT, занятый порт), и используется кнопкой «Диагностика» в
        интерфейсе и службой поддержки.
        """
        if self._mapper is None:
            report = self._failed(
                "Автопроброс недоступен: модуль UPnP не загружен — используйте любую "
                "программу для виртуальной локальной сети (или встроенный режим "
                "Виртуальная LAN)"
            )
            report["verdict"] = "Модуль автопроброса не загрузился: " + (
                UPNP_IMPORT_ERROR or "неизвестная ошибка"
            )
            report["advice"] = "Переустановите программу: файл upnp_helper.py повреждён."
            return report
        with self._action_lock:
            try:
                report = self._mapper.diagnose(collect_ipv4_addresses(), self.ports)
            except Exception as exc:  # noqa: BLE001
                log(f"UPnP: ошибка диагностики: {exc}")
                report = self._failed("Диагностика не удалась", str(exc))
                report["verdict"] = "Диагностика не удалась: %s" % exc
                return report
        log(
            "UPnP: диагностика ok=%s, шлюзов=%d, вердикт=%s"
            % (report.get("ok"), len(report.get("gateways") or []), report.get("verdict") or "-")
        )
        report["hostPort"] = self._host_port
        report["sharePort"] = self._share_port
        report["stunHostPort"] = self._stun_port
        return report


# --------------------------------------------------------------------------- #
#  Гарантированное закрытие UPnP-правил при любом выходе
# --------------------------------------------------------------------------- #
_upnp_lock = threading.Lock()
_active_upnp: Optional["UpnpController"] = None
_upnp_closed = False


def register_upnp(controller: "UpnpController") -> None:
    """Запоминает активный контроллер, чтобы закрыть его из любого места."""
    global _active_upnp, _upnp_closed
    with _upnp_lock:
        _active_upnp = controller
        _upnp_closed = False
    atexit.register(shutdown_upnp, "atexit")


def shutdown_upnp(reason: str = "") -> None:
    """DeletePortMapping для всех правил: окно, lifespan, atexit, выход.

    Идемпотентна: повторные вызовы (крестик + atexit + shutdown сервера)
    не делают сетевых запросов заново и не блокируют выход.
    """
    global _upnp_closed
    with _upnp_lock:
        controller = _active_upnp
        if controller is None or _upnp_closed:
            return
        _upnp_closed = True
    try:
        result = controller.close()
        log(
            "UPnP: закрытие портов (%s): removed=%s, failed=%s"
            % (reason or "выход", result.get("removed"), result.get("failed"))
        )
    except Exception as exc:  # noqa: BLE001
        log(f"UPnP: ошибка закрытия портов ({reason}): {exc}")


# --------------------------------------------------------------------------- #
#  Поиск свободного порта
# --------------------------------------------------------------------------- #
def find_free_port(preferred: int = DEFAULT_PORT, attempts: int = PORT_ATTEMPTS) -> int:
    for port in range(preferred, preferred + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port
    raise RuntimeError(
        f"Нет свободных портов в диапазоне {preferred}-{preferred + attempts - 1}"
    )


# --------------------------------------------------------------------------- #
#  Сигналинг: комнаты и WebSocket
# --------------------------------------------------------------------------- #
def clean_peer_name(raw: Optional[str]) -> str:
    """Приводит никнейм к безопасному виду (длина, пробелы, управляющие символы)."""
    if not raw:
        return DEFAULT_PEER_NAME
    text = "".join(ch for ch in str(raw) if ch.isprintable()).strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        return DEFAULT_PEER_NAME
    return text[:MAX_NAME_LENGTH]


def clean_password(raw: Optional[str]) -> str:
    """Пароль комнаты: без крайних пробелов, ограничение длины (пусто = без пароля)."""
    if raw is None:
        return ""
    text = "".join(ch for ch in str(raw) if ch.isprintable()).strip()
    return text[:MAX_ROOM_PASSWORD]


def clean_file_name(raw: Optional[str]) -> str:
    """Имя файла без путей и управляющих символов (используется в ссылках и UI)."""
    text = "".join(ch for ch in str(raw or "") if ch.isprintable())
    text = text.replace("/", "_").replace("\\", "_").replace(":", "_").strip()
    text = re.sub(r"\s+", " ", text)
    text = text.strip(". ")
    return text[:MAX_FILE_NAME] or "file"


# Сколько дорожек фильма хранить в памяти комнаты: в фильме их единицы.
CINEMA_TRACKS_MAX = 32


def clean_cinema_tracks(raw: Any, limit: int = CINEMA_TRACKS_MAX) -> List[Dict[str, Any]]:
    """Дорожки фильма из сообщения клиента: только известные поля и длина.

    Номер дорожки (``index``) сервер выдаёт сам по порядку: клиент не должен
    подсунуть ``-map 0:a:999`` или отрицательный номер в команду ffmpeg.
    """
    result: List[Dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return result
    for item in raw:
        if len(result) >= limit:
            break
        if not isinstance(item, dict):
            continue
        try:
            channels = int(item.get("channels") or 0)
        except (TypeError, ValueError):
            channels = 0
        result.append(
            {
                "index": len(result),
                "codec": str(item.get("codec") or "")[:24],
                "channels": max(0, min(8, channels)),
                "language": str(item.get("language") or "")[:16],
                "title": str(item.get("title") or "")[:80],
                "default": bool(item.get("default")),
                "supported": bool(item.get("supported", True)),
            }
        )
    return result


def clean_cinema_audio(raw: Any, tracks: Any = None) -> int:
    """Номер выбранной звуковой дорожки с проверкой по списку дорожек."""
    try:
        index = int(raw)
    except (TypeError, ValueError):
        return 0
    if index < 0:
        return 0
    if isinstance(tracks, (list, tuple)) and tracks:
        return index if index < len(tracks) else 0
    return index if index < CINEMA_TRACKS_MAX else 0


def human_size(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{int(size)} Б"


MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".ts": "video/mp2t",
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
}


def media_type_for(name: str, path: str = "") -> str:
    """MIME-тип для <video>/<audio> в «Кинозале» (по имени файла или ссылке)."""
    for candidate in (name, path):
        suffix = Path(str(candidate or "")).suffix.lower()
        if suffix in MEDIA_TYPES:
            return MEDIA_TYPES[suffix]
        if suffix:
            guessed = mimetypes.guess_type("file" + suffix)[0]
            if guessed and guessed.split("/", 1)[0] in {"video", "audio"}:
                return guessed
    return "application/octet-stream"



class LoginGuard:
    """Защита от подбора пароля: 3 неудачные попытки с IP -> бан 15 минут.

    Дополнительно хранит баны, выданные хостом («Забанить» в интерфейсе
    звонка). Методы потокобезопасны: их вызывают и HTTP-, и WS-обработчики.
    """

    def __init__(
        self, limit: int = LOGIN_FAIL_LIMIT, ban_seconds: int = LOGIN_BAN_SECONDS
    ) -> None:
        self._lock = threading.Lock()
        self._failures: Dict[str, List[float]] = {}
        self._bans: Dict[str, float] = {}
        self._limit = max(1, int(limit))
        self._ban_seconds = max(1, int(ban_seconds))

    @staticmethod
    def _norm(ip: Any) -> str:
        value = str(ip or "").strip()
        return value or "unknown"

    def is_loopback(self, ip: Any) -> bool:
        value = self._norm(ip)
        if value in {"127.0.0.1", "::1", "localhost"}:
            return True
        try:
            return ipaddress.ip_address(value).is_loopback
        except ValueError:
            return False

    def ban_left(self, ip: Any) -> int:
        """Сколько секунд осталось до конца блокировки (0 — не забанен)."""
        key = self._norm(ip)
        now = time.monotonic()
        with self._lock:
            until = self._bans.get(key, 0.0)
            if until <= now:
                self._bans.pop(key, None)
                return 0
            return int(round(until - now))

    def register_failure(self, ip: Any) -> int:
        """Считает неудачный пароль; возвращает срок бана в секундах (0 — нет)."""
        key = self._norm(ip)
        if self.is_loopback(key):
            return 0
        now = time.monotonic()
        with self._lock:
            stamps = [
                stamp
                for stamp in self._failures.get(key, [])
                if now - stamp <= LOGIN_FAIL_WINDOW
            ]
            stamps.append(now)
            if len(stamps) >= self._limit:
                self._failures.pop(key, None)
                self._bans[key] = now + self._ban_seconds
                return self._ban_seconds
            self._failures[key] = stamps
        return 0

    def register_success(self, ip: Any) -> None:
        key = self._norm(ip)
        with self._lock:
            self._failures.pop(key, None)

    def ban(self, ip: Any, seconds: int = HOST_BAN_SECONDS) -> int:
        """Бан по IP от хоста комнаты (loopback банить нельзя)."""
        key = self._norm(ip)
        if not key or key == "unknown" or self.is_loopback(key):
            return 0
        with self._lock:
            self._failures.pop(key, None)
            self._bans[key] = time.monotonic() + max(1, int(seconds))
        return int(seconds)

    def unban(self, ip: Any) -> None:
        key = self._norm(ip)
        with self._lock:
            self._bans.pop(key, None)
            self._failures.pop(key, None)

    def status(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            active = {
                ip: int(round(until - now))
                for ip, until in self._bans.items()
                if until > now
            }
        return {"banned": active, "count": len(active)}


class Room:
    """Одна комната = один локальный сервер (WebRTC Mesh, до 8 участников)."""

    def __init__(self) -> None:
        self._peers: Dict[str, WebSocket] = {}
        self._names: Dict[str, str] = {}
        # Аватарки участников: id -> номер 0..7 (выдаётся при подключении).
        self._avatars: Dict[str, int] = {}
        self._ips: Dict[str, str] = {}
        self._lan_ips: Dict[str, str] = {}
        # Локальные адреса участника (из сообщения hello): по ним сервер
        # комнаты забирает его файлы, когда публичный IP пришёл через NAT
        # хоста и вернул бы запрос обратно на этот же сервер.
        self._hosts: Dict[str, List[str]] = {}
        self._password = ""
        self._cinema: Optional[Dict[str, Any]] = None
        self._host_id = ""
        # Последнее media-state участника (камера/микрофон/экран и id потока
        # экрана). Новый или перезашедший клиент получает снимок в welcome и
        # сразу рисует плитку демонстрации, не дожидаясь отдельного сообщения.
        self._media: Dict[str, Dict[str, Any]] = {}
        # Баны комнаты: IP -> сведения о забаненном (имя, id, время).
        self._bans: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    def set_host(self, peer_id: str) -> str:
        """Запоминает участника-хоста (создателя комнаты) для бейджа «Хост».

        Если хост ещё в комнате, повторное локальное подключение его не
        перебивает: иначе второй клиент с этого же компьютера забрал бы бейдж.
        """
        key = str(peer_id or "").strip()
        if not key:
            return self._host_id
        if self._host_id and self._host_id != key and self._host_id in self._peers:
            return self._host_id
        self._host_id = key
        return self._host_id

    def host_id(self) -> str:
        return self._host_id

    def clear_host(self, peer_id: str = "") -> bool:
        """Сбрасывает хоста, если он вышел из комнаты."""
        key = str(peer_id or "").strip()
        if key and key != self._host_id:
            return False
        if not self._host_id:
            return False
        self._host_id = ""
        return True

    def remember_ban(self, ip: str, name: str = "", peer_id: str = "") -> None:
        """Сохраняет сведения о забаненном IP для списка банов в интерфейсе."""
        key = str(ip or "").strip()
        if not key:
            return
        self._bans[key] = {
            "ip": key,
            "name": clean_peer_name(name),
            "peerId": str(peer_id or "").strip(),
            "since": time.time(),
        }

    def forget_ban(self, ip: str) -> bool:
        """Убирает запись о бане после разбана (пустой IP — очистить всё)."""
        key = str(ip or "").strip()
        if not key:
            cleared = bool(self._bans)
            self._bans.clear()
            return cleared
        return self._bans.pop(key, None) is not None

    def bans_now(self) -> Dict[str, Dict[str, Any]]:
        return {ip: dict(info) for ip, info in self._bans.items()}

    def set_password(self, raw: Optional[str]) -> str:
        """Хранит пароль комнаты в памяти процесса (пустая строка = вход свободный)."""
        self._password = clean_password(raw)
        return self._password

    def has_password(self) -> bool:
        return bool(self._password)

    def password_now(self) -> str:
        """Текущий пароль комнаты: нужен для письма-приглашения."""
        return self._password

    def check_password(self, raw: Optional[str]) -> bool:
        """Пусто в настройках — пускаем всех, иначе сверяем без утечки по времени."""
        if not self._password:
            return True
        # compare_digest сравнивает bytes: пароль может быть на кириллице.
        return hmac.compare_digest(
            self._password.encode("utf-8"), clean_password(raw).encode("utf-8")
        )

    # --------------------------- Кинозал комнаты -------------------------- #
    def set_cinema(self, payload: Optional[Dict[str, Any]]) -> None:
        """Запоминает текущий фильм «Кинозала», чтобы его увидели новые участники.

        Для фильма с компьютера участника хранится только его ``fileId``:
        адрес раздатчика знает лишь сервер комнаты, поэтому ссылка в состоянии
        относительная, а не «адрес приглашения» (из-за него фильм не играл).
        """
        if not isinstance(payload, dict):
            self._cinema = None
            return
        source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
        provider = str(source.get("provider") or "")[:16]
        file_id = str(source.get("fileId") or "").strip()[:64]
        if provider == "room":
            if not FILE_ID_RE.match(file_id):
                self._cinema = None
                return
            url = f"/api/files/{file_id}/stream"
        else:
            file_id = ""
            url = str(source.get("url") or "").strip()[:CINEMA_URL_MAX]
        if not url:
            self._cinema = None
            return
        try:
            position = max(0.0, float(payload.get("time") or 0))
        except (TypeError, ValueError):
            position = 0.0
        try:
            duration = max(0.0, float(source.get("duration") or 0))
        except (TypeError, ValueError):
            duration = 0.0
        # Клиент ведущего уже проверил файл через ffmpeg: флаг ``transcode``
        # говорит зрителям, что играть нужно через /api/cinema/stream, а не
        # напрямую (иначе MKV/HEVC у них не откроется).
        transcode = bool(source.get("transcode"))
        # Дорожки фильма: звуковую переключает ведущий для всех, субтитры
        # каждый зритель включает себе сам (в памяти комнаты — только список,
        # чтобы его увидел и поздний участник).
        audio_tracks = clean_cinema_tracks(source.get("audioTracks"))
        subtitle_tracks = clean_cinema_tracks(source.get("subtitleTracks"))
        self._cinema = {
            "kind": str(source.get("kind") or "video")[:16],
            "provider": provider,
            "fileId": file_id,
            "url": url,
            "ctx": str(source.get("ctx") or "").strip()[:64],
            "title": str(source.get("title") or "Видео")[:120],
            "time": position,
            "paused": bool(payload.get("paused")),
            "fromName": clean_peer_name(payload.get("fromName")),
            # Интернет-потоком и фильмом участника управляет только владелец.
            "fromId": str(payload.get("from") or "").strip()[:32]
            if provider in {"internet", "room"}
            else "",
            "transcode": transcode,
            "duration": duration,
            "audio": clean_cinema_audio(source.get("audio"), audio_tracks),
            "audioTracks": audio_tracks,
            "subtitleTracks": subtitle_tracks,
            "updated": time.time(),
        }

    def merge_cinema_sync(self, payload: Dict[str, Any]) -> None:
        """Обновляет позицию текущего фильма, не теряя источник и ведущего."""
        if self._cinema is None or not isinstance(payload, dict):
            return
        merged = dict(self._cinema)
        try:
            merged["time"] = max(0.0, float(payload.get("time") or 0))
        except (TypeError, ValueError):
            merged["time"] = 0.0
        merged["paused"] = bool(payload.get("paused"))
        merged["fromName"] = clean_peer_name(payload.get("fromName"))
        # Ведущий переключил звуковую дорожку: новым участникам она тоже
        # достанется выбранной (список дорожек уже хранится в комнате).
        if payload.get("audio") is not None:
            merged["audio"] = clean_cinema_audio(
                payload.get("audio"), merged.get("audioTracks")
            )
        merged["updated"] = time.time()
        self._cinema = merged

    def cinema_now(self) -> Optional[Dict[str, Any]]:
        return dict(self._cinema) if self._cinema else None

    def clear_cinema_leader(self, peer_id: str) -> bool:
        """Ведущий потока вышел: фильм снимаем, чтобы зрители не зависли.

        Для фильма с компьютера участника это владелец файла: его раздатчик
        больше не отвечает, поэтому смотреть дальше нечего.
        """
        if self._cinema is None:
            return False
        if str(self._cinema.get("provider") or "") not in {"internet", "room"}:
            return False
        leader = str(self._cinema.get("fromId") or "")
        if not leader or leader != str(peer_id or ""):
            return False
        self._cinema = None
        return True

    def cinema_can_control(self, peer_id: str) -> bool:
        """Интернет-потоком управляет только ведущий.

        Локальные файлы остаются открытыми для всех: там источник раздаёт
        сам участник, и прежнее поведение менять не нужно.
        """
        if self._cinema is None:
            return True
        if str(self._cinema.get("provider") or "") != "internet":
            return True
        leader = str(self._cinema.get("fromId") or "")
        return not leader or leader == str(peer_id)

    def cinema_can_set_audio(self, peer_id: str) -> bool:
        """Звуковую дорожку фильма переключает ведущий — для всех зрителей.

        Ведущий — тот, кто включил фильм (``fromId``): у фильма с диска и
        интернет-потока это владелец источника. Если ведущий неизвестен
        (старые клиенты без ``from``), переключение не запрещаем.
        """
        if self._cinema is None:
            return False
        leader = str(self._cinema.get("fromId") or "")
        return not leader or leader == str(peer_id)

    def set_media_state(self, peer_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Запоминает cam/mic/screen и метаданные экрана участника.

        Вызывается на каждом media-state: сервер не доверяет полю ``from``
        (его подставляет сам), а значения приводит к bool/строке, чтобы в
        welcome не попал мусор от клиента.
        """
        key = str(peer_id or "")
        if not key:
            return {}
        if not isinstance(payload, dict):
            return dict(self._media.get(key, {}))
        current = dict(self._media.get(key) or {})
        if isinstance(payload.get("cam"), bool):
            current["cam"] = payload["cam"]
        if isinstance(payload.get("mic"), bool):
            current["mic"] = payload["mic"]
        if isinstance(payload.get("screen"), bool):
            current["screen"] = payload["screen"]
        screen_on = bool(current.get("screen"))
        screen_id = str(payload.get("screenId") or "").strip()[:64]
        current["screenId"] = screen_id if screen_on else ""
        current["screenAudio"] = bool(payload.get("screenAudio")) if screen_on else False
        self._media[key] = current
        return dict(current)

    def media_of(self, peer_id: str) -> Dict[str, Any]:
        """Снимок медиа-состояния участника (пустой словарь — ещё не сообщал)."""
        return dict(self._media.get(str(peer_id), {}))

    async def add(
        self,
        peer_id: str,
        websocket: WebSocket,
        name: str,
        ip: str = "",
        avatar: Any = None,
    ) -> List[Dict[str, Any]]:
        """Добавляет участника и возвращает список уже подключённых.

        В списке каждого участника есть ``id``, ``name`` и ``avatar``: новый
        клиент сразу рисует значок соседа, не дожидаясь отдельного сообщения.
        ``avatar`` — желаемый номер (или «auto»): сервер старается не повторять
        аватарки участников одной комнаты.
        """
        async with self._lock:
            others = [
                {
                    "id": pid,
                    "name": self._names.get(pid, DEFAULT_PEER_NAME),
                    "avatar": self._avatars.get(pid, 0),
                    # Снимок медиа-состояния: вошедший сразу узнаёт, что у
                    # соседа включён экран, и создаёт плитку просмотра.
                    "media": dict(self._media.get(pid, {})),
                }
                for pid in self._peers
            ]
            self._peers[peer_id] = websocket
            self._names[peer_id] = clean_peer_name(name)
            if ip:
                self._ips[peer_id] = str(ip)
            self._avatars[peer_id] = self._pick_avatar(avatar)
        return others

    def _pick_avatar(self, preferred: Any = None) -> int:
        """Выбирает аватарку: свою (если указана) или случайную свободную.

        Вызывается под блокировкой комнаты. Занятые номера других участников
        учитываются, но собственный выбор человека всегда важнее: если он
        указал конкретный номер, повтор допускается.
        """
        try:
            number = int(preferred)
        except (TypeError, ValueError):
            number = -1
        if 0 <= number < AVATAR_COUNT:
            return number
        taken = set(self._avatars.values())
        free = [index for index in range(AVATAR_COUNT) if index not in taken]
        pool = free or list(range(AVATAR_COUNT))
        return random.choice(pool)

    def avatar_of(self, peer_id: str) -> int:
        """Номер аватарки участника (-1, если его ещё нет в комнате)."""
        return int(self._avatars.get(str(peer_id), -1))

    def avatars_now(self) -> Dict[str, int]:
        return dict(self._avatars)

    async def set_avatar(self, peer_id: str, value: Any) -> int:
        """Запоминает аватарку участника: конкретный номер или «auto»."""
        async with self._lock:
            if peer_id not in self._peers:
                return -1
            # Свой прежний номер не считаем занятым: «Авто» может выпасть снова.
            self._avatars.pop(peer_id, None)
            number = self._pick_avatar(value)
            self._avatars[peer_id] = number
            return number

    def ip_of(self, peer_id: str) -> str:
        """IP участника (для кика/бана хостом)."""
        return self._ips.get(str(peer_id), "")

    def set_lan_ip(self, peer_id: str, ip: str) -> str:
        """Виртуальный адрес 10.10.0.x участника (пустая строка — убрать)."""
        key = str(peer_id or "")
        value = str(ip or "").strip()
        if not key:
            return ""
        if value:
            self._lan_ips[key] = value
        else:
            self._lan_ips.pop(key, None)
        return value

    def lan_ips_now(self) -> Dict[str, str]:
        return dict(self._lan_ips)

    def set_hosts(self, peer_id: str, hosts: Any) -> List[str]:
        """Запоминает локальные адреса участника (LAN/VPN) для выдачи файлов."""
        key = str(peer_id or "")
        if not key:
            return []
        found: List[str] = []
        if isinstance(hosts, (list, tuple)):
            for raw in hosts[:8]:
                value = str(raw or "").strip()
                if not value or value in found or len(value) > 64:
                    continue
                found.append(value)
        if found:
            self._hosts[key] = found
        else:
            self._hosts.pop(key, None)
        return found

    def hosts_of(self, peer_id: str) -> List[str]:
        """Локальные адреса участника: их он сообщил при подключении."""
        return list(self._hosts.get(str(peer_id), []))


    async def set_name(self, peer_id: str, name: str) -> str:
        async with self._lock:
            clean = clean_peer_name(name)
            if peer_id in self._peers:
                self._names[peer_id] = clean
            return clean

    async def remove(self, peer_id: str) -> Optional[WebSocket]:
        async with self._lock:
            self._names.pop(peer_id, None)
            self._avatars.pop(peer_id, None)
            self._ips.pop(peer_id, None)
            self._lan_ips.pop(peer_id, None)
            self._hosts.pop(peer_id, None)
            # Состояние экрана не должно переживать выход: иначе перезашедший
            # получил бы в welcome чужой screenId уже не существующего потока.
            self._media.pop(peer_id, None)
            return self._peers.pop(peer_id, None)

    async def others(self, peer_id: str) -> Dict[str, WebSocket]:
        async with self._lock:
            return {pid: ws for pid, ws in self._peers.items() if pid != peer_id}

    async def everyone(self) -> Dict[str, WebSocket]:
        """Все активные сокеты комнаты (для рассылки игровых столов)."""
        async with self._lock:
            return dict(self._peers)

    async def get(self, peer_id: str) -> Optional[WebSocket]:
        async with self._lock:
            return self._peers.get(peer_id)

    async def name_of(self, peer_id: str) -> str:
        async with self._lock:
            return self._names.get(peer_id, DEFAULT_PEER_NAME)

    async def count(self) -> int:
        async with self._lock:
            return len(self._peers)

    def count_now(self) -> int:
        return len(self._peers)

    def names_now(self) -> Dict[str, str]:
        return dict(self._names)



# --------------------------------------------------------------------------- #
#  Локальный раздатчик файлов (каждый участник - мини HTTP-сервер)
# --------------------------------------------------------------------------- #
class FileRegistry:
    """Файлы, которые отдаются напрямую с диска отправителя (без копирования)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: Dict[str, Dict[str, Any]] = {}

    def register(
        self,
        path: str,
        name: Optional[str] = None,
        file_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Регистрирует файл; ``file_id`` позволяет сохранить номер передачи.

        Номер передачи можно передать снаружи — тогда запись встаёт под тем
        же fileId, что объявлен в комнате. Без него номер генерируется.
        """
        candidate = Path(str(path or "")).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Файл недоступен: {exc}") from exc
        if not resolved.is_file():
            raise ValueError("Выбранный объект не является файлом")
        try:
            size = resolved.stat().st_size
        except OSError as exc:
            raise ValueError(f"Не удалось прочитать файл: {exc}") from exc
        key = str(file_id or "").strip()
        if not FILE_ID_RE.match(key):
            key = secrets.token_urlsafe(32)
        entry = {
            "id": key,
            "path": str(resolved),
            "name": clean_file_name(name or resolved.name),
            "size": int(size),
            "added": time.time(),
        }
        with self._lock:
            self._files[key] = entry
        log(f"файл зарегистрирован: {entry['name']} ({human_size(size)}) -> {key}")
        return dict(entry)

    def get(self, file_id: str) -> Optional[Dict[str, Any]]:
        """Ищет файл только по точному file_id из белого списка (без путей)."""
        key = str(file_id or "")
        if not FILE_ID_RE.match(key):
            return None
        with self._lock:
            entry = self._files.get(key)
            return dict(entry) if entry else None

    def count(self) -> int:
        with self._lock:
            return len(self._files)

    def forget(self, file_id: str) -> bool:
        """Убирает запись, если файл на диске больше не доступен."""
        key = str(file_id or "")
        if not file_id:
            return False
        with self._lock:
            return self._files.pop(key, None) is not None

    def public(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [public_file_entry(entry) for entry in self._files.values()]


def public_file_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Описание файла для браузера: без локального пути."""
    return {
        "fileId": entry["id"],
        "name": entry["name"],
        "size": entry["size"],
        "downloadUrl": f"/api/files/{entry['id']}/content",
        "streamUrl": f"/api/files/{entry['id']}/stream",
    }


class RoomFileIndex:
    """Файлы участников: только метаданные, байты через сервер не оседают.

    Сервер комнаты помнит, кто владелец файла (``peerId``), на каком порту
    слушает его раздатчик, имя, размер и назначение. Сами байты идут либо
    напрямую с компьютера отправителя, либо потоком через сервер комнаты —
    временных копий на диске хоста нет.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: Dict[str, Dict[str, Any]] = {}

    def announce(
        self,
        file_id: str,
        peer_id: str,
        name: Optional[str] = None,
        size: Any = 0,
        port: Any = 0,
        kind: str = "chat",
        room_port: Any = 0,
        tunnel: Any = False,
        scheme: Any = "https",
    ) -> Optional[Dict[str, Any]]:
        """Регистрирует объявленный файл; ``None`` — объявление отклонено.

        ``room_port`` — порт основного сервера комнаты владельца: по нему файл
        забирается новым путём ``/api/files/<id>/content|stream``. ``port``
        остался от прежнего отдельного раздатчика (совместимость со старыми
        сборками). ``tunnel`` — владелец умеет отдавать файл потоком через
        WebSocket комнаты, даже если его порты закрыты снаружи.

        ``port`` может быть нулевым: в приложении для смартфона отдельного
        раздатчика файлов нет, поэтому достаточно ``room_port`` (сервер APK)
        либо резервного ``tunnel``. ``scheme`` — протокол сервера владельца:
        у APK сертификата нет, файлы оттуда идут по ``http``.
        """
        key = str(file_id or "").strip()
        owner = str(peer_id or "").strip()
        if not key or not owner or not FILE_ID_RE.match(key):
            return None
        try:
            port_number = int(port)
        except (TypeError, ValueError):
            port_number = 0
        if not 0 <= port_number < 65536:
            return None
        try:
            room_port_number = int(room_port)
        except (TypeError, ValueError):
            room_port_number = 0
        if not 0 < room_port_number < 65536:
            room_port_number = 0
        tunnel_flag = bool(tunnel)
        # Файл заберут либо через сервер комнаты владельца, либо потоком по
        # WebSocket: порт прежнего раздатчика для этого не обязателен.
        if port_number <= 0 and room_port_number <= 0 and not tunnel_flag:
            return None
        scheme_value = "http" if str(scheme or "").strip().lower() == "http" else "https"
        try:
            size_value = max(0, int(size))
        except (TypeError, ValueError):
            size_value = 0
        entry = {
            "id": key,
            "peerId": owner,
            "name": clean_file_name(name),
            "size": size_value,
            "port": port_number,
            "roomPort": room_port_number,
            "scheme": scheme_value,
            "kind": str(kind or "chat")[:16],
            "tunnel": tunnel_flag,
            "directDownUntil": 0.0,
            "added": time.time(),
        }
        with self._lock:
            self._files[key] = entry
        notes: List[str] = []
        if entry["tunnel"]:
            notes.append("резерв: туннель WS")
        if scheme_value == "http":
            notes.append("без сертификата: http")
        log(
            "комната: файл %s (%s) у участника %s%s"
            % (
                entry["name"],
                human_size(size_value),
                owner,
                "".join(", " + note for note in notes),
            )
        )
        return dict(entry)

    def note_direct(self, file_id: str, ok: bool) -> None:
        """Запоминает, работает ли прямой путь к владельцу файла.

        Иначе перемотка в кинозале каждый раз заново перебирала бы адреса
        участника с закрытыми портами и ждала полный таймаут.
        """
        key = str(file_id or "")
        with self._lock:
            entry = self._files.get(key)
            if entry is None:
                return
            entry["directDownUntil"] = (
                0.0 if ok else time.time() + FILE_DIRECT_COOLDOWN
            )

    def direct_is_down(self, file_id: str) -> bool:
        key = str(file_id or "")
        with self._lock:
            entry = self._files.get(key)
            if entry is None:
                return False
            return time.time() < float(entry.get("directDownUntil") or 0.0)

    def get(self, file_id: str) -> Optional[Dict[str, Any]]:
        key = str(file_id or "")
        if not FILE_ID_RE.match(key):
            return None
        with self._lock:
            entry = self._files.get(key)
            return dict(entry) if entry else None

    def drop_peer(self, peer_id: str) -> List[str]:
        """Забывает файлы участника (он вышел из комнаты)."""
        owner = str(peer_id or "")
        removed: List[str] = []
        if not owner:
            return removed
        with self._lock:
            for key, entry in list(self._files.items()):
                if entry.get("peerId") == owner:
                    self._files.pop(key, None)
                    removed.append(key)
        return removed

    def public(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "fileId": entry["id"],
                    "name": entry["name"],
                    "size": entry["size"],
                    "kind": entry["kind"],
                    "peerId": entry["peerId"],
                    "tunnel": bool(entry.get("tunnel")),
                }
                for entry in self._files.values()
            ]

    def count(self) -> int:
        with self._lock:
            return len(self._files)


def detect_chat_image_mime(data: bytes) -> str:
    """Тип картинки по сигнатуре: содержимое важнее заголовка, который прислал клиент."""
    if not data:
        return ""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return ""


class ChatImageStore:
    """Картинки чата (скриншоты, вставка из буфера): только память, без диска.

    Сервер комнаты держит последние ``CHAT_IMAGE_LIMIT`` картинок в
    оперативной памяти: при добавлении новой самая старая сразу забывается,
    а лента участников удаляет её же строку. Ни во временных папках, ни в
    ``uploads`` никаких копий не появляется — получатели забирают байты
    запросом ``/api/chat/images/<id>`` с ``Cache-Control: no-store``.
    """

    def __init__(self, limit: int = CHAT_IMAGE_LIMIT) -> None:
        self._lock = threading.Lock()
        self._limit = max(1, int(limit))
        self._items: Dict[str, Dict[str, Any]] = {}

    def add(
        self,
        data: bytes,
        peer_id: str,
        width: Any = 0,
        height: Any = 0,
    ) -> Optional[Dict[str, Any]]:
        """Кладёт картинку в память; ``None`` — не картинка, пусто или слишком много."""
        raw = bytes(data or b"")
        mime = detect_chat_image_mime(raw)
        if not mime or len(raw) > CHAT_IMAGE_MAX_BYTES:
            return None
        owner = str(peer_id or "").strip()
        if not owner:
            return None
        try:
            width_value = max(0, min(20000, int(width or 0)))
        except (TypeError, ValueError):
            width_value = 0
        try:
            height_value = max(0, min(20000, int(height or 0)))
        except (TypeError, ValueError):
            height_value = 0
        entry = {
            "id": uuid.uuid4().hex,
            "peerId": owner,
            "mime": mime,
            "size": len(raw),
            "width": width_value,
            "height": height_value,
            "data": raw,
            "added": time.time(),
        }
        with self._lock:
            self._items[entry["id"]] = entry
            while len(self._items) > self._limit:
                oldest = next(iter(self._items))
                self._items.pop(oldest, None)
        log(
            "комната: картинка %s (%s) от участника %s"
            % (entry["id"][:8], human_size(entry["size"]), owner)
        )
        return dict(entry)

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        key = str(image_id or "").strip()
        if not CHAT_IMAGE_ID_RE.match(key):
            return None
        with self._lock:
            entry = self._items.get(key)
            return dict(entry) if entry else None

    def drop_peer(self, peer_id: str) -> List[str]:
        """Участник вышел — его картинки из памяти больше не нужны."""
        owner = str(peer_id or "")
        removed: List[str] = []
        if not owner:
            return removed
        with self._lock:
            for key, entry in list(self._items.items()):
                if entry.get("peerId") == owner:
                    self._items.pop(key, None)
                    removed.append(key)
        return removed

    def count(self) -> int:
        with self._lock:
            return len(self._items)


class FileTunnelHub:
    """Передачи файлов потоком через WebSocket комнаты (без копий на диске).

    Работает, когда порты участника закрыты снаружи: сервер просит владельца
    ``file_need``, тот читает файл у себя и шлёт бинарные кадры — «номер
    передачи (32 байта) + кусок данных». Сервер сразу отдаёт эти куски
    получателю, поэтому файл нигде не сохраняется целиком.

    Очередь ограничена: при медленном получателе чтение из сокета владельца
    останавливается (backpressure), а не растёт память.
    """

    def __init__(self, max_active: int = 4) -> None:
        self._max_active = max(1, int(max_active))
        self._tunnels: Dict[str, Dict[str, Any]] = {}

    def count(self) -> int:
        return len(self._tunnels)

    def open(
        self,
        file_id: str,
        peer_id: str,
        offset: int = 0,
        length: Optional[int] = None,
        total: int = 0,
        name: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Регистрирует передачу; ``None`` — превышен лимит одновременных."""
        if len(self._tunnels) >= self._max_active:
            return None
        ticket = secrets.token_hex(FILE_TUNNEL_TICKET_BYTES // 2)
        tunnel = {
            "id": ticket,
            "fileId": str(file_id or ""),
            "peerId": str(peer_id or ""),
            "name": str(name or ""),
            "offset": max(0, int(offset or 0)),
            "length": None if length is None else max(0, int(length)),
            "total": max(0, int(total or 0)),
            "queue": asyncio.Queue(maxsize=FILE_TUNNEL_QUEUE_CHUNKS),
            "sent": 0,
            "error": "",
            "started": time.monotonic(),
        }
        self._tunnels[ticket] = tunnel
        return tunnel

    def get(self, ticket: str) -> Optional[Dict[str, Any]]:
        return self._tunnels.get(str(ticket or ""))

    def close(self, ticket: str) -> None:
        self._tunnels.pop(str(ticket or ""), None)

    def take(self, ticket: str) -> Optional[Dict[str, Any]]:
        """Забирает передачу из реестра (нужна, чтобы уведомить владельца)."""
        return self._tunnels.pop(str(ticket or ""), None)

    def close_peer(self, peer_id: str) -> int:
        """Закрывает передачи участника (он вышел или отключился)."""
        owner = str(peer_id or "")
        closed = [
            ticket
            for ticket, tunnel in self._tunnels.items()
            if tunnel.get("peerId") == owner
        ]
        for ticket in closed:
            self._tunnels.pop(ticket, None)
        return len(closed)

    async def push(self, peer_id: str, ticket: str, data: bytes) -> bool:
        """Кладёт кусок от владельца в очередь получателя."""
        tunnel = self._tunnels.get(str(ticket or ""))
        if tunnel is None or not data:
            return False
        if tunnel.get("peerId") != str(peer_id or ""):
            return False
        # Очередь переполнена — ждём получателя: сокет владельца притормозит.
        await tunnel["queue"].put(data)
        return True

    async def finish(self, peer_id: str, ticket: str) -> bool:
        tunnel = self._tunnels.get(str(ticket or ""))
        if tunnel is None or tunnel.get("peerId") != str(peer_id or ""):
            return False
        await tunnel["queue"].put(None)
        return True

    async def fail(self, peer_id: str, ticket: str, error: str) -> bool:
        tunnel = self._tunnels.get(str(ticket or ""))
        if tunnel is None or tunnel.get("peerId") != str(peer_id or ""):
            return False
        tunnel["error"] = str(error or "владелец не смог отдать файл")[:300]
        await tunnel["queue"].put(None)
        return True


# --------------------------------------------------------------------------- #
#  Игровые столы (9 настольных игр из games.py)
# --------------------------------------------------------------------------- #
class GameTables:
    """Столы игр: места участников, боты и состояние партии на сервере."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tables: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------- создание
    def create(
        self,
        game_id: str,
        options: Optional[Dict[str, Any]],
        owner_id: str,
        owner_name: str,
        players: int = 2,
        bots: int = 0,
        bot_level: str = "medium",
    ) -> str:
        if games_module is None:
            raise ValueError(
                "Игровой модуль недоступен: %s" % (GAMES_IMPORT_ERROR or "нет games.py")
            )
        spec = games_module.find_game(game_id)
        if spec is None:
            raise ValueError("Неизвестная игра: %s" % (game_id or "?"))
        level = games_module.BaseGame.normalize_level(bot_level)
        level_label = games_module.BaseGame.BOT_LEVELS[level]
        clean_options: Dict[str, Any] = {}
        raw_options = options if isinstance(options, dict) else {}
        for option in spec["options"]:
            key = str(option["key"])
            allowed = [str(choice["value"]) for choice in option["choices"]]
            value = str(raw_options.get(key, option["default"]))
            clean_options[key] = value if value in allowed else str(option["default"])
        try:
            total = int(players or spec["min"])
        except (TypeError, ValueError):
            total = int(spec["min"])
        total = max(int(spec["min"]), min(int(spec["max"]), total))
        try:
            bot_count = int(bots or 0)
        except (TypeError, ValueError):
            bot_count = 0
        bot_count = max(0, min(total - 1, bot_count))
        with self._lock:
            self._prune()
            if len(self._tables) >= MAX_GAME_TABLES:
                raise ValueError("Слишком много столов — закройте лишние")
            table_id = uuid.uuid4().hex[:8]
            seats: List[Dict[str, Any]] = []
            for index in range(total):
                seats.append(
                    {
                        "seat": index,
                        "peerId": "",
                        "name": "Свободно",
                        "bot": False,
                        "level": "medium",
                    }
                )
            seats[0]["peerId"] = str(owner_id or "")
            seats[0]["name"] = clean_peer_name(owner_name)
            for index in range(1, bot_count + 1):
                seats[index]["bot"] = True
                seats[index]["name"] = "Бот %d [%s]" % (index, level_label)
                seats[index]["level"] = level
            table = {
                "id": table_id,
                "gameId": spec["id"],
                "title": spec["title"],
                "tagline": spec["tagline"],
                "options": clean_options,
                "max": int(spec["max"]),
                "min": int(spec["min"]),
                "seats": seats,
                "hostId": str(owner_id or ""),
                "started": False,
                "game": None,
                "created": time.time(),
                "updated": time.time(),
                "error": "",
            }
            self._tables[table_id] = table
            log("стол %s: %s (%d мест) создал %s" % (table_id, spec["title"], total, seats[0]["name"]))
            return table_id

    # ------------------------------------------------------------- служебное
    def _prune(self) -> None:
        now = time.time()
        stale = [
            table_id
            for table_id, table in self._tables.items()
            if now - float(table["updated"]) > TABLE_IDLE_SECONDS
        ]
        for table_id in stale:
            self._tables.pop(table_id, None)
            log("стол %s закрыт по таймауту" % table_id)

    @staticmethod
    def _seat_of(table: Dict[str, Any], peer_id: Optional[str]) -> Optional[int]:
        if not peer_id:
            return None
        for item in table["seats"]:
            if item["peerId"] and item["peerId"] == peer_id:
                return int(item["seat"])
        return None

    def _free_seat(self, table: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for item in table["seats"]:
            if not item["peerId"] and not item["bot"]:
                return item
        return None

    def summaries(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._prune()
            result: List[Dict[str, Any]] = []
            for table in self._tables.values():
                humans = sum(1 for item in table["seats"] if item["peerId"])
                bots = sum(1 for item in table["seats"] if item["bot"])
                free = sum(1 for item in table["seats"] if not item["peerId"] and not item["bot"])
                result.append(
                    {
                        "id": table["id"],
                        "gameId": table["gameId"],
                        "title": table["title"],
                        "started": bool(table["started"]),
                        "humans": humans,
                        "bots": bots,
                        "free": free,
                        "seats": len(table["seats"]),
                        "hostId": table["hostId"],
                    }
                )
            result.sort(key=lambda item: item["id"])
            return result

    # ---------------------------------------------------------------- доступ
    def me(self, table_id: str) -> List[str]:
        """Все места, занятые участниками стола (чтобы освободить при выходе)."""
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                return []
            return [item["peerId"] for item in table["seats"] if item["peerId"]]

    def payload(self, table_id: str, peer_id: Optional[str]) -> Optional[Dict[str, Any]]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                return None
            return self._payload(table, peer_id)

    def _payload(self, table: Dict[str, Any], peer_id: Optional[str]) -> Dict[str, Any]:
        seat = self._seat_of(table, peer_id)
        levels = games_module.BaseGame.BOT_LEVELS if games_module is not None else {}
        seats = [
            {
                "seat": int(item["seat"]),
                "name": str(item["name"]),
                "bot": bool(item["bot"]),
                "taken": bool(item["peerId"]) or bool(item["bot"]),
                "you": bool(peer_id) and item["peerId"] == peer_id,
                "level": str(item.get("level") or "medium"),
                "levelLabel": levels.get(str(item.get("level") or "medium"), "Средний"),
            }
            for item in table["seats"]
        ]
        game = table["game"]
        state: Optional[Dict[str, Any]] = None
        finished = False
        result = ""
        if game is not None:
            try:
                state = games_module.serialize(game, seat)
                finished = bool(game.finished)
                result = str(game.result or "")
            except Exception as exc:  # noqa: BLE001
                table["error"] = str(exc)
                log("стол %s: не удалось собрать состояние (%s)" % (table["id"], exc))
        return {
            "id": table["id"],
            "gameId": table["gameId"],
            "title": table["title"],
            "tagline": table["tagline"],
            "options": dict(table["options"]),
            "seats": seats,
            "hostId": table["hostId"],
            "started": bool(table["started"]),
            "yourSeat": seat,
            "state": state,
            "finished": finished,
            "result": result,
            "error": table["error"],
            "min": int(table["min"]),
            "max": int(table["max"]),
        }

    # ----------------------------------------------------------- участие
    def join(self, table_id: str, peer_id: str, name: str) -> Dict[str, Any]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            existing = self._seat_of(table, peer_id)
            if existing is not None:
                return self._payload(table, peer_id)
            if table["started"]:
                raise ValueError("Партия уже началась")
            free = self._free_seat(table)
            if free is None:
                raise ValueError("За столом нет свободных мест")
            free["peerId"] = str(peer_id)
            free["name"] = clean_peer_name(name)
            table["updated"] = time.time()
            log("стол %s: место %d занял %s" % (table["id"], int(free["seat"]), free["name"]))
            return self._payload(table, peer_id)

    def add_bot(
        self, table_id: str, peer_id: str, count: int = 1, level: str = "medium"
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            if table["started"]:
                raise ValueError("Партия уже началась")
            if table["hostId"] and table["hostId"] != peer_id:
                raise ValueError("Ботов добавляет хозяин стола")
            clean = games_module.BaseGame.normalize_level(level) if games_module else "medium"
            label = games_module.BaseGame.BOT_LEVELS[clean] if games_module else "Средний"
            added = 0
            for _ in range(max(1, min(4, int(count or 1)))):
                free = self._free_seat(table)
                if free is None:
                    break
                index = int(free["seat"])
                free["bot"] = True
                free["name"] = "Бот %d [%s]" % (index, label)
                free["level"] = clean
                added += 1
            if not added:
                raise ValueError("Свободных мест нет")
            table["updated"] = time.time()
            return self._payload(table, peer_id)

    def remove_bot(
        self, table_id: str, peer_id: str, seat: Optional[Any] = None
    ) -> Optional[Dict[str, Any]]:
        """Убирает бота с места: только хозяин и только до начала партии.

        Место возвращается в исходное состояние «Свободно» — его может занять
        человек или снова бот. Если seat не указан, убирается последний бот
        за столом.
        """

        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            if table["started"]:
                raise ValueError("Партия уже началась")
            if table["hostId"] and table["hostId"] != peer_id:
                raise ValueError("Ботов убирает хозяин стола")
            wanted: Optional[int] = None
            if seat is not None and str(seat).strip() != "":
                try:
                    wanted = int(seat)
                except (TypeError, ValueError):
                    raise ValueError("Неверный номер места") from None
            bots = [item for item in table["seats"] if item["bot"]]
            target: Optional[Dict[str, Any]] = None
            if wanted is not None:
                for item in bots:
                    if int(item["seat"]) == wanted:
                        target = item
                        break
                if target is None:
                    raise ValueError("За этим местом нет бота")
            elif bots:
                target = bots[-1]
            if target is None:
                raise ValueError("За столом нет ботов")
            target["peerId"] = ""
            target["name"] = "Свободно"
            target["bot"] = False
            target["level"] = "medium"
            table["updated"] = time.time()
            log("стол %s: место %d освободил бот" % (table["id"], int(target["seat"])))
            return self._payload(table, peer_id)

    def leave(self, table_id: str, peer_id: str) -> bool:
        """Освобождает место; возвращает True, если стол закрыт."""
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                return False
            seat = self._seat_of(table, peer_id)
            if seat is not None:
                item = table["seats"][seat]
                if table["started"] and table["game"] is not None:
                    table["game"].replace_with_bot(seat)
                    item["name"] = str(table["game"].seats[seat]["name"])
                    item["bot"] = True
                    item["peerId"] = ""
                else:
                    item["peerId"] = ""
                    item["name"] = "Свободно"
                    item["bot"] = False
            table["updated"] = time.time()
            if not any(item["peerId"] for item in table["seats"]):
                self._tables.pop(table["id"], None)
                log("стол %s закрыт: не осталось игроков" % table["id"])
                return True
            return False

    # ------------------------------------------------------------- партия
    def _descriptors(self, table: Dict[str, Any]) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for item in table["seats"]:
            seat = int(item["seat"])
            result.append(
                {
                    "id": item["peerId"] or ("bot%d" % seat),
                    "name": item["name"],
                    "bot": bool(item["bot"]),
                    "level": str(item.get("level") or "medium"),
                }
            )
        return result

    def _fill_bots(self, table: Dict[str, Any]) -> None:
        for item in table["seats"]:
            if not item["peerId"] and not item["bot"]:
                level = str(item.get("level") or "medium")
                label = (
                    games_module.BaseGame.BOT_LEVELS.get(level, "Средний")
                    if games_module is not None
                    else "Средний"
                )
                item["bot"] = True
                item["name"] = "Бот %d [%s]" % (int(item["seat"]), label)
                item["level"] = level

    def bot_turn(self, table_id: str) -> bool:
        """Есть ли сейчас ход за место бота (в том числе между раздачами)."""

        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None or not table["started"] or table["game"] is None:
                return False
            game = table["game"]
            if game.finished:
                return False
            if game.turn is None:
                return any(
                    game.is_bot(int(item["seat"])) for item in table["seats"]
                )
            return game.is_bot(int(game.turn))

    def bot_step(self, table_id: str) -> bool:
        """Один ход бота. Возвращает False, если ходить больше некому."""

        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None or not table["started"] or table["game"] is None:
                return False
            game = table["game"]
            if game.finished:
                return False
            if game.turn is None:
                seats = [
                    int(item["seat"])
                    for item in table["seats"]
                    if game.is_bot(int(item["seat"]))
                ]
            elif game.is_bot(int(game.turn)):
                seats = [int(game.turn)]
            else:
                return False
            strict = game.turn is not None
            for seat in seats:
                if game.finished:
                    return False
                try:
                    action = game.bot_action(seat)
                except Exception as exc:  # noqa: BLE001
                    table["error"] = "Бот ошибся: %s" % exc
                    log("стол %s: бот места %d ошибся (%s)" % (table["id"], seat, exc))
                    return False
                if not action:
                    if strict:
                        table["error"] = "Бот не нашёл допустимый ход"
                    continue
                try:
                    game.act(seat, action)
                except Exception as exc:  # noqa: BLE001
                    table["error"] = "Бот не смог сходить: %s" % exc
                    log("стол %s: бот места %d не смог сходить (%s)" % (table["id"], seat, exc))
                    return False
                table["error"] = ""
                table["updated"] = time.time()
                return True
            return False

    def start(self, table_id: str, peer_id: str) -> Dict[str, Any]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            if table["started"]:
                raise ValueError("Партия уже идёт")
            if table["hostId"] and table["hostId"] != peer_id:
                raise ValueError("Партию начинает хозяин стола")
            if self._seat_of(table, peer_id) is None:
                raise ValueError("Сначала займите место за столом")
            self._fill_bots(table)
            table["game"] = games_module.create_game(
                table["gameId"], table["options"], self._descriptors(table)
            )
            table["started"] = True
            table["error"] = ""
            table["updated"] = time.time()
            log("стол %s: партия «%s» началась" % (table["id"], table["title"]))
            return self._payload(table, peer_id)

    def restart(self, table_id: str, peer_id: str) -> Dict[str, Any]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            if table["hostId"] and table["hostId"] != peer_id:
                raise ValueError("Новую партию начинает хозяин стола")
            if not table["started"]:
                raise ValueError("Партия ещё не начиналась")
            table["game"] = games_module.create_game(
                table["gameId"], table["options"], self._descriptors(table)
            )
            table["error"] = ""
            table["updated"] = time.time()
            log("стол %s: новая партия «%s»" % (table["id"], table["title"]))
            return self._payload(table, peer_id)

    def act(self, table_id: str, peer_id: str, action: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                raise ValueError("Стол не найден")
            game = table["game"]
            if not table["started"] or game is None:
                raise ValueError("Партия ещё не началась")
            seat = self._seat_of(table, peer_id)
            if seat is None:
                raise ValueError("Вы не за этим столом")
            if game.finished:
                raise ValueError("Партия завершена — начните новую")
            if not isinstance(action, dict) or not action:
                raise ValueError("Пустое действие")
            game.act(int(seat), action)
            table["error"] = ""
            table["updated"] = time.time()
            return self._payload(table, peer_id)

    def delete(self, table_id: str, peer_id: str) -> bool:
        with self._lock:
            table = self._tables.get(str(table_id))
            if table is None:
                return False
            if table["hostId"] and table["hostId"] != peer_id:
                raise ValueError("Стол закрывает хозяин")
            self._tables.pop(table["id"], None)
            log("стол %s закрыт хозяином" % table["id"])
            return True

    def ids(self) -> List[str]:
        with self._lock:
            return list(self._tables.keys())

    def drop_peer(self, peer_id: str) -> List[str]:
        """Освобождает места отключившегося участника (в игре — заменяет ботом)."""
        changed: List[str] = []
        with self._lock:
            for table in list(self._tables.values()):
                seat = self._seat_of(table, peer_id)
                if seat is None:
                    continue
                item = table["seats"][seat]
                if table["started"] and table["game"] is not None:
                    table["game"].replace_with_bot(seat)
                    item["name"] = str(table["game"].seats[seat]["name"])
                    item["bot"] = True
                    item["level"] = str(table["game"].seats[seat].get("level") or "medium")
                else:
                    item["name"] = "Свободно"
                    item["bot"] = False
                item["peerId"] = ""
                table["updated"] = time.time()
                changed.append(table["id"])
                if not any(seat_item["peerId"] for seat_item in table["seats"]):
                    self._tables.pop(table["id"], None)
        return changed





def create_share_app(registry: FileRegistry) -> FastAPI:
    """Мини-сервер раздачи файлов: HTTPS + CORS + /download/<file_id>.

    Путь к файлу берётся только из реестра (словаря зарегистрированных
    файлов), а file_id — это ``secrets.token_urlsafe(32)``: подобрать ссылку
    перебором нельзя, а подставить путь через URL (Path Traversal) — нельзя
    тем более, потому что имя файла никогда не формирует путь.
    """
    app = FastAPI(
        title=f"{APP_TITLE} files",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "HEAD", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=[
            "Content-Disposition",
            "Content-Length",
            "Content-Range",
            "Accept-Ranges",
        ],
    )

    @app.get("/")
    async def share_index() -> JSONResponse:
        return JSONResponse(
            {
                "app": APP_NAME,
                "version": APP_VERSION,
                "files": registry.count(),
                "note": "GarnyDS file sharer",
            }
        )

    @app.get("/health")
    async def share_health() -> JSONResponse:
        return JSONResponse({"status": "ok", "files": registry.count()})

    @app.api_route("/download/{file_id}", methods=["GET", "HEAD"])
    async def share_download(file_id: str) -> FileResponse:
        entry = registry.get(file_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Файл не найден")
        path = Path(entry["path"])
        if not path.is_file():
            raise HTTPException(status_code=410, detail="Файл больше недоступен")
        log(f"раздача {entry['name']} ({human_size(int(entry['size']))}) -> {file_id}")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=entry["name"],
            headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
        )

    @app.api_route("/media/{file_id}", methods=["GET", "HEAD"])
    async def share_media(file_id: str) -> FileResponse:
        """Видео для «Кинозала»: inline-ответ с корректным MIME и Range (перемотка).

        FileResponse из Starlette сам отвечает 206 Partial Content на заголовок
        ``Range: bytes=...`` и добавляет ``Accept-Ranges: bytes``, поэтому
        локальный файл можно мгновенно перематывать в <video> плеере.
        """
        entry = registry.get(file_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Файл не найден")
        path = Path(entry["path"])
        if not path.is_file():
            raise HTTPException(status_code=410, detail="Файл больше недоступен")
        log(f"кинозал: раздача {entry['name']} ({human_size(int(entry['size']))})")
        return FileResponse(
            path,
            media_type=media_type_for(entry["name"], entry["path"]),
            headers={
                "Cache-Control": "no-store",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
            },
        )

    return app


def start_share_server(port: int, registry: FileRegistry) -> Any:
    import uvicorn

    ensure_standard_streams()
    app = create_share_app(registry)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=port,
        log_level="warning",
        access_log=False,
        loop="asyncio",
        lifespan="on",
    )
    # Раздатчик файлов тоже работает только по HTTPS (тот же сертификат).
    apply_tls(config)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    thread = threading.Thread(target=server.run, name="GarnyDS-Files", daemon=True)
    thread.start()
    # Раздатчик файлов тоже доступен по IPv6 (ссылки на файлы из комнаты).
    start_ipv6_server(app, port, None, name="GarnyDS-Files-IPv6")
    return server


async def _safe_send(websocket: WebSocket, payload: Dict[str, Any]) -> bool:
    try:
        if websocket.client_state == WebSocketState.CONNECTED:
            await websocket.send_json(payload)
            return True
    except (RuntimeError, WebSocketDisconnect):
        return False
    return False


def create_app(
    host_port: int,
    host_mode: bool = True,
    registry: Optional[FileRegistry] = None,
    share_port: int = 0,
    upnp: Optional[UpnpController] = None,
    login_guard: Optional[LoginGuard] = None,
) -> FastAPI:
    room = Room()
    guard = login_guard if login_guard is not None else LoginGuard()
    files = registry if registry is not None else FileRegistry()
    # Метаданные файлов участников: пути и байты живут только у отправителей.
    room_files = RoomFileIndex()
    # Картинки чата (скриншоты и вставка из буфера): только оперативная
    # память сервера комнаты, на диск не попадают.
    chat_images = ChatImageStore()
    # Резервный путь: поток файла через WS комнаты (без копий на диске).
    file_tunnels = FileTunnelHub()
    # Кинозал: процессы ffmpeg по sid зрителя. Без ffmpeg.exe кинозал
    # работает как раньше — прямыми ссылками на MP4/WebM.
    cinema_streams = (
        cinema_transcode.StreamManager(logger=log)
        if cinema_transcode is not None
        else None
    )
    files_port = int(share_port or 0)
    upnp_ctl = upnp if upnp is not None else UpnpController()
    upnp_ctl.configure(host_port, files_port)
    lan_ctl = lan_vpn.network() if lan_vpn is not None else None
    # Фоновые задачи ходов ботов: по одной на игровой стол.
    bot_tasks: Dict[str, "asyncio.Task[Any]"] = {}
    if lan_ctl is not None:
        lan_ctl.set_logger(log)
        # Путь к wireguard.exe, выбранный пользователем вручную (config.json).
        saved_exe = str(load_config().get("wireguard_exe") or "").strip()
        if saved_exe:
            lan_vpn.set_exe_path(saved_exe)

    # --------------- Встроенный STUN-сервер хоста и каскад IP --------------- #
    host_stun = stun_server.HostStunServer() if stun_server is not None else None
    ip_status_lock = threading.Lock()
    # Стартовая проверка IP и открытие портов при создании комнаты идут
    # параллельно: без блокировки более ранний расчёт (порт ещё закрыт)
    # мог завершиться позже и перезаписать свежий статус «порт открыт».
    ip_refresh_lock = asyncio.Lock()
    ip_status_state: Dict[str, Any] = compose_ip_status({}, {})
    ip_status_state["checked"] = 0.0

    def default_host_stun_port() -> int:
        """UDP-порт встроенного STUN: ``room_port + 2`` (8002 по умолчанию)."""
        port = int(host_port or DEFAULT_PORT) + 2
        return port if 0 < port < 65536 else STUN_HOST_PORT_BASE

    def start_host_stun() -> Dict[str, Any]:
        """Поднимает встроенный STUN-сервер на UDP 8002 (или room_port + 2)."""
        if host_stun is None:
            return {
                "running": False,
                "port": 0,
                "url": "",
                "error": STUN_IMPORT_ERROR or "модуль STUN не загружен",
            }
        attempts: List[int] = []
        for port in (default_host_stun_port(), STUN_HOST_PORT_BASE):
            if port not in attempts:
                attempts.append(port)
        status: Dict[str, Any] = {}
        for port in attempts[:STUN_HOST_PORT_ATTEMPTS]:
            status = host_stun.start(port)
            if status.get("running"):
                log("STUN: встроенный сервер слушает UDP %s" % status.get("port"))
                return status
            log("STUN: UDP %s занят (%s), пробую другой порт" % (port, status.get("error") or "?"))
        return status

    def stop_host_stun() -> Dict[str, Any]:
        """Останавливает встроенный STUN-сервер (закрытие комнаты)."""
        if host_stun is None:
            return {
                "running": False,
                "port": 0,
                "url": "",
                "error": STUN_IMPORT_ERROR or "модуль STUN не загружен",
            }
        status = host_stun.stop()
        try:
            upnp_ctl.close_udp()
        except Exception as exc:  # noqa: BLE001
            log(f"STUN: не удалось закрыть UDP-правило на роутере: {exc}")
        log("STUN: встроенный сервер остановлен, UDP-порт освобождён")
        return status

    def current_ip_status() -> Dict[str, Any]:
        with ip_status_lock:
            return copy.deepcopy(ip_status_state)

    def white_ip_now() -> str:
        """Подтверждённый «белый» IP (для URL встроенного STUN хоста)."""
        status = current_ip_status()
        if status.get("kind") == "white":
            return str(status.get("ip") or "")
        return ""

    def host_stun_status() -> Dict[str, Any]:
        if host_stun is None:
            return {"running": False, "port": 0, "url": "", "error": STUN_IMPORT_ERROR}
        info = copy.deepcopy(host_stun.status())
        info["url"] = ""
        if stun_server is not None and info.get("running"):
            ip = white_ip_now()
            if not ip:
                external = str(upnp_ctl.status().get("externalIp") or "")
                if external and stun_server.is_public_ipv4(external):
                    ip = external
            info["url"] = stun_server.host_stun_url(ip, int(info.get("port") or 0))
        return info

    def ice_servers_payload() -> List[Dict[str, Any]]:
        """iceServers: встроенный STUN хоста первым, затем пользовательский пул."""
        urls: List[str] = []
        host_url = str(host_stun_status().get("url") or "")
        if host_url:
            urls.append(host_url)
        for url in active_stun_servers():
            if url not in urls:
                urls.append(url)
        return [{"urls": urls}] if urls else []

    def stun_payload(servers: Optional[List[str]] = None) -> Dict[str, Any]:
        """Состояние STUN для интерфейса: список, встроенный сервер, статус IP."""
        active = list(servers) if servers is not None else active_stun_servers()
        return {
            "servers": active,
            "defaults": default_stun_servers(),
            "host": host_stun_status(),
            "ipStatus": current_ip_status(),
            "iceServers": ice_servers_payload(),
            "timeout": STUN_PROBE_TIMEOUT,
            "module": stun_server is not None,
            "error": STUN_IMPORT_ERROR,
        }

    async def probe_open_ports(external_ip: str) -> Dict[str, Any]:
        """Внешняя проверка портов комнаты: TCP-коннект с коротким бюджетом."""
        target = str(external_ip or "").strip()
        if not target:
            return {"ok": False, "error": "нет внешнего адреса"}
        try:
            ports = upnp_ctl.probe_ports or upnp_ctl.ports
            return await run_blocking(
                probe_external_ports, target, ports, EXTERNAL_PROBE_TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    async def refresh_ip_status() -> Dict[str, Any]:
        """Каскад: роутер (UPnP) + параллельный опрос STUN, общий бюджет 6 с.

        Расчёты сериализованы блокировкой: иначе устаревший результат (порт ещё
        не был открыт) мог прийти позже свежего и показать в интерфейсе
        «роутер виден, но порт не открыт» при уже открытом порте.
        """
        async with ip_refresh_lock:
            try:
                candidates = await run_blocking(collect_ipv4_addresses)
            except Exception as exc:  # noqa: BLE001
                candidates = []
                log(f"IP: не удалось собрать локальные адреса: {exc}")
            servers = active_stun_servers()

            async def _upnp_probe() -> Dict[str, Any]:
                if upnp_helper is None:
                    return {"error": UPNP_IMPORT_ERROR or "модуль UPnP не загружен"}
                try:
                    return await run_blocking(upnp_helper.detect_external_ip, candidates)
                except Exception as exc:  # noqa: BLE001
                    return {"error": str(exc)}

            async def _stun_probe() -> Dict[str, Any]:
                if stun_server is None:
                    return {
                        "ok": False,
                        "ip": "",
                        "error": STUN_IMPORT_ERROR or "модуль STUN не загружен",
                    }
                try:
                    return await stun_server.probe_stun_pool(servers, STUN_PROBE_TIMEOUT)
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "ip": "", "error": str(exc)}

            tasks = [asyncio.ensure_future(_upnp_probe()), asyncio.ensure_future(_stun_probe())]
            done, pending = await asyncio.wait(tasks, timeout=IP_DETECT_TIMEOUT)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            results: List[Dict[str, Any]] = []
            for task in tasks:
                if task in done and not task.cancelled():
                    try:
                        value = task.result()
                    except Exception:  # noqa: BLE001
                        value = {}
                    results.append(value if isinstance(value, dict) else {})
                else:
                    results.append({})

            # Один снимок состояния проброса: и «открыт», и «пытались ли».
            upnp_state = upnp_ctl.status()
            mapped = bool(upnp_state.get("ok"))
            attempted = bool(upnp_state.get("tried"))
            status = compose_ip_status(
                results[0],
                results[1],
                mapped=mapped,
                attempted=attempted,
            )
            # Роутер отчитался об открытии — проверяем, что пакеты реально
            # доходят снаружи. Переполненная таблица NAT отвечает отказом, и
            # друг не попадёт в комнату, хотя интерфейс показывает «всё открыто».
            if mapped and status.get("kind") == "white":
                probe = await probe_open_ports(str(status.get("ip") or ""))
                status = compose_ip_status(
                    results[0],
                    results[1],
                    mapped=mapped,
                    attempted=attempted,
                    external_probe=probe,
                )
                log(
                    "IP: внешняя проверка портов %s — %s (%.2f c)"
                    % (
                        status.get("ip") or "-",
                        "ok" if probe.get("ok") else (probe.get("reason") or "нет ответа"),
                        float(probe.get("elapsed") or 0.0),
                    )
                )
            with ip_status_lock:
                # Более свежий расчёт не затирается устаревшим.
                if float(status.get("checked") or 0.0) >= float(
                    ip_status_state.get("checked") or 0.0
                ):
                    ip_status_state.clear()
                    ip_status_state.update(status)
            log(
                "IP: %s (source=%s, upnp=%.2f c, stun=%.2f c)"
                % (
                    status.get("message"),
                    status.get("source"),
                    float((status.get("upnp") or {}).get("elapsed") or 0.0),
                    float((status.get("stun") or {}).get("elapsed") or 0.0),
                )
            )
            return status


    def close_upnp_on_shutdown() -> None:
        """lifespan/shutdown: при остановке uvicorn правила UPnP удаляются."""
        try:
            stop_host_stun()
        except Exception as exc:  # noqa: BLE001
            log(f"STUN: ошибка остановки при закрытии сервера: {exc}")
        try:
            upnp_ctl.close()
            log("UPnP: правила закрыты при остановке сервера")
        except Exception as exc:  # noqa: BLE001
            log(f"UPnP: ошибка закрытия при остановке сервера: {exc}")

    # --------------------- Почта: приглашения друзьям ---------------------- #
    # Сеть не трогается при старте: SMTP/IMAP подключаются только когда
    # пользователь сохранил почту и включил поиск приглашений.
    email_svc: Optional[Any] = None
    if email_invite is not None:
        email_svc = email_invite.EmailInviteService(
            config_get=load_config,
            config_set=save_config,
            storage_dir=data_dir(),
            logger=log,
        )
    else:
        log(f"почта: модуль приглашений не загружен: {EMAIL_IMPORT_ERROR}")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Остановка сервера (uvicorn lifespan) закрывает правила на роутере."""
        try:
            # Копии браузерных загрузок не должны копиться на диске хоста.
            threading.Thread(target=cleanup_uploads, name="GarnyDS-Uploads", daemon=True).start()
            # Скачанный установщик обновления после установки больше не нужен:
            # новая версия при старте полностью очищает папку загрузок.
            threading.Thread(
                target=cleanup_update_leftovers, name="GarnyDS-Updates", daemon=True
            ).start()
            if email_svc is not None:
                try:
                    email_svc.autostart()
                except Exception as exc:  # noqa: BLE001
                    log(f"почта: ошибка запуска поиска: {exc}")
            yield
        finally:
            for task in list(bot_tasks.values()):
                if not task.done():
                    task.cancel()
            bot_tasks.clear()
            if email_svc is not None:
                try:
                    email_svc.shutdown()
                except Exception as exc:  # noqa: BLE001
                    log(f"почта: ошибка остановки: {exc}")
            # ffmpeg кинозала не должен пережить сервер: процессы-сироты
            # продолжали бы читать фильм с диска.
            if cinema_streams is not None:
                try:
                    cinema_streams.stop_all("остановка сервера")
                except Exception as exc:  # noqa: BLE001
                    log(f"кинозал: ошибка остановки ffmpeg: {exc}")
            close_upnp_on_shutdown()
            if lan_vpn is not None:
                try:
                    lan_vpn.shutdown("lifespan")
                except Exception as exc:  # noqa: BLE001
                    log(f"LAN: ошибка остановки при закрытии сервера: {exc}")

    app = FastAPI(
        title=APP_TITLE,
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    # CORS нужен участнику, чья страница открыта не с сервера комнаты:
    # он скачивает файл и тянет видео прямо с этого сервера.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "HEAD", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=[
            "Content-Disposition",
            "Content-Length",
            "Content-Range",
            "Accept-Ranges",
        ],
    )

    if not STATIC_DIR.is_dir():
        raise RuntimeError(f"Не найдена папка со статикой: {STATIC_DIR}")

    @app.middleware("http")
    async def static_perf(request: Request, call_next: Any) -> Response:
        """Сжатие и кэш статики (см. static_gzip_payload / static_cache_control)."""
        path = request.url.path
        if request.method not in ("GET", "HEAD") or not path.startswith("/static/"):
            return await call_next(request)
        accepts_gzip = "gzip" in request.headers.get("accept-encoding", "").lower()
        if accepts_gzip:
            payload = static_gzip_payload(path)
            if payload is not None:
                media_type, packed = payload
                headers = {
                    "content-encoding": "gzip",
                    "vary": "accept-encoding",
                    "cache-control": static_cache_control(path),
                }
                body = b"" if request.method == "HEAD" else packed
                return Response(content=body, media_type=media_type, headers=headers)
        response = await call_next(request)
        response.headers.setdefault("cache-control", static_cache_control(path))
        response.headers.setdefault("vary", "accept-encoding")
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    async def run_blocking(func: Any, *args: Any) -> Any:
        """UPnP/LAN-запросы (SSDP/SOAP, процессы) выполняются вне event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, func, *args)

    # ---------------------------- HTTP ------------------------------------ #
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        icon_path = STATIC_DIR / "icon.ico"
        if icon_path.is_file():
            return FileResponse(icon_path, media_type="image/x-icon")
        return Response(status_code=204)

    @app.get("/api/version")
    async def api_version() -> JSONResponse:
        """Текущая версия и последняя доступная (для бейджа в главном меню)."""
        return JSONResponse(version_payload())

    # ------------------------ Обновление приложения ------------------------ #
    def update_module() -> Any:
        """Модуль автообновления или 503, если он не загрузился."""
        if updater is None:
            raise HTTPException(
                status_code=503,
                detail="Обновление недоступно: "
                + (UPDATER_IMPORT_ERROR or "модуль не загружен"),
            )
        return updater

    def update_download_dir() -> Path:
        """Куда скачивается установщик: updates в каталоге данных."""
        return data_dir() / UPDATES_DIR_NAME

    _update_auto_lock = threading.Lock()
    _update_auto_started = False

    def start_update_check(module: Any) -> None:
        """Первая проверка релиза — в фоне, чтобы не тормозить старт программы."""
        nonlocal _update_auto_started
        with _update_auto_lock:
            if _update_auto_started:
                return
            _update_auto_started = True

        def worker() -> None:
            try:
                module.check(APP_VERSION, True)
            except Exception as exc:  # noqa: BLE001 - сеть может быть недоступна
                log("Обновление: фоновая проверка не удалась: %s" % exc)

        threading.Thread(
            target=worker, name="garnyds-update-check", daemon=True
        ).start()

    @app.get("/api/update/status")
    async def api_update_status() -> JSONResponse:
        """Состояние обновления; при первом обращении запускает фоновую проверку."""
        module = update_module()
        start_update_check(module)
        return JSONResponse(module.status(APP_VERSION))

    @app.post("/api/update/check")
    async def api_update_check(request: Request) -> JSONResponse:
        """Свежая проверка релиза GitHub (сеть — вне event loop)."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Проверять обновление может только хост"
            )
        module = update_module()
        data = await run_blocking(module.check, APP_VERSION, True)
        return JSONResponse(data)

    @app.post("/api/update/install")
    async def api_update_install(request: Request) -> JSONResponse:
        """Скачивает установщик в фоне и запускает его после закрытия окна."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Устанавливать обновление может только хост"
            )
        module = update_module()
        data = await run_blocking(
            module.install,
            APP_VERSION,
            update_download_dir(),
            run_update_exit_hooks,
            release_single_instance,
        )
        return JSONResponse(data)

    @app.get("/api/perf/game-mode")
    async def api_game_mode(force: bool = False) -> JSONResponse:
        """Запущена ли игра: клиент по этому ответу включает экономию ресурсов.

        В браузере и на телефоне ответ означает игру на этом компьютере, поэтому
        клиент использует его только в настольной сборке (pywebview).
        """
        info = await run_blocking(detect_game_mode, bool(force))
        return JSONResponse({"ok": True, **info})

    @app.get("/api/network")
    async def api_network() -> JSONResponse:
        ips = collect_ipv4_addresses()
        certificates = ensure_certificates()
        ipv6 = ipv6_payload(host_port)
        scheme = "https" if certificates else "http"
        return JSONResponse(
            {
                "app": APP_NAME,
                "version": APP_VERSION,
                "hostname": socket.gethostname(),
                "port": host_port,
                "ips": ips,
                "primaryIp": primary_ipv4_address(ips),
                "tunnelIps": tunnel_ipv4_addresses(ips),
                "labels": {ip: describe_ip(ip) for ip in ips},
                # Параллельный IPv6: адрес, ссылка https://[IPv6]:порт/ и
                # признак доступности. IPv4-поля выше не меняются.
                "ipv6": ipv6["address"],
                "ipv6Addresses": ipv6["addresses"],
                "ipv6Available": ipv6["available"],
                "ipv6Supported": ipv6["supported"],
                "ipv6Listening": ipv6["listening"],
                "ipv6ListenError": ipv6["listenError"],
                "ipv6Url": ipv6["url"].replace("https://", f"{scheme}://", 1),
                "scheme": scheme,
                "mode": "host" if host_mode else "guest",
                # Платформа нужна оболочке и проверкам: в APK сервер свой, без
                # Windows-обвязки (брандмауэр, LAN, второй IPv6-слушатель).
                "platform": "android" if IS_ANDROID else ("windows" if os.name == "nt" else sys.platform),
                "mobileShell": IS_ANDROID,
                "peers": room.count_now(),
                "maxPeers": MAX_PEERS,
                "names": room.names_now(),
                "sharePort": files_port,
                "shareFiles": files.count(),
                "shareScheme": "https" if certificates else "http",
                "roomPassword": room.has_password(),
                "upnp": upnp_ctl.status(),
                "stun": stun_payload(),
                "ipStatus": current_ip_status(),
                "security": {
                    "tls": bool(certificates),
                    "tlsMin": TLS_MIN_VERSION,
                    "tlsMax": "TLSv1.3",
                    "maxMessageBytes": MAX_WS_MESSAGE_BYTES,
                    "loginAttempts": LOGIN_FAIL_LIMIT,
                    "loginBanSeconds": LOGIN_BAN_SECONDS,
                    "banned": guard.status()["count"],
                },
            }
        )

    @app.get("/api/room-code")
    async def api_room_code(request: Request) -> JSONResponse:
        """Короткий код комнаты: адрес без открытого IP, новый на каждый запуск.

        ``?address=IP:порт`` — адрес, который показывает интерфейс (внешний
        через UPnP или локальный), ``?refresh=1`` — принудительно новый код.
        Код хранится только в памяти и в конфиг не попадает.
        """
        params = request.query_params
        ip, port = room_code_target(params.get("address") or "", host_port)
        flag = str(params.get("refresh") or "").strip().lower()
        code = room_code_state.code_for(
            ip, port, refresh=flag in {"1", "true", "yes", "on"}
        )
        return JSONResponse(
            {
                "app": APP_NAME,
                "version": APP_VERSION,
                "ok": bool(code),
                "code": code,
                "length": ROOM_CODE_CHARS,
                "address": f"{ip}:{port}",
            }
        )

    @app.get("/api/room-code/decode")
    async def api_room_code_decode(request: Request) -> JSONResponse:
        """Разбор кода комнаты в адрес: только чтение, ничего не запоминает."""
        code = str(request.query_params.get("code") or "").strip()
        decoded = decode_room_code(code)
        if not decoded:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "Код комнаты не распознан — проверьте, что скопировали его целиком",
                },
                status_code=400,
            )
        ip, port = decoded
        return JSONResponse({"ok": True, "ip": ip, "port": port})

    @app.get("/api/config")
    async def api_config_get() -> JSONResponse:
        return JSONResponse(load_config())

    @app.post("/api/config")
    async def api_config_post(payload: Dict[str, Any]) -> JSONResponse:
        clean: Dict[str, Any] = {}
        if "last_code" in payload:
            clean["last_code"] = normalize_last_code(payload.get("last_code"))
        if isinstance(payload.get("last_name"), str):
            clean["last_name"] = clean_peer_name(payload["last_name"])[:MAX_NAME_LENGTH]
        for port_key in ("port",):
            value = payload.get(port_key)
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                clean[port_key] = max(1, min(65535, int(value)))
            elif isinstance(value, str) and value.strip().isdigit():
                clean[port_key] = max(1, min(65535, int(value.strip())))
        if isinstance(payload.get("volume"), (int, float)):
            clean["volume"] = max(0, min(100, int(payload["volume"])))
        if isinstance(payload.get("room_password"), str):
            clean["room_password"] = clean_password(payload["room_password"])
        if "avatar_index" in payload:
            # -1 — «Авто» (сервер выберет случайную аватарку), иначе номер 0..7.
            value = payload.get("avatar_index")
            try:
                number = int(value)
            except (TypeError, ValueError):
                number = -1
            clean["avatar_index"] = number if 0 <= number < AVATAR_COUNT else -1
        return JSONResponse(save_config(clean))

    @app.get("/api/cinema/favorites")
    async def api_cinema_favorites_get() -> JSONResponse:
        """Избранные фильмы каталога: список с диска, общий для всех вкладок."""
        items = load_cinema_favorites()
        return JSONResponse({"ok": True, "items": items, "total": len(items)})

    @app.post("/api/cinema/favorites")
    async def api_cinema_favorites_post(
        payload: Dict[str, Any], request: Request
    ) -> JSONResponse:
        """Заменяет список избранного целиком: писать может только сам хост."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403,
                detail="Избранное можно менять только на компьютере хоста",
            )
        body = payload if isinstance(payload, dict) else {}
        items = save_cinema_favorites(body.get("items"))
        return JSONResponse({"ok": True, "items": items, "total": len(items)})

    def client_is_local(request: Request) -> bool:
        """Пароль комнаты задаёт только сам хост (127.0.0.1 или его сетевой IP)."""
        client = getattr(request, "client", None)
        host = str(getattr(client, "host", "") or "")
        if not host or guard.is_loopback(host):
            return True
        try:
            return host in collect_ipv4_addresses()
        except Exception:  # noqa: BLE001
            return False

    @app.post("/api/room/password")
    async def api_room_password(
        payload: Dict[str, Any], request: Request
    ) -> JSONResponse:
        """Задаёт пароль комнаты (в памяти). Пустая строка — вход без пароля."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403,
                detail="Пароль комнаты можно задать только на компьютере хоста",
            )
        raw = payload.get("password") if isinstance(payload, dict) else None
        password = room.set_password(raw if isinstance(raw, str) else "")
        if password:
            log("пароль комнаты задан: вход только по паролю")
        else:
            log("пароль комнаты снят: вход свободный")
        return JSONResponse({"ok": True, "password": room.has_password()})

    # ------------------------ Почта: приглашения -------------------------- #
    def email_service() -> Any:
        """Сервис почты или 503, если модуль не загрузился (нет cryptography)."""
        if email_svc is None:
            raise HTTPException(
                status_code=503,
                detail="Приглашения по почте недоступны: "
                + (EMAIL_IMPORT_ERROR or "модуль не загружен"),
            )
        return email_svc

    @app.get("/api/email/config")
    async def api_email_config_get() -> JSONResponse:
        """Настройки почты без пароля приложения (только флаг «есть пароль»)."""
        return JSONResponse(email_service().public_config())

    @app.post("/api/email/config")
    async def api_email_config_post(
        payload: Dict[str, Any], request: Request
    ) -> JSONResponse:
        """Сохраняет адрес, пароль приложения (шифруется) и список друзей."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403,
                detail="Настройки почты можно менять только на компьютере хоста",
            )
        service = email_service()
        try:
            data = service.update_settings(payload if isinstance(payload, dict) else {})
        except email_invite.EmailInviteError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
        return JSONResponse(data)

    @app.post("/api/email/test")
    async def api_email_test(request: Request) -> JSONResponse:
        """Проверка входа на SMTP и IMAP (запросы идут вне event loop)."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Проверку почты делает только хост"
            )
        service = email_service()
        try:
            result = await run_blocking(service.test_now)
        except email_invite.EmailInviteError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
        return JSONResponse(result)

    @app.post("/api/email/send")
    async def api_email_send(
        payload: Dict[str, Any], request: Request
    ) -> JSONResponse:
        """Письмо-приглашение другу: код комнаты и пароль (если он задан)."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Приглашения отправляет только хост комнаты"
            )
        service = email_service()
        body = payload if isinstance(payload, dict) else {}
        to_email = str(body.get("to") or "").strip()
        if not to_email:
            return JSONResponse(
                {"ok": False, "error": "Укажите адрес друга из списка"}, status_code=400
            )
        code = normalize_last_code(body.get("code")) or normalize_last_code(
            load_config().get("last_code")
        )
        if not code:
            try:
                ip, port = room_code_target("", host_port)
                code = room_code_state.code_for(ip, port)
            except Exception:  # noqa: BLE001 - код выпустится при создании комнаты
                code = ""
        if not code:
            return JSONResponse(
                {"ok": False, "error": "Код комнаты ещё не готов — создайте комнату"},
                status_code=400,
            )
        raw_secret = body.get("password")
        password = room.password_now()
        if isinstance(raw_secret, str) and raw_secret.strip():
            password = raw_secret.strip()[:64]
        name = clean_peer_name(body.get("name")) or str(
            load_config().get("last_name") or ""
        )
        try:
            result = await run_blocking(
                service.send, to_email, code, password, name
            )
        except email_invite.EmailInviteError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
        return JSONResponse(result)

    @app.post("/api/email/search/start")
    async def api_email_search_start(request: Request) -> JSONResponse:
        """Открывает 10-минутную сессию поиска писем-приглашений."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Поиск приглашений включает только хост"
            )
        service = email_service()
        try:
            data = service.start_search()
        except email_invite.EmailInviteError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
        return JSONResponse(data)

    @app.post("/api/email/search/resume")
    async def api_email_search_resume(request: Request) -> JSONResponse:
        """Продолжает уже открытую сессию (например, после звонка)."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Поиск приглашений включает только хост"
            )
        service = email_service()
        try:
            data = service.start_search(resume=True, silent=True)
        except email_invite.EmailInviteError as exc:
            return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
        return JSONResponse(data)

    @app.post("/api/email/search/stop")
    async def api_email_search_stop(request: Request) -> JSONResponse:
        """Ставит поиск на паузу: время сессии при этом продолжает идти."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Поиск приглашений выключает только хост"
            )
        return JSONResponse(email_service().stop_search())

    @app.get("/api/email/incoming")
    async def api_email_incoming() -> JSONResponse:
        """Найденное приглашение: выдаётся один раз, затем очередь чистится."""
        return JSONResponse(email_service().incoming())

    # ------------------------------ Баны комнаты --------------------------- #
    def bans_payload() -> Dict[str, Any]:
        """Активные баны комнаты: IP, оставшееся время и ник забаненного.

        Список строится по записям хоста (``room.bans_now``) и текущим банам
        ``LoginGuard``: истёкшие записи вычищаются, а баны за неверные пароли
        (там нет ника) показываются без имени.
        """
        meta = room.bans_now()
        active = guard.status().get("banned") or {}
        now = time.time()
        items: List[Dict[str, Any]] = []
        stale: List[str] = []
        for ip, info in meta.items():
            seconds = int(active.get(ip) or 0)
            if not seconds:
                since = float(info.get("since") or now)
                seconds = int(max(0.0, HOST_BAN_SECONDS - (now - since)))
            if seconds <= 0:
                stale.append(ip)
                continue
            items.append(
                {
                    "ip": ip,
                    "seconds": seconds,
                    "name": str(info.get("name") or ""),
                    "peerId": str(info.get("peerId") or ""),
                }
            )
        for ip in stale:
            room.forget_ban(ip)
        known = {item["ip"] for item in items}
        for ip, seconds in active.items():
            if ip in known:
                continue
            items.append({"ip": ip, "seconds": int(seconds or 0), "name": "", "peerId": ""})
        items.sort(key=lambda item: -int(item["seconds"] or 0))
        return {"ok": True, "banned": items, "count": len(items)}

    @app.get("/api/bans")
    async def api_bans(request: Request) -> JSONResponse:
        """Список банов видит только хост комнаты (окно «Баны»)."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Список банов видит только хост комнаты"
            )
        return JSONResponse(bans_payload())

    @app.post("/api/bans/unban")
    async def api_bans_unban(
        payload: Dict[str, Any], request: Request
    ) -> JSONResponse:
        """Снимает бан с IP: участник может сразу подключиться к комнате снова."""
        if not client_is_local(request):
            raise HTTPException(
                status_code=403, detail="Разбанить может только хост комнаты"
            )
        raw = payload.get("ip") if isinstance(payload, dict) else ""
        ip = str(raw or "").strip()[:64]
        if not ip:
            raise HTTPException(status_code=400, detail="Не указан IP для разбана")
        guard.unban(ip)
        room.forget_ban(ip)
        log("модерация: хост разбанил IP %s" % ip)
        return JSONResponse(bans_payload())


    # -------------------- Виртуальная LAN для игр -------------------------- #
    def lan_status_payload() -> Dict[str, Any]:
        """Состояние виртуальной сети + наличие внешних модулей."""
        if lan_ctl is None:
            return {
                "available": False,
                "enabled": False,
                "error": LAN_IMPORT_ERROR or "Модуль виртуальной LAN недоступен",
                "modules": {
                    "path": "",
                    "exists": False,
                    "files": [],
                    "missing": list(lan_vpn.REQUIRED_FILES) if lan_vpn else [],
                    "ready": False,
                    "exe": {},
                },
                "exe": {"path": "", "found": False, "source": "", "saved": ""},
                "relay": {},
            }
        data = lan_ctl.status()
        data["available"] = True
        # Состояние комнаты (кто хост, есть ли сеть) приходит через welcome и
        # lan_state: локальный статус этого компьютера — не правда о хосте.
        return data

    async def broadcast_lan_state() -> None:
        """Рассылает комнате состояние виртуальной сети и адреса участников."""
        ips_now = room.lan_ips_now()
        if lan_ctl is not None:
            known = [str(ip or "").strip() for ip in ips_now.values()]
            known = [ip for ip in known if ip]
            # Пустой список при включении LAN — не повод стирать уже известные
            # адреса: иначе ретранслятор хоста оставался без целей и его
            # broadcast (лобби игры) не уходил никому.
            if known:
                lan_ctl.set_room_ips(known)
        payload = {
            "type": "lan_state",
            "lan": lan_ctl.summary() if lan_ctl is not None else {},
            "ips": ips_now,
        }
        for other_ws in (await room.everyone()).values():
            await _safe_send(other_ws, payload)

    @app.get("/api/lan/status")
    async def api_lan_status() -> JSONResponse:
        """Наличие lan_modules, состояние координатора и прогресс загрузки."""
        return JSONResponse(lan_status_payload())

    @app.post("/api/lan/pick-exe")
    async def api_lan_pick_exe() -> JSONResponse:
        """Системный диалог выбора wireguard.exe; путь сохраняется в config.json."""
        if lan_vpn is None:
            raise HTTPException(status_code=503, detail="Модуль виртуальной LAN недоступен")
        chosen = await run_blocking(lan_vpn.ask_wireguard_exe)
        path = str(chosen or "").strip()
        if not path:
            return JSONResponse(
                {
                    "ok": False,
                    "cancelled": True,
                    "exe": lan_vpn.wireguard_exe_state(),
                    "modules": lan_vpn.module_state(),
                    "status": lan_status_payload(),
                }
            )
        saved = await run_blocking(lan_vpn.set_exe_path, path)
        if not saved:
            raise HTTPException(
                status_code=400, detail="Файл wireguard.exe не найден по указанному пути"
            )
        save_config({"wireguard_exe": saved})
        log("LAN: wireguard.exe выбран вручную: %s" % saved)
        return JSONResponse(
            {
                "ok": True,
                "path": saved,
                "exe": lan_vpn.wireguard_exe_state(),
                "modules": lan_vpn.module_state(),
                "status": lan_status_payload(),
            }
        )

    @app.post("/api/lan/exe-path")
    async def api_lan_exe_path(payload: Dict[str, Any]) -> JSONResponse:
        """Сохраняет (или сбрасывает) ручной путь к wireguard.exe без диалога."""
        if lan_vpn is None:
            raise HTTPException(status_code=503, detail="Модуль виртуальной LAN недоступен")
        raw = payload.get("path") if isinstance(payload, dict) else ""
        text = str(raw or "").strip()
        saved = await run_blocking(lan_vpn.set_exe_path, text)
        if text and not saved:
            raise HTTPException(
                status_code=400, detail="Файл wireguard.exe не найден по указанному пути"
            )
        save_config({"wireguard_exe": saved})
        if saved:
            log("LAN: путь к wireguard.exe сохранён: %s" % saved)
        else:
            log("LAN: ручной путь к wireguard.exe сброшен")
        return JSONResponse(
            {
                "ok": True,
                "path": saved,
                "exe": lan_vpn.wireguard_exe_state(),
                "modules": lan_vpn.module_state(),
                "status": lan_status_payload(),
            }
        )

    @app.post("/api/lan/toggle")
    async def api_lan_toggle(payload: Dict[str, Any], request: Request) -> JSONResponse:
        """Тумблер «Виртуальная LAN»: хост поднимает сервер, гость — клиент."""
        if lan_ctl is None or lan_vpn is None:
            raise HTTPException(status_code=503, detail="Модуль виртуальной LAN недоступен")
        is_local = client_is_local(request)
        enabled = bool(payload.get("enabled")) if isinstance(payload, dict) else False
        if not enabled:
            if not is_local:
                # Удалённый участник не должен гасить туннель на компьютере хоста.
                raise HTTPException(
                    status_code=403,
                    detail="Выключить виртуальную LAN может только хост",
                )
            result = await run_blocking(lan_ctl.disable, "api-toggle")
            await broadcast_lan_state()
            return JSONResponse(
                {"ok": True, "enabled": False, "status": lan_status_payload(), "result": result}
            )
        if not is_local:
            # Включение поднимает службу на этом компьютере — только для хоста.
            raise HTTPException(
                status_code=403,
                detail="Виртуальную LAN включает хост на своём компьютере",
            )
        modules = lan_vpn.module_state()
        if not modules["ready"]:
            # Клиент WireGuard не найден: интерфейс предложит выбрать файл вручную.
            log(
                "LAN: wireguard.exe не найден (искали в PATH, реестре и Program Files)"
            )
            return JSONResponse(
                {
                    "ok": False,
                    "needsFiles": True,
                    "path": modules.get("path", ""),
                    "exe": modules.get("exe") or lan_vpn.wireguard_exe_state(),
                    "modules": modules,
                    "status": lan_status_payload(),
                }
            )
        config_text = payload.get("config") if isinstance(payload, dict) else ""
        if not isinstance(config_text, str):
            config_text = ""
        # Конфиг от хоста комнаты означает «стать участником»: иначе программа
        # участника поднимала бы собственный сервер с адресом 10.10.0.1.
        role = "guest" if config_text.strip() else "host"
        result = await run_blocking(
            lan_ctl.enable,
            role,
            collect_ipv4_addresses(),
            config_text,
        )
        await broadcast_lan_state()
        result["status"] = lan_status_payload()
        # Явный флаг для интерфейса: кнопка «Подключить» и плашка ожидания
        # держатся, пока WireGuard не подтвердил адрес 10.10.0.x.
        result["tunnelReady"] = bool(
            result.get("tunnelReady")
            or (result.get("status") or {}).get("tunnelReady")
        )
        return JSONResponse(result)


    @app.get("/api/health")
    async def api_health() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "peers": room.count_now(),
                "files": files.count(),
                "sharePort": files_port,
            }
        )

    # --------------------------- UPnP проброс ----------------------------- #
    @app.get("/api/upnp/status")
    async def api_upnp_status() -> JSONResponse:
        """Текущее состояние автопроброса (без сетевых запросов)."""
        return JSONResponse(upnp_ctl.status())

    @app.post("/api/upnp/open")
    async def api_upnp_open() -> JSONResponse:
        """Создание комнаты: встроенный STUN (UDP 8002) + проброс портов 8000–8002."""
        stun_info = await run_blocking(start_host_stun)
        upnp_ctl.configure(host_port, files_port, int(stun_info.get("port") or 0))
        result = dict(await run_blocking(upnp_ctl.open))
        status = await refresh_ip_status()
        result["ipStatus"] = status
        # Короткие поля для плашки и кнопки «Проверить снова»: интерфейсу
        # не нужно разбирать вложенный ipStatus.
        result["routerStuck"] = bool(status.get("routerStuck"))
        result["externalProbe"] = dict(status.get("externalProbe") or {})
        result["hostStun"] = stun_info
        result["stun"] = stun_payload()
        result["iceServers"] = ice_servers_payload()
        return JSONResponse(result)

    @app.post("/api/upnp/close")
    async def api_upnp_close() -> JSONResponse:
        """Закрытие комнаты: UDP-порт STUN и правила UPnP удаляются."""
        stun_info = await run_blocking(stop_host_stun)
        result = dict(await run_blocking(upnp_ctl.close))
        upnp_ctl.configure(host_port, files_port, 0)
        result["hostStun"] = stun_info
        result["stun"] = stun_payload()
        return JSONResponse(result)

    @app.post("/api/upnp/diagnose")
    async def api_upnp_diagnose() -> JSONResponse:
        """Диагностика автопроброса: шлюзы, WAN-адрес, таблица правил, NAT-PMP."""
        stun_info = host_stun_status()
        upnp_ctl.configure(host_port, files_port, int(stun_info.get("port") or 0))
        report = dict(await run_blocking(upnp_ctl.diagnose))
        ips = await run_blocking(collect_ipv4_addresses)
        report["network"] = {
            "hostname": socket.gethostname(),
            "version": APP_VERSION,
            "port": host_port,
            "sharePort": files_port,
            "ips": ips,
            "mode": "host" if host_mode else "guest",
        }
        return JSONResponse(report)

    # --------------------- STUN: пул и встроенный сервер ------------------- #
    @app.get("/api/stun/servers")
    async def api_stun_servers() -> JSONResponse:
        """Активный список STUN + встроенный сервер хоста + статус IP."""
        return JSONResponse(stun_payload())

    @app.post("/api/stun/servers")
    async def api_stun_servers_save(payload: Dict[str, Any]) -> JSONResponse:
        """Сохраняет пользовательский список STUN в config.json."""
        values = payload.get("servers") if isinstance(payload, dict) else None
        if not isinstance(values, list):
            raise HTTPException(status_code=400, detail="Ожидается список серверов")
        saved = await run_blocking(save_stun_servers, values)
        return JSONResponse(stun_payload(saved))

    @app.post("/api/stun/host/start")
    async def api_stun_host_start() -> JSONResponse:
        """Ручной запуск встроенного STUN-сервера хоста (диагностика)."""
        await run_blocking(start_host_stun)
        return JSONResponse({"host": host_stun_status(), "stun": stun_payload()})

    @app.post("/api/stun/host/stop")
    async def api_stun_host_stop() -> JSONResponse:
        """Остановка встроенного STUN-сервера и освобождение UDP-порта."""
        await run_blocking(stop_host_stun)
        return JSONResponse({"host": host_stun_status(), "stun": stun_payload()})

    @app.get("/api/ip/status")
    async def api_ip_status() -> JSONResponse:
        """Последний результат каскадной проверки «белый/серый IP»."""
        return JSONResponse(current_ip_status())

    @app.post("/api/ip/check")
    async def api_ip_check() -> JSONResponse:
        """Каскад: роутер (UPnP) → пул STUN → «IP не определён»."""
        return JSONResponse(await refresh_ip_status())

    # ------------------------- Раздача файлов ----------------------------- #
    def own_host_addresses() -> set:
        """Адреса этого компьютера: по ним видно «петлю» NAT у файлов.

        Сюда входят адреса интерфейсов ПК и подтверждённый «белый» IP (его
        сообщает роутер и подтверждает внешняя проверка портов). Белый IP нужен:
        когда участник за тем же роутером заходит по публичному адресу (hairpin
        NAT), именно он возвращается как source-адрес его подключения — без него
        петля не распознаётся, и сервер стучится к своему публичному адресу
        (ConnectionRefused), а не к 127.0.0.1.

        «Серый» IP из STUN добавлять нельзя: за общим CGNAT он совпадает у
        разных участников, и адреса других участников ошибочно признавались
        «своими» — вместо их адреса подставлялся 127.0.0.1, файл не скачивался.
        Петлю NAT окончательно ловит счётчик X-GarnyDS-Hop.
        """
        found = {"127.0.0.1", "::1", "localhost"}
        try:
            for address in collect_ipv4_addresses():
                found.add(str(address))
        except Exception:  # noqa: BLE001
            pass
        try:
            for address in collect_ipv6_addresses():
                found.add(str(address))
        except Exception:  # noqa: BLE001
            pass
        try:
            status = current_ip_status()
            if str(status.get("kind") or "") == "white":
                ip = str(status.get("ip") or "").strip()
                if ip:
                    found.add(ip)
        except Exception:  # noqa: BLE001
            pass
        return found

    def own_endpoints() -> set:
        """Пары (адрес, порт) серверов этого компьютера.

        Запрос к такой паре — «петля»: сервер комнаты проксирует файл сам
        себе, соединение висит до таймаута, и у клиента в итоге появляется
        пустой файл. Порты берём оба: и комнаты, и мини-раздатчика.
        """
        ports = {int(p) for p in (host_port, files_port) if p}
        found = set()
        for host in own_host_addresses():
            for port in ports:
                found.add((str(host).strip().lower(), port))
        return found

    def is_own_endpoint(target: str) -> bool:
        """Ссылка ведёт на этот же сервер (loopback или петля NAT)?"""
        try:
            parts = urlsplit(str(target or "").strip())
            host = (parts.hostname or "").strip().lower()
        except ValueError:
            return True
        if not host:
            return True
        try:
            port = int(parts.port or (443 if parts.scheme == "https" else 80))
        except (TypeError, ValueError):
            return True
        return (host, port) in own_endpoints()

    def owner_file_hosts(entry: Dict[str, Any]) -> List[str]:
        """Адреса компьютера владельца: виртуальная LAN, его LAN/VPN, IP.

        Свои адреса здесь не отбрасываются: адрес может совпасть с адресом
        этого роутера (петля NAT), но решение принимает ``owner_file_urls`` —
        он сравнивает пару «адрес + порт» с серверами этого компьютера.

        ``ip_of`` — адрес, с которого пришло WS-соединение; добавляем его всегда,
        кроме случая, когда он равен белому IP хоста (hairpin NAT): тогда это
        адрес самого сервера, а не владельца, и по нему была бы петля.
        """
        peer_id = str(entry.get("peerId") or "")
        candidates: List[str] = [str(room.lan_ips_now().get(peer_id) or "").strip()]
        candidates.extend(str(value).strip() for value in room.hosts_of(peer_id))
        # client_ip — адрес, с которого пришло WS-соединение. При hairpin NAT он
        # равен белому IP хоста (а не владельца) — такой адрес не добавляем,
        # иначе сервер стучался бы сам к себе (петля).
        client_ip = str(room.ip_of(peer_id) or "").strip()
        own_white = str(white_ip_now() or "").strip().lower()
        if client_ip and (not own_white or client_ip.lower() != own_white):
            candidates.append(client_ip)
        hosts: List[str] = []
        for candidate in candidates:
            if not candidate or candidate in hosts:
                continue
            if candidate.lower() in {"0.0.0.0", "::"}:
                continue
            hosts.append(candidate)
        return hosts

    def owner_file_urls(entry: Dict[str, Any], mode: str = "content") -> List[str]:
        """Ссылки на файл у владельца: его сервер комнаты, затем старый раздатчик.

        Основной путь повторяет этот же сервер: ``/api/files/<id>/content|stream``.
        Старый мини-раздатчик (порт из объявления) остаётся вторым вариантом —
        так работают сборки до 3.2.2 и он же выручает, если порт комнаты
        закрыт снаружи. Адреса перебираются по очереди: первая успешная
        попытка и отдаётся клиенту.

        Когда владелец файла — этот же компьютер (адрес совпал с адресом
        роутера — петля NAT), его адреса нельзя ни отбрасывать, ни запрашивать
        по белому IP: роутер не пропустит такое соединение изнутри (нет
        hairpin NAT). Вместо этого подставляем 127.0.0.1 с тем же портом и
        путём — сервер достучится до самого себя по loopback.
        """
        hosts = owner_file_hosts(entry)
        room_port = int(entry.get("roomPort") or 0)
        port = int(entry.get("port") or 0)
        # Приложение для смартфона работает без сертификата: свои ссылки оно
        # объявляет по http, компьютер — по https. Схема берётся у владельца,
        # иначе запрос к APK уходил бы по https и молча падал.
        scheme = "http" if str(entry.get("scheme") or "").lower() == "http" else "https"
        default_port = 80 if scheme == "http" else 443
        loopback: List[str] = []
        remote: List[str] = []
        seen: set[str] = set()
        for raw in hosts:
            host = format_host_for_url(raw)
            if not host:
                continue
            candidates: List[str] = []
            if 0 < room_port < 65536:
                candidates.append(
                    f"{scheme}://{host}:{room_port}/api/files/{entry['id']}/{mode}"
                )
            if 0 < port < 65536:
                path = "media" if mode == "stream" else "download"
                candidates.append(f"{scheme}://{host}:{port}/{path}/{entry['id']}")
            for url in candidates:
                if url in seen:
                    continue
                seen.add(url)
                if not is_own_endpoint(url):
                    remote.append(url)
                    continue
                parts = urlsplit(url)
                loop_url = f"{scheme}://127.0.0.1:{parts.port or default_port}{parts.path}"
                if loop_url not in seen:
                    seen.add(loop_url)
                    loopback.append(loop_url)
        return loopback + remote

    def remote_stream_response(
        remote: Any, method: str, prefix: bytes = b""
    ) -> Response:
        """Отдаёт поток источника клиенту, сохраняя Range/206 и заголовки.

        ``prefix`` — уже прочитанные с начала байты (сниф HLS-манифеста):
        они уходят клиенту первыми, чтобы содержимое потока не потерялось.
        """
        status = int(getattr(remote, "status", 0) or 200)
        headers: Dict[str, str] = {"Access-Control-Allow-Origin": "*"}
        for header in (
            "Content-Type",
            "Content-Length",
            "Content-Range",
            "Content-Disposition",
            "Accept-Ranges",
            "Last-Modified",
            "ETag",
        ):
            value = remote.headers.get(header)
            if value:
                headers[header] = value
        headers.setdefault("Accept-Ranges", "bytes")
        if str(method or "").upper() == "HEAD":
            remote.close()
            return Response(status_code=status, headers=headers)

        relax_stream_timeout(remote, FILE_STREAM_TIMEOUT)
        loop = asyncio.get_running_loop()

        async def stream_body() -> Any:
            try:
                if prefix:
                    yield prefix
                while True:
                    chunk = await loop.run_in_executor(None, remote.read, 262144)
                    if not chunk:
                        break
                    yield chunk
            finally:
                remote.close()

        return StreamingResponse(stream_body(), status_code=status, headers=headers)

    @app.get("/api/files")
    async def api_files_list() -> JSONResponse:
        return JSONResponse(
            {
                "files": files.public(),
                "sharePort": files_port,
                "roomPort": int(host_port or 0),
                "roomFiles": room_files.public(),
                # Кинозал: доступно ли перекодирование (без ffmpeg.exe — нет).
                "cinema": cinema_transcode.status()
                if cinema_transcode is not None
                else {"available": False, "hint": CINEMA_TRANSCODE_IMPORT_ERROR},
            }
        )

    @app.post("/api/files/register")
    async def api_files_register(payload: Dict[str, Any]) -> JSONResponse:
        """Регистрирует реальный путь на диске (файл не копируется)."""
        raw_path = payload.get("path") if isinstance(payload, dict) else None
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise HTTPException(status_code=400, detail="Не указан путь к файлу")
        raw_name = payload.get("name")
        try:
            entry = files.register(
                raw_path.strip(), raw_name if isinstance(raw_name, str) else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = public_file_entry(entry)
        result["sharePort"] = files_port
        result["roomPort"] = int(host_port or 0)
        return JSONResponse(result)

    @app.post("/api/files/upload")
    async def api_files_upload(
        request: Request, name: str = "", fileId: str = "", kind: str = ""
    ) -> JSONResponse:
        """Загрузка фильма кинозала хостом: поток принимается в data_dir/uploads.

        Файлы чата так не отправляются: они остаются в памяти отправителя и
        идут получателю через WS-туннель, поэтому на диск хоста ничего не
        попадает. Эндпоинт принимает только фильм кинозала и только с
        компьютера хоста.
        """
        if kind != "cinema":
            raise HTTPException(
                status_code=403,
                detail="Загрузка на сервер доступна только для фильма кинозала",
            )
        if not client_is_local(request):
            raise HTTPException(
                status_code=403,
                detail="Фильм с компьютера может загрузить только хост комнаты",
            )
        target_dir = uploads_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Нет доступа: {exc}") from exc
        safe_name = clean_file_name(name or "file")
        target = target_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        # Запасной путь для браузера: файл копируется в data_dir/uploads,
        # поэтому перед приёмом проверяем свободное место: иначе диск можно
        # заполнить целиком и приложение перестанет работать.
        try:
            free_space = shutil.disk_usage(str(target_dir)).free
        except OSError:
            free_space = 0
        try:
            expected = max(0, int(request.headers.get("content-length") or 0))
        except (TypeError, ValueError):
            expected = 0
        # Браузерная отправка — только до 512 МБ: копия такого файла ещё
        # помещается на диск хоста. В окне программы перетаскивание идёт по
        # исходному пути и лимита не имеет.
        if expected > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Файл %s больше 512 МБ — через браузер такие не отправляются. "
                    "В окне программы перетащите его ещё раз или выберите через "
                    "скрепку в чате." % human_size(expected)
                ),
            )
        if free_space and expected + upload_free_reserve(free_space) > free_space:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Недостаточно места на диске: файл %s, свободно %s"
                    % (human_size(expected), human_size(free_space))
                ),
            )
        written = 0
        try:
            with open(target, "wb") as handle:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=(
                                "Файл больше 512 МБ — браузерная отправка отменена. "
                                "В окне программы перетащите файл ещё раз."
                            ),
                        )
                    if free_space and written + upload_free_reserve(free_space) > free_space:
                        raise HTTPException(
                            status_code=413,
                            detail="Недостаточно места на диске: загрузка прервана",
                        )
                    handle.write(chunk)
        except HTTPException:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"Не удалось сохранить файл: {exc}") from exc
        if written == 0:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise HTTPException(status_code=400, detail="Получен пустой файл")
        try:
            entry = files.register(str(target), safe_name, file_id=fileId)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = public_file_entry(entry)
        result["sharePort"] = files_port
        result["roomPort"] = int(host_port or 0)
        return JSONResponse(result)

    async def chat_image_owner(request: Request) -> str:
        """Владелец картинки по IP запроса: участник комнаты или сам хост."""
        client = getattr(request, "client", None)
        host = str(getattr(client, "host", "") or "").strip()
        if host.startswith("::ffff:"):
            host = host[len("::ffff:") :]
        if host:
            for pid in (await room.everyone()).keys():
                peer_ip = str(room.ip_of(pid) or "").strip()
                if peer_ip.startswith("::ffff:"):
                    peer_ip = peer_ip[len("::ffff:") :]
                if peer_ip and peer_ip == host:
                    return pid
        if client_is_local(request):
            # Приложение хоста: свой запрос приходит с loopback, даже если
            # участник ещё не успел занять место в списке комнаты.
            return "local"
        return ""

    @app.post("/api/chat/images")
    async def api_chat_images_add(request: Request) -> JSONResponse:
        """Принимает скриншот/картинку из буфера в память сервера комнаты.

        На диск ничего не пишется: байты живут в оперативной памяти, пока
        картинка входит в последние CHAT_IMAGE_LIMIT. Тип определяется по
        сигнатуре содержимого, размер ограничен CHAT_IMAGE_MAX_BYTES.
        """
        owner = await chat_image_owner(request)
        if not owner:
            raise HTTPException(
                status_code=403,
                detail="Картинки может отправлять только участник комнаты",
            )
        try:
            expected = max(0, int(request.headers.get("content-length") or 0))
        except (TypeError, ValueError):
            expected = 0
        if expected > CHAT_IMAGE_MAX_BYTES:
            raise HTTPException(status_code=413, detail=CHAT_IMAGE_TOO_BIG)
        buffer = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            buffer.extend(chunk)
            if len(buffer) > CHAT_IMAGE_MAX_BYTES:
                raise HTTPException(status_code=413, detail=CHAT_IMAGE_TOO_BIG)
        if not buffer:
            raise HTTPException(status_code=400, detail="Получена пустая картинка")
        entry = chat_images.add(
            bytes(buffer),
            owner,
            request.query_params.get("w"),
            request.query_params.get("h"),
        )
        if entry is None:
            raise HTTPException(
                status_code=415,
                detail="Поддерживаются только PNG, JPEG, WebP, GIF и BMP",
            )
        return JSONResponse(
            {
                "imageId": entry["id"],
                "mime": entry["mime"],
                "size": entry["size"],
                "width": entry["width"],
                "height": entry["height"],
            }
        )

    @app.post("/api/chat/images/from-path")
    async def api_chat_images_from_path(
        payload: Dict[str, Any], request: Request
    ) -> Response:
        """Читает картинку с диска этого компьютера в память вкладки.

        Нужно окну программы: при перетаскивании файла из проводника браузер
        не отдаёт его байты. Запрос принимается только от самого компьютера
        (loopback или его сетевой IP), файл лишь читается: на диск ничего не
        пишется, в хранилище картинок ничего не добавляется.
        """
        if not client_is_local(request):
            raise HTTPException(
                status_code=403,
                detail="Картинку с диска можно взять только на этом компьютере",
            )
        raw = payload.get("path") if isinstance(payload, dict) else None
        path_text = str(raw or "").strip()
        if not path_text:
            raise HTTPException(status_code=400, detail="Не указан путь к картинке")
        try:
            target = Path(path_text).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            raise HTTPException(status_code=404, detail="Файл недоступен")
        if not target.is_file():
            raise HTTPException(status_code=400, detail="Это не файл")
        try:
            size = target.stat().st_size
        except OSError:
            raise HTTPException(status_code=404, detail="Файл недоступен")
        if size > CHAT_IMAGE_LOCAL_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Файл больше 64 МБ — пришлите его как файл",
            )
        try:
            data = target.read_bytes()
        except OSError:
            raise HTTPException(status_code=404, detail="Файл недоступен")
        mime = detect_chat_image_mime(data)
        if not mime:
            raise HTTPException(
                status_code=415,
                detail="Файл не является картинкой (PNG, JPEG, WebP, GIF, BMP)",
            )
        return Response(
            content=data,
            media_type=mime,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/chat/images/{image_id}")
    @app.head("/api/chat/images/{image_id}")
    async def api_chat_images_get(image_id: str, request: Request) -> Response:
        """Отдаёт картинку из памяти: без кэша на диске и без «скачать файл»."""
        entry = chat_images.get(image_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Картинка уже недоступна")
        headers = {
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
            "X-Content-Type-Options": "nosniff",
        }
        if request.method == "HEAD":
            headers["Content-Length"] = str(entry["size"])
            return Response(
                status_code=200, media_type=entry["mime"], headers=headers
            )
        return Response(
            content=entry["data"], media_type=entry["mime"], headers=headers
        )

    async def open_any_url(
        targets: List[str],
        forward: Dict[str, str],
        method: str,
        timeout: float,
    ) -> Tuple[Any, str, List[str]]:
        """Открывает ссылки участника параллельно: побеждает первый живой адрес.

        Последовательный перебор плохо кончается: «мёртвый» адрес (закрытый
        порт, петля NAT) держит запрос до полного таймаута, а адресов у
        владельца бывает несколько — клиент в это время видит «файл не
        качается». Здесь все адреса проверяются одновременно, и как только
        один ответил, остальные попытки закрываются.

        Потоки-попытки объявлены daemon: попытка к недоступному адресу не
        должна удерживать завершение программы.
        """
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        winner = threading.Event()

        def worker(target: str) -> None:
            try:
                remote = open_peer_url(
                    target, timeout=timeout, headers=forward, method=method
                )
            except Exception as exc:  # noqa: BLE001
                log("файлы: адрес %s не ответил (%r)" % (target, exc))
                loop.call_soon_threadsafe(queue.put_nowait, (target, None, exc))
                return
            if winner.is_set():
                try:
                    remote.close()
                except Exception:  # noqa: BLE001
                    pass
                return
            loop.call_soon_threadsafe(queue.put_nowait, (target, remote, None))

        for target in targets:
            threading.Thread(target=worker, args=(target,), daemon=True).start()

        failures: List[str] = []
        deadline = time.monotonic() + timeout
        try:
            for _ in range(len(targets)):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    target, remote, exc = await asyncio.wait_for(
                        queue.get(), remaining
                    )
                except asyncio.TimeoutError:
                    break
                if remote is not None:
                    return remote, target, failures
                failures.append(f"{target} -> {exc}")
        finally:
            winner.set()
            # Побеждённые попытки могли успеть открыть соединение — закрываем,
            # чтобы не держать сокеты до конца жизни процесса.
            while True:
                try:
                    _target, extra, _exc = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if extra is None:
                    continue
                try:
                    extra.close()
                except Exception:  # noqa: BLE001
                    pass
        return None, "", failures

    def parse_byte_range(value: str, total: int) -> Tuple[int, Optional[int], bool]:
        """Разбирает Range: (смещение, длина, допустим ли запрос).

        Нужен резервному пути: владелец читает файл с этого смещения, поэтому
        перемотка в кинозале работает и через туннель. Пустой или непонятный
        заголовок означает «весь файл».
        """
        raw = str(value or "").strip().lower()
        if not raw.startswith("bytes="):
            return 0, None, True
        spec = raw[len("bytes=") :].split(",")[0].strip()
        start_text, sep, end_text = spec.partition("-")
        if not sep:
            return 0, None, True
        try:
            if not start_text:
                suffix = int(end_text)
                if suffix <= 0 or total <= 0:
                    return 0, None, True
                start = max(0, total - suffix)
                return start, total - start, True
            start = int(start_text)
            end = int(end_text) if end_text else (total - 1 if total else 0)
        except (TypeError, ValueError):
            return 0, None, True
        if start < 0 or (total and start >= total):
            return 0, None, False
        if total:
            end = min(end, total - 1)
        if end < start:
            return 0, None, False
        return start, end - start + 1, True

    async def open_owner_file(
        shared: Dict[str, Any],
        mode: str,
        forward: Dict[str, str],
        method: str,
        timeout: float,
        hops: int = 0,
    ) -> Tuple[Any, str, List[str]]:
        """Открывает файл у владельца прямым путём (его адреса и порты)."""
        targets = owner_file_urls(shared, mode)
        if not targets:
            log(
                "файлы: у «%s» отправителя %s нет доступных адресов (петля NAT)"
                % (shared.get("name"), shared.get("peerId"))
            )
            return None, "", []
        headers = dict(forward or {})
        headers["X-GarnyDS-Hop"] = str(int(hops) + 1)
        log(
            "файлы: «%s» у участника %s, адреса: %s"
            % (shared.get("name"), shared.get("peerId"), ", ".join(targets))
        )
        return await open_any_url(targets, headers, method, timeout)

    # Задачи фоновых уведомлений file_stop: держим ссылки, чтобы их не собрал GC.
    _fileStopTasks: set = set()

    async def notify_file_stop(owner: str, ticket: str, reason: str) -> None:
        """Просит владельца файла прекратить чтение: передача уже закрыта.

        Раньше владелец узнавал об этом сам по ответу сервера и продолжал
        слать куски в никуда — в журнале копились тысячи отказов.
        """
        try:
            owner_ws = await room.get(owner)
            if owner_ws is not None:
                await _safe_send(
                    owner_ws,
                    {"type": "file_stop", "ticket": ticket, "reason": reason[:32]},
                )
        except Exception:  # noqa: BLE001 - закрытие передачи не должно падать
            pass

    def spawn_file_stop(owner: str, ticket: str, reason: str) -> None:
        """Отправляет file_stop фоном: можно звать из finally потока ответа."""
        try:
            task = asyncio.create_task(notify_file_stop(owner, ticket, reason))
        except RuntimeError:
            return
        _fileStopTasks.add(task)
        task.add_done_callback(_fileStopTasks.discard)

    async def stop_file_tunnel(ticket: str, reason: str = "done") -> None:
        """Закрывает туннель и уведомляет владельца, что куски больше не нужны."""
        tunnel = file_tunnels.take(ticket)
        if tunnel is None:
            return
        await notify_file_stop(str(tunnel.get("peerId") or ""), ticket, reason)

    async def prepare_file_tunnel(
        shared: Dict[str, Any],
        offset: int,
        length: Optional[int],
    ) -> Tuple[Dict[str, Any], bytes]:
        """Просит владельца отдать файл потоком через WS и ждёт первый кусок.

        Порты владельца могут быть закрыты снаружи, но исходящее соединение с
        комнатой открыто — по нему файл и идёт. Пока не пришёл первый кусок,
        ответ клиенту ещё можно заменить понятной ошибкой.
        """
        file_id = shared["id"]
        owner = str(shared["peerId"])
        owner_ws = await room.get(owner)
        if owner_ws is None:
            log(
                "файлы: туннель «%s» — владелец %s не найден в комнате"
                % (shared.get("name"), owner)
            )
            room_files.drop_peer(owner)
            raise HTTPException(status_code=410, detail="Отправитель покинул комнату")
        tunnel = file_tunnels.open(
            file_id,
            owner,
            offset,
            length,
            total=int(shared.get("size") or 0),
            name=str(shared.get("name") or ""),
        )
        if tunnel is None:
            log(
                "файлы: туннель «%s» — превышен лимит одновременных передач"
                % shared.get("name")
            )
            raise HTTPException(
                status_code=503,
                detail="Слишком много одновременных передач — повторите через минуту",
            )
        asked = {
            "type": "file_need",
            "ticket": tunnel["id"],
            "fileId": file_id,
            "offset": int(offset or 0),
            "length": 0 if length is None else int(length),
            "size": int(shared.get("size") or 0),
        }
        if not await _safe_send(owner_ws, asked):
            log(
                "файлы: туннель «%s» — не отправить file_need владельцу %s (WS не готов)"
                % (shared.get("name"), owner)
            )
            file_tunnels.close(tunnel["id"])
            raise HTTPException(
                status_code=502,
                detail="Соединение с отправителем потеряно: передайте файл повторно",
            )
        log(
            "файлы: туннель для «%s» (offset %d)"
            % (shared.get("name"), int(offset or 0))
        )
        try:
            first = await asyncio.wait_for(tunnel["queue"].get(), FILE_TUNNEL_TIMEOUT)
        except asyncio.TimeoutError:
            file_tunnels.close(tunnel["id"])
            spawn_file_stop(owner, tunnel["id"], "timeout")
            log(
                "файлы: туннель «%s» — владелец не ответил за %.0f с"
                % (shared.get("name"), FILE_TUNNEL_TIMEOUT)
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    "Компьютер отправителя не отвечает через сервер комнаты: "
                    "он закрыл окно или потерял сеть — попросите передать файл заново"
                ),
            ) from None
        if not first:
            error = tunnel.get("error") or "файл недоступен на компьютере отправителя"
            file_tunnels.close(tunnel["id"])
            spawn_file_stop(owner, tunnel["id"], "error")
            log("файлы: туннель «%s» не начался: %s" % (shared.get("name"), error))
            raise HTTPException(
                status_code=502,
                detail="Сервер комнаты не смог получить файл: %s" % error,
            )
        return tunnel, first

    def tunnel_headers(
        shared: Dict[str, Any], mode: str, offset: int, length: Optional[int]
    ) -> Tuple[Dict[str, str], int]:
        """Заголовки потока из туннеля: те же Range/206, что и у прямого пути."""
        total = int(shared.get("size") or 0)
        headers: Dict[str, str] = {
            "Cache-Control": "no-store",
            "Accept-Ranges": "bytes",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": (
                "Content-Length, Content-Range, Accept-Ranges"
            ),
            "X-GarnyDS-Relay": "ws",
        }
        if mode == "stream":
            headers["Content-Type"] = media_type_for(str(shared.get("name") or ""), "")
        else:
            headers["Content-Type"] = "application/octet-stream"
            safe_name = re.sub(
                r"[^A-Za-z0-9._ ()-]", "_", str(shared.get("name") or "file")
            )
            headers["Content-Disposition"] = (
                'attachment; filename="%s"' % (safe_name or "file")
            )
        status = 200
        if total > 0:
            left = max(0, total - int(offset or 0))
            if length is not None:
                left = min(left, max(0, int(length)))
            if int(offset or 0) > 0 or left < total:
                headers["Content-Range"] = "bytes %d-%d/%d" % (
                    int(offset or 0),
                    int(offset or 0) + max(0, left - 1),
                    total,
                )
                status = 206
            headers["Content-Length"] = str(left)
        return headers, status

    async def tunnel_stream_response(
        shared: Dict[str, Any],
        mode: str,
        request: Request,
        offset: int,
        length: Optional[int],
    ) -> Response:
        """Отдаёт клиенту поток из туннеля (на диск ничего не пишется).

        Пробный запрос HEAD туннель не открывает: он берёт только заголовки
        (размер, Range, тип). Раньше HEAD поднимал передачу, сразу её закрывал
        и владелец продолжал слать куски в никуда.
        """
        headers, status = tunnel_headers(shared, mode, offset, length)
        if str(request.method or "").upper() == "HEAD":
            return Response(status_code=status, headers=headers)
        tunnel, first = await prepare_file_tunnel(shared, offset, length)
        ticket = tunnel["id"]
        name = str(shared.get("name") or "")
        owner = str(tunnel.get("peerId") or shared.get("peerId") or "")

        async def stream_body() -> Any:
            sent = 0
            chunk: Any = first
            try:
                while chunk:
                    yield chunk
                    sent += len(chunk)
                    if length is not None and sent >= length:
                        break
                    try:
                        chunk = await asyncio.wait_for(
                            tunnel["queue"].get(), FILE_TUNNEL_IDLE
                        )
                    except asyncio.TimeoutError:
                        log(
                            "файлы: туннель «%s» прерван — владелец замолчал" % name
                        )
                        break
                if tunnel.get("error"):
                    log("файлы: туннель «%s»: %s" % (name, tunnel["error"]))
            finally:
                file_tunnels.close(ticket)
                # Получатель уже получил своё (или ушёл): просим владельца
                # остановить чтение, чтобы он не слал куски в закрытую передачу.
                spawn_file_stop(owner, ticket, "done")
                log("файлы: туннель «%s» завершён (%s)" % (name, human_size(sent)))

        return StreamingResponse(stream_body(), status_code=status, headers=headers)

    @app.api_route("/api/files/{file_id}/{mode}", methods=["GET", "HEAD"])
    async def api_files_fetch(file_id: str, mode: str, request: Request) -> Response:
        """Файл комнаты: с этого диска или потоком с компьютера отправителя.

        Ссылка всегда ведёт на сервер комнаты, поэтому «чужие» адреса из
        приглашения больше не участвуют и 404 не возникает. Если файл лежит
        на этом компьютере — отдаём его напрямую (Range/206), иначе тянем поток
        с раздатчика владельца. Байты на диск сервера не записываются.

        Третий путь — резервный: когда компьютер отправителя недоступен
        напрямую (закрытые порты, другая VPN), файл идёт потоком через
        WebSocket комнаты. Копий на диске хоста и там нет.
        """
        if mode not in {"content", "stream"}:
            raise HTTPException(status_code=404, detail="Неизвестный тип файла")
        forward: Dict[str, str] = {}
        for header in ("Range", "If-Range"):
            value = request.headers.get(header)
            if value:
                forward[header] = value[:512]
        # Петля NAT: запрос к «компьютеру отправителя» вернулся на этот же
        # сервер (внешний IP участника = адрес этого роутера). Счётчик
        # переходов не даёт проксировать бесконечно и висесть до таймаута.
        try:
            hops = int(request.headers.get("x-garnyds-hop") or 0)
        except (TypeError, ValueError):
            hops = 0
        if hops >= 2:
            log(
                "файлы: петля NAT для «%s» — запрос вернулся на этот же сервер"
                % (file_id,)
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    "Файл лежит на этом компьютере, но недоступен: "
                    "откройте его заново или передайте файл повторно"
                ),
            )
        entry = files.get(file_id)
        if entry is not None:
            path = Path(str(entry.get("path") or ""))
            if not path.is_file():
                files.forget(file_id)
            elif mode == "stream":
                return FileResponse(
                    path,
                    media_type=media_type_for(entry["name"], entry["path"]),
                    headers={
                        "Cache-Control": "no-store",
                        "Accept-Ranges": "bytes",
                        "Access-Control-Allow-Origin": "*",
                        "Access-Control-Expose-Headers": (
                            "Content-Length, Content-Range, Accept-Ranges"
                        ),
                    },
                )
            else:
                return FileResponse(
                    path,
                    media_type="application/octet-stream",
                    filename=entry["name"],
                    headers={
                        "Cache-Control": "no-store",
                        "Access-Control-Allow-Origin": "*",
                    },
                )
        shared = room_files.get(file_id)
        if shared is None:
            raise HTTPException(status_code=404, detail="Файл не найден")
        if await room.get(shared["peerId"]) is None:
            room_files.drop_peer(shared["peerId"])
            raise HTTPException(status_code=410, detail="Отправитель покинул комнату")
        total = int(shared.get("size") or 0)
        offset, length, range_ok = parse_byte_range(
            request.headers.get("range") or "", total
        )
        if not range_ok:
            raise HTTPException(
                status_code=416,
                detail="Запрошенный диапазон недоступен",
                headers={"Content-Range": "bytes */%d" % total},
            )
        # Владелец умеет отдавать файл по WS (новая сборка) — значит при
        # закрытых портах файл всё равно дойдёт до получателя.
        tunnel_ready = bool(shared.get("tunnel"))
        if tunnel_ready and room_files.direct_is_down(file_id):
            log(
                "файлы: «%s» — прямой путь уже не работал, сразу туннель WS"
                % shared.get("name")
            )
            return await tunnel_stream_response(shared, mode, request, offset, length)
        targets = owner_file_urls(shared, mode)
        if not targets:
            log(
                "файлы: у «%s» отправителя %s нет доступных адресов (петля NAT)"
                % (shared.get("name"), shared.get("peerId"))
            )
            if tunnel_ready:
                return await tunnel_stream_response(
                    shared, mode, request, offset, length
                )
            raise HTTPException(
                status_code=502,
                detail=(
                    "Компьютер отправителя за этим же роутером: "
                    "файл недоступен, передайте его повторно"
                ),
            )

        # Прокси-запрос помечается: счётчик переходов показывает, что запрос
        # ходит по кругу (петля NAT), и второй проход сразу получает 502.
        forward["X-GarnyDS-Hop"] = str(hops + 1)
        log(
            "файлы: «%s» у участника %s, адреса: %s"
            % (
                shared.get("name"),
                shared.get("peerId"),
                ", ".join(targets),
            )
        )

        # Резерв есть — не ждём «мёртвый» адрес полный таймаут, а быстрее
        # переходим на поток через комнату.
        timeout = FILE_DIRECT_FAST_TIMEOUT if tunnel_ready else FILE_PROXY_TIMEOUT
        remote, opened_from, failures = await open_any_url(
            targets, forward, request.method.upper(), timeout
        )
        if remote is None:
            # Пробный HEAD не считается отказом прямого пути: плеер браузера
            # шлёт его перед воспроизведением, и после этого обычный GET ещё
            # мог бы пройти напрямую.
            if request.method.upper() != "HEAD":
                room_files.note_direct(file_id, False)
            log(
                "файлы: не удалось получить «%s» у участника %s; попытки: %s"
                % (
                    shared.get("name"),
                    shared.get("peerId"),
                    "; ".join(failures) or "нет ответа",
                )
            )
            if tunnel_ready:
                log(
                    "файлы: «%s» — прямой путь не ответил, включаю туннель WS"
                    % shared.get("name")
                )
                return await tunnel_stream_response(
                    shared, mode, request, offset, length
                )
            raise HTTPException(
                status_code=502,
                detail=(
                    "Компьютер отправителя недоступен: "
                    f"{(failures[-1] if failures else 'нет ответа')[:300]}"
                ),
            ) from None
        room_files.note_direct(file_id, True)
        log(
            "файлы: «%s» отдаётся с %s (статус %s)"
            % (
                shared.get("name"),
                opened_from,
                getattr(remote, "status", "?"),
            )
        )
        return remote_stream_response(remote, request.method)

    # ---------------------- Кинозал: прокси видео -------------------------- #
    @app.api_route("/api/media/proxy", methods=["GET", "HEAD"])
    async def api_media_proxy(request: Request, src: str = "") -> Response:
        """Проксирует видео с http-раздатчиков (обход mixed content) и Range.

        Браузер, открывший комнату по https, не может загрузить http-видео
        напрямую. Прокси тянет поток с локального раздатчика отправителя или
        из интернета и передаёт клиенту 206 Partial Content с ``Content-Range``,
        поэтому перемотка локальных файлов работает и в браузере, и в .exe.
        """
        target = str(src or "").strip()
        if not target.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Некорректная ссылка на видео")
        if len(target) > 2048:
            raise HTTPException(status_code=400, detail="Слишком длинная ссылка")
        forward: Dict[str, str] = {}
        for header in ("Range", "If-Range"):
            value = request.headers.get(header)
            if value:
                forward[header] = value[:512]
        if request.headers.get("x-garnyds-hop") and is_own_endpoint(target):
            log(f"кинозал: петля NAT для источника {target}")
            raise HTTPException(
                status_code=502,
                detail="Источник видео — этот же компьютер: файл недоступен",
            )
        try:
            hops = int(request.headers.get("x-garnyds-hop") or 0)
        except (TypeError, ValueError):
            hops = 0
        if hops >= 2:
            log(f"кинозал: петля NAT для источника {target}")
            raise HTTPException(
                status_code=502,
                detail="Источник видео — этот же компьютер: файл недоступен",
            )
        forward["X-GarnyDS-Hop"] = str(hops + 1)

        def open_remote() -> Any:
            return open_peer_url(target, timeout=20, headers=forward, method="GET")

        log(f"кинозал: проксирую источник {target}")
        loop = asyncio.get_running_loop()
        try:
            remote = await loop.run_in_executor(None, open_remote)
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: источник недоступен ({target}): {exc}")
            raise HTTPException(
                status_code=502, detail=f"Источник видео недоступен: {exc}"
            ) from exc
        log(
            "кинозал: источник открыт %s (статус %s)"
            % (target, getattr(remote, "status", "?"))
        )
        return remote_stream_response(remote, request.method)

    @app.post("/api/client-log")
    async def api_client_log(payload: Dict[str, Any]) -> JSONResponse:
        """Журнал из окна программы: почему не играет фильм или не идёт файл.

        Без этих строк причина «чёрного экрана» не видна: код ошибки
        ``<video>``, MIME и адрес потока остаются в браузере.
        """
        text = ""
        if isinstance(payload, dict):
            text = str(payload.get("message") or "")
        text = " ".join(text.split())[:500]
        if text:
            log(f"клиент: {text}")
        return JSONResponse({"ok": True})

    # ------------------ Кинозал: интернет-ссылки (yt-dlp) ------------------ #
    # Ссылка на страницу (YouTube, Rutube, VK) превращается в прямой поток,
    # поэтому у всех участников играет один и тот же <video>, а не чужой экран.
    cinema_resolve_cache: Dict[str, Dict[str, Any]] = {}
    cinema_stream_headers: Dict[str, Dict[str, str]] = {}
    # Заголовки конкретного фильма по контексту ctx: у разных фильмов на одном
    # CDN разные подписи (Referer/Cookie), общий заголовок хоста их затирает.
    cinema_ctx_headers: Dict[str, Dict[str, str]] = {}
    cinema_header_names = {
        "referer": "Referer",
        "origin": "Origin",
        "user-agent": "User-Agent",
        "cookie": "Cookie",
    }

    def cinema_new_ctx() -> str:
        """Короткий случайный ключ контекста заголовков одного фильма."""
        return secrets.token_hex(8)

    def cinema_store_headers(stream_url: str, raw_headers: Any, ctx: str = "") -> None:
        """Запоминает Referer/Cookie потока: без них CDN отдаёт 403."""
        host = (urlsplit(stream_url).netloc or "").lower()
        if not host or not isinstance(raw_headers, dict):
            return
        stored: Dict[str, str] = {}
        for name, value in raw_headers.items():
            key = cinema_header_names.get(str(name or "").strip().lower())
            if key and value:
                stored[key] = str(value)[:2048]
        if not stored:
            return
        cinema_stream_headers[host] = stored
        mark = str(ctx or "").strip()[:64]
        if mark:
            cinema_ctx_headers[mark] = stored
            while len(cinema_ctx_headers) > CINEMA_PROXY_CTX_MAX:
                cinema_ctx_headers.pop(next(iter(cinema_ctx_headers)), None)

    def cinema_headers_for(target: str, ctx: str = "") -> Dict[str, str]:
        parts = urlsplit(target)
        host = (parts.netloc or "").lower()
        mark = str(ctx or "").strip()[:64]
        stored = cinema_ctx_headers.get(mark) if mark else None
        headers: Dict[str, str] = dict(stored or cinema_stream_headers.get(host) or {})
        headers.setdefault("User-Agent", CINEMA_USER_AGENT)
        if "Referer" not in headers and parts.scheme and host:
            headers["Referer"] = f"{parts.scheme}://{host}/"
        return headers

    def cinema_extract(target: str) -> Dict[str, Any]:
        """yt-dlp: разбирает страницу и возвращает прямой поток (вне event loop)."""
        import yt_dlp  # локальный импорт: модуль нужен только интернет-ссылкам

        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "nocheckcertificate": True,
            # Кэш yt-dlp не пишется рядом со сборкой (onedir: dist\GarnyDS).
            "cachedir": False,
            "socket_timeout": 20,
            "retries": 2,
            "extractor_retries": 2,
            "format": "best[ext=mp4]/best",
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(target, download=False)
        return info if isinstance(info, dict) else {}

    def cinema_probe_direct(target: str) -> str:
        """Проверяет, отдаёт ли адрес видео напрямую (поток без расширения)."""
        try:
            with open_peer_url(
                target,
                timeout=15,
                headers={"User-Agent": CINEMA_USER_AGENT},
                method="HEAD",
            ) as response:
                content_type = str(response.headers.get("Content-Type") or "").lower()
        except Exception:  # noqa: BLE001
            return ""
        if content_type.startswith(("video/", "audio/", "application/octet-stream")):
            return content_type
        if "mpegurl" in content_type:
            return content_type
        return ""

    @app.api_route("/api/cinema/resolve", methods=["GET", "POST"])
    async def api_cinema_resolve(request: Request, url: str = "") -> JSONResponse:
        """Прямая ссылка на файл отдаётся как есть, страница — через yt-dlp."""
        target = str(url or "").strip()
        if not target and request.method.upper() == "POST":
            try:
                payload = await request.json()
            except Exception:  # noqa: BLE001
                payload = None
            if isinstance(payload, dict):
                target = str(payload.get("url") or "").strip()
        if not target.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Нужна http/https ссылка на видео")
        if len(target) > CINEMA_URL_MAX:
            raise HTTPException(status_code=400, detail="Слишком длинная ссылка")
        cached = cinema_resolve_cache.get(target)
        if cached and time.time() - float(cached.get("at") or 0) < CINEMA_RESOLVE_TTL:
            return JSONResponse(cached["data"])

        stream = ""
        protocol = ""
        title = ""
        duration = 0.0
        headers: Any = {}
        if cinema_looks_direct(target):
            stream = target
            title = urlsplit(target).path.rsplit("/", 1)[-1]
        else:
            try:
                import yt_dlp  # noqa: F401
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=503,
                    detail="На сервере нет yt-dlp: выполните pip install yt-dlp",
                ) from exc
            try:
                info = await asyncio.wait_for(
                    run_blocking(cinema_extract, target),
                    timeout=CINEMA_RESOLVE_TIMEOUT,
                )
            except Exception as exc:  # noqa: BLE001
                log(f"кинозал: разбор ссылки не удался ({target}): {exc!r}")
                if cinema_probe_direct(target):
                    stream = target
                    title = urlsplit(target).path.rsplit("/", 1)[-1]
                else:
                    reason = (
                        f"площадка не ответила за {CINEMA_RESOLVE_TIMEOUT:.0f} с"
                        if isinstance(exc, asyncio.TimeoutError)
                        else str(exc) or exc.__class__.__name__
                    )
                    raise HTTPException(
                        status_code=422,
                        detail=f"Не удалось получить видео по ссылке: {reason}",
                    ) from exc
            else:
                entries = info.get("entries")
                if isinstance(entries, (list, tuple)) and entries:
                    info = next(
                        (
                            item
                            for item in entries
                            if isinstance(item, dict) and item.get("url")
                        ),
                        {},
                    )
                stream = str(info.get("url") or "").strip()
                protocol = str(info.get("protocol") or "")
                title = str(info.get("title") or "")[:120]
                headers = info.get("http_headers")
                # Длительность нужна зрителю для полосы прогресса: сам поток
                # по ссылке отдаёт её не всегда (HLS с рекламой, CDN без Range).
                try:
                    duration = max(0.0, float(info.get("duration") or 0))
                except (TypeError, ValueError):
                    duration = 0.0
        if not stream.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="Площадка не отдала прямой поток")
        ctx = cinema_new_ctx()
        cinema_store_headers(stream, headers, ctx)
        data = {
            "ok": True,
            "url": stream,
            "kind": cinema_kind_for(stream, protocol),
            "provider": "internet",
            "title": (title or "Видео по ссылке")[:120],
            "source": target,
            "ctx": ctx,
            "duration": round(duration, 3),
        }
        now = time.time()
        for key in [
            key
            for key, value in cinema_resolve_cache.items()
            if now - float(value.get("at") or 0) > CINEMA_RESOLVE_TTL
        ]:
            cinema_resolve_cache.pop(key, None)
        cinema_resolve_cache[target] = {"at": now, "data": data}
        return JSONResponse(data)

    def cinema_open_stream(target: str, headers: Dict[str, str]) -> Any:
        """Открывает поток источника: пул keep-alive прокси, иначе open_peer_url."""
        if cinema_proxy is not None:
            return cinema_proxy.open_stream(
                target,
                headers=headers,
                method="GET",
                connect_timeout=CINEMA_PROXY_CONNECT_TIMEOUT,
                read_timeout=CINEMA_PROXY_READ_TIMEOUT,
            )
        return open_peer_url(target, timeout=30, headers=headers, method="GET")

    @app.api_route("/api/cinema/proxy", methods=["GET", "HEAD"])
    async def api_cinema_proxy(
        request: Request, url: str = "", ctx: str = ""
    ) -> Response:
        """Раздаёт интернет-поток участникам с Range и подписями CDN.

        HLS-манифест переписывается на этот же прокси, поэтому сегменты
        приходят всем без CORS-ошибок и без «чужой» подписи в query.
        ``ctx`` — контекст заголовков конкретного фильма (см. cinema_headers_for).
        """
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Некорректная ссылка на поток")
        if len(target) > CINEMA_URL_MAX:
            raise HTTPException(status_code=400, detail="Слишком длинная ссылка")
        forward = cinema_headers_for(target, ctx)
        for header in ("Range", "If-Range"):
            value = request.headers.get(header)
            if value:
                forward[header] = value[:512]

        loop = asyncio.get_running_loop()
        try:
            remote = await loop.run_in_executor(
                None, cinema_open_stream, target, forward
            )
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: поток недоступен ({target}): {exc}")
            timeout_types: Tuple[type, ...] = (TimeoutError, socket.timeout)
            proxy_timeout = getattr(cinema_proxy, "ProxyTimeout", None)
            if isinstance(proxy_timeout, type):
                timeout_types = timeout_types + (proxy_timeout,)
            if isinstance(exc, timeout_types):
                raise HTTPException(
                    status_code=504, detail=f"Источник не ответил: {exc}"
                ) from exc
            raise HTTPException(
                status_code=502, detail=f"Поток недоступен: {exc}"
            ) from exc
        status = int(getattr(remote, "status", 0) or 200)
        content_type = str(remote.headers.get("Content-Type") or "").lower()
        base = str(getattr(remote, "geturl", lambda: "")() or target)
        is_head = request.method.upper() == "HEAD"
        manifest_kind = cinema_is_manifest_hint(target, content_type)
        prefix = b""
        if not manifest_kind and not is_head and status < 300:
            # Ссылка без .m3u8: смотрим первые байты, вдруг это HLS-манифест.
            try:
                prefix = await loop.run_in_executor(
                    None, remote.read, CINEMA_SNIFF_BYTES
                )
            except Exception as exc:  # noqa: BLE001
                remote.close()
                log(f"кинозал: чтение потока не удалось ({target}): {exc}")
                raise HTTPException(
                    status_code=502, detail=f"Поток недоступен: {exc}"
                ) from exc
            manifest_kind = cinema_looks_manifest(prefix)
        if manifest_kind:
            if is_head:
                remote.close()
                return Response(
                    status_code=status,
                    media_type="application/vnd.apple.mpegurl",
                    headers={"Access-Control-Allow-Origin": "*"},
                )

            def read_manifest(already: bytes = b"") -> bytes:
                try:
                    limit = CINEMA_MANIFEST_MAX_BYTES + 1 - len(already)
                    return already + remote.read(max(limit, 1))
                finally:
                    remote.close()

            try:
                raw = await loop.run_in_executor(None, read_manifest, prefix)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=502, detail=f"HLS-манифест недоступен: {exc}"
                ) from exc
            if len(raw) > CINEMA_MANIFEST_MAX_BYTES:
                raise HTTPException(status_code=502, detail="Слишком большой HLS-манифест")
            rewritten = cinema_rewrite_manifest(
                raw.decode("utf-8", "replace"), base, ctx
            )
            return Response(
                content=rewritten,
                status_code=200,
                media_type="application/vnd.apple.mpegurl",
                headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"},
            )
        return remote_stream_response(remote, request.method, prefix)

    # -------------------- Кинозал: онлайн-каталог фильмов ------------------ #
    # Поиск идёт по открытым API площадок (Rutube, VK Видео, HDVB, Kodik), а не
    # по сайтам-обёрткам: ссылки на поток приходят прямыми, поэтому фильм играет
    # у всех участников в одном <video>. Потоки VK, HDVB и Kodik привязаны к IP
    # сервера комнаты, поэтому идут через /api/cinema/proxy.
    cinema_poster_cache: Dict[str, Tuple[float, str, bytes]] = {}
    CINEMA_POSTER_MAX_BYTES = 2 * 1024 * 1024
    CINEMA_POSTER_TTL = 6 * 3600.0

    def cinema_catalog_options() -> Dict[str, Any]:
        """Раздел cinema_catalog из config.json: адреса и токены источников."""
        raw = load_config().get("cinema_catalog")
        return dict(raw) if isinstance(raw, dict) else {}

    def cinema_catalog_require() -> Any:
        if cinema_aggregator is None:
            raise HTTPException(
                status_code=503,
                detail="Онлайн-каталог не загружен: %s"
                % (CINEMA_CATALOG_IMPORT_ERROR or "нет cinema_aggregator"),
            )
        return cinema_aggregator

    @app.get("/api/cinema/catalog/sources")
    async def api_cinema_catalog_sources() -> JSONResponse:
        """Источники онлайн-каталога: название, подпись и доступность."""
        catalog = cinema_aggregator
        if catalog is None:
            return JSONResponse(
                {
                    "ok": False,
                    "sources": [],
                    "error": "Онлайн-каталог не загружен: %s"
                    % (CINEMA_CATALOG_IMPORT_ERROR or "нет cinema_aggregator"),
                }
            )
        return JSONResponse(
            {"ok": True, "sources": catalog.sources(cinema_catalog_options())}
        )

    @app.get("/api/cinema/catalog/search")
    async def api_cinema_catalog_search(
        q: str = "",
        source: str = "",
        limit: int = 0,
        sort: str = "",
        min_duration: int = 0,
        kind: str = "",
    ) -> JSONResponse:
        """Поиск фильмов и сериалов по онлайн-каталогу: один запрос — все источники.

        ``sort`` — порядок выдачи (fresh/published_ts/views/duration/title,
        по умолчанию свежие по году), ``min_duration`` — порог длительности в
        секундах: «Без трейлеров (> 40 мин)» передаёт 2400 и отбрасывает
        короткие ролики, ``kind`` — вид карточки (movie/serial/cartoon/anime,
        пусто — все виды).
        """
        catalog = cinema_catalog_require()
        query = str(q or "").strip()
        if len(query) < 2:
            raise HTTPException(
                status_code=400, detail="Введите название фильма (минимум 2 буквы)"
            )
        name = str(source or "").strip().lower()[:16]
        try:
            count = int(limit or catalog.DEFAULT_LIMIT)
        except (TypeError, ValueError):
            count = catalog.DEFAULT_LIMIT
        # Значения приходят из строки запроса: пропускаем только известные,
        # иначе каталог всё равно возьмёт порядок по умолчанию.
        order = str(sort or "").strip().lower()
        if order not in getattr(catalog, "SORTS", ()):
            order = getattr(catalog, "DEFAULT_SORT", "fresh")
        try:
            floor = max(0, int(min_duration or 0))
        except (TypeError, ValueError):
            floor = 0
        options = cinema_catalog_options()
        try:
            data = await run_blocking(
                catalog.search, query, name, count, options, order, floor, kind
            )
        except catalog.ProviderError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: поиск по каталогу не удался ({query}): {exc!r}")
            raise HTTPException(
                status_code=502, detail=f"Каталог недоступен: {exc}"
            ) from exc
        # Причины сбоев отдельных площадок остаются в журнале сервера:
        # в окне выбора фильма строка статуса показывает только счётчик.
        errors = data.get("errors") if isinstance(data, dict) else None
        if isinstance(errors, dict):
            for failed_id in sorted(errors):
                log(f"кинозал: каталог {failed_id} — «{query}»: {errors[failed_id]}")
        return JSONResponse({"ok": True, **data})

    @app.get("/api/cinema/catalog/featured")
    async def api_cinema_catalog_featured(
        mode: str = "",
        decade: str = "",
        genre: str = "",
        kind: str = "",
        limit: int = 0,
    ) -> JSONResponse:
        """Витрина онлайн-каталога: популярное и новинки с фильтрами.

        ``mode`` — popular (популярное по просмотрам) или new (новинки по году),
        ``decade`` — десятилетие (1980/1990/2000/2010/2020), ``genre`` — жанр
        строчными («комедия»), ``kind`` — вид карточки (movie/serial/cartoon/
        anime), ``limit`` — сколько карточек вернуть: 0 — по умолчанию 100,
        потолок 400 (кнопка «Показать ещё» просит следующую сотню). Витрину
        отдаёт Rutube; выключенный источник — пустой список и причина в
        ``errors`` (окно каталога остаётся рабочим).
        """
        catalog = cinema_catalog_require()
        options = cinema_catalog_options()
        try:
            data = await run_blocking(
                catalog.featured, mode, decade, genre, kind, limit, options
            )
        except catalog.ProviderError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: витрина каталога не удалась: {exc!r}")
            raise HTTPException(
                status_code=502, detail=f"Каталог недоступен: {exc}"
            ) from exc
        errors = data.get("errors") if isinstance(data, dict) else None
        if isinstance(errors, dict):
            for failed_id in sorted(errors):
                log(f"кинозал: витрина {failed_id} — {errors[failed_id]}")
        return JSONResponse({"ok": True, **data})

    @app.post("/api/cinema/catalog/play")
    async def api_cinema_catalog_play(payload: Dict[str, Any]) -> JSONResponse:
        """Прямой поток выбранного фильма: адрес, вид и заголовки для прокси."""
        catalog = cinema_catalog_require()
        body = payload if isinstance(payload, dict) else {}
        source = str(body.get("source") or "").strip().lower()[:16]
        item_id = str(body.get("id") or "").strip()
        pick = str(body.get("pick") or "").strip()[:160]
        quality = str(body.get("quality") or "").strip()[:32]
        if not source or not item_id:
            raise HTTPException(status_code=400, detail="Не выбран фильм для запуска")
        options = cinema_catalog_options()
        try:
            data = await run_blocking(
                catalog.play, source, item_id, options, pick, quality
            )
        except catalog.ProviderError as exc:
            log(f"кинозал: каталог {source} не отдал поток ({item_id}): {exc}")
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: каталог {source} упал ({item_id}): {exc!r}")
            raise HTTPException(
                status_code=502, detail=f"Источник не отдал поток: {exc}"
            ) from exc
        stream = str(data.get("url") or "").strip()
        if not stream.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="Источник не отдал ссылку на поток")
        # Referer/Origin площадки нужны прокси: без них CDN отвечает 403.
        ctx = cinema_new_ctx()
        cinema_store_headers(stream, data.get("headers"), ctx)
        title = str(data.get("title") or body.get("title") or "Фильм")[:120]
        return JSONResponse(
            {
                "ok": True,
                "url": stream,
                "kind": cinema_kind_for(stream, str(data.get("kind") or "")),
                "provider": "internet",
                "source": source,
                "title": title,
                "pick": pick,
                "ctx": ctx,
            }
        )

    @app.get("/api/cinema/catalog/variants")
    async def api_cinema_catalog_variants(
        source: str = "", id: str = ""
    ) -> JSONResponse:
        """Варианты просмотра: озвучки, сезоны, серии и качества фильма."""
        catalog = cinema_catalog_require()
        name = str(source or "").strip().lower()[:16]
        item_id = str(id or "").strip()
        if not name or not item_id:
            raise HTTPException(status_code=400, detail="Не выбран фильм для запуска")
        options = cinema_catalog_options()
        try:
            data = await run_blocking(catalog.variants, name, item_id, options)
        except catalog.ProviderError as exc:
            log(f"кинозал: каталог {name} не отдал варианты ({item_id}): {exc}")
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log(f"кинозал: каталог {name} упал на вариантах ({item_id}): {exc!r}")
            raise HTTPException(
                status_code=502, detail=f"Источник недоступен: {exc}"
            ) from exc
        return JSONResponse({"ok": True, **data})

    @app.api_route("/api/cinema/poster", methods=["GET", "HEAD"])
    async def api_cinema_poster(request: Request, url: str = "") -> Response:
        """Афиша фильма через сервер комнаты: Referer площадки браузер не отправит.

        Прокси пускает только домены источников каталога (poster_allowed):
        иначе через комнату можно было бы скачивать любые адреса.
        """
        catalog = cinema_catalog_require()
        target = str(url or "").strip()
        if not target or len(target) > CINEMA_URL_MAX:
            raise HTTPException(status_code=400, detail="Некорректная ссылка на афишу")
        if not catalog.poster_allowed(target):
            raise HTTPException(
                status_code=403, detail="Афиша с этого адреса не загружается"
            )
        now = time.time()
        cached = cinema_poster_cache.get(target)
        if cached and now - cached[0] < CINEMA_POSTER_TTL:
            _, media, body = cached
            if request.method.upper() == "HEAD":
                return Response(status_code=200, media_type=media)
            return Response(
                content=body,
                media_type=media,
                headers={"Cache-Control": "public, max-age=21600"},
            )
        net = cinema_catalog_net

        def fetch_poster() -> Any:
            return net.http(
                target,
                headers={"Accept": "image/*,*/*"},
                timeout=10,
                max_bytes=CINEMA_POSTER_MAX_BYTES,
            )

        try:
            status, headers, body = await run_blocking(fetch_poster)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502, detail=f"Афиша недоступна: {exc}"
            ) from exc
        if status != 200 or not body:
            raise HTTPException(status_code=404, detail="Афиша не найдена")
        media = str(headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        if not media.lower().startswith("image/"):
            raise HTTPException(status_code=502, detail="Афиша не является изображением")
        for stale in [
            name
            for name, entry in cinema_poster_cache.items()
            if now - entry[0] > CINEMA_POSTER_TTL
        ]:
            cinema_poster_cache.pop(stale, None)
        while len(cinema_poster_cache) >= 128:
            oldest = min(
                cinema_poster_cache, key=lambda name: cinema_poster_cache[name][0]
            )
            cinema_poster_cache.pop(oldest, None)
        cinema_poster_cache[target] = (now, media, body)
        if request.method.upper() == "HEAD":
            return Response(status_code=200, media_type=media)
        return Response(
            content=body,
            media_type=media,
            headers={"Cache-Control": "public, max-age=21600"},
        )

    # ------------------- Кинозал: перекодирование фильмов ------------------ #
    def cinema_local_video(file_id: str) -> Tuple[Optional[Path], str]:
        """Ищет фильм на диске этого компьютера: перекодировать можно только его.

        Файл участника лежит на его компьютере: сервер не хранит байты, поэтому
        ffmpeg здесь его не прочитает. Для такого случая возвращается понятная
        причина, а не «вечная загрузка» в интерфейсе.
        """
        entry = files.get(file_id)
        if entry is not None:
            path = Path(str(entry.get("path") or ""))
            if path.is_file():
                return path, ""
            files.forget(file_id)
            return None, ""
        if room_files.get(file_id) is not None:
            return None, (
                "Фильм лежит на компьютере участника: перекодирование на сервере "
                "недоступно. Откройте его как MP4 (H.264) или передайте файл "
                "через сервер комнаты."
            )
        return None, ""

    @app.get("/api/cinema/ffmpeg")
    async def api_cinema_ffmpeg() -> JSONResponse:
        """Доступно ли перекодирование: клиент решает, нужен ли поток."""
        if cinema_transcode is None:
            return JSONResponse(
                {
                    "available": False,
                    "path": "",
                    "hint": "Модуль перекодирования не загружен: %s"
                    % (CINEMA_TRANSCODE_IMPORT_ERROR or "нет cinema_transcode.py"),
                    "streams": 0,
                    "maxStreams": 0,
                }
            )
        info = cinema_transcode.status()
        info["streams"] = cinema_streams.count() if cinema_streams is not None else 0
        return JSONResponse(info)

    @app.get("/api/cinema/info")
    async def api_cinema_info(fileId: str = "") -> JSONResponse:
        """Параметры фильма: играть напрямую или отдать через ffmpeg.

        MP4 с H.264/yuv420p и понятным браузеру звуком (AAC, MP3, Opus,
        Vorbis) играет сам (``directPlay``), остальное (MKV, AVI, HEVC,
        AC-3, DTS, десять дорожек) требует ``transcode``. Здесь же списки
        дорожек: ``audioTracks`` (выбирает ведущий) и ``subtitleTracks``
        (субтитры каждый зритель включает себе сам).
        """
        empty = {
            "ok": False,
            "available": False,
            "transcode": False,
            "copyVideo": False,
            "copyAudio": False,
            "directPlay": False,
            "container": "",
            "duration": 0.0,
            "videoCodec": "",
            "pixelFormat": "",
            "audioCodec": "",
            "audioTracks": [],
            "subtitleTracks": [],
            "multiAudio": False,
            "error": "",
            "cached": False,
        }
        if cinema_transcode is None:
            empty["error"] = "Модуль перекодирования не загружен: %s" % (
                CINEMA_TRANSCODE_IMPORT_ERROR or "нет cinema_transcode.py"
            )
            return JSONResponse(empty)
        if not cinema_transcode.find_ffmpeg():
            empty["error"] = cinema_transcode.ffmpeg_hint()
            return JSONResponse(empty)
        clean_id = str(fileId or "").strip()
        if not FILE_ID_RE.match(clean_id):
            raise HTTPException(status_code=400, detail="Некорректный идентификатор файла")
        path, note = cinema_local_video(clean_id)
        if path is None:
            raise HTTPException(status_code=404, detail=note or "Файл не найден")
        probe = await run_blocking(cinema_transcode.probe_file, str(path), log)
        probe["available"] = True
        # Прямой проигрыш — только если браузер понимает файл целиком:
        # контейнер, видео и звук. Иначе MKV с AC-3/DTS шёл без звука.
        probe["transcode"] = bool(probe.get("ok") and not probe.get("directPlay"))
        return JSONResponse(probe)

    @app.get("/api/cinema/stream")
    async def api_cinema_stream(
        fileId: str = "", start: float = 0.0, sid: str = "", audio: int = 0
    ) -> Response:
        """Отдаёт любой фильм как MP4 (H.264 + AAC) без кодеков в браузере.

        Браузер не понимает MKV/HEVC/AC-3, поэтому сервер комнаты читает файл
        с диска и отдаёт fragmented MP4. Процесс ffmpeg живёт ровно столько,
        сколько идёт ответ; при перемотке клиент присылает новый ``start`` с
        тем же ``sid`` — прежний процесс гасится здесь же и не остаётся
        читать диск. ``audio`` — номер звуковой дорожки фильма: ведущий
        выбирает дубляж или оригинал для всех участников.
        """
        if cinema_transcode is None or cinema_streams is None:
            raise HTTPException(
                status_code=503,
                detail="Перекодирование недоступно: модуль не загружен",
            )
        ffmpeg = cinema_transcode.find_ffmpeg()
        if not ffmpeg:
            raise HTTPException(status_code=503, detail=cinema_transcode.ffmpeg_hint())
        clean_id = str(fileId or "").strip()
        if not FILE_ID_RE.match(clean_id):
            raise HTTPException(status_code=400, detail="Некорректный идентификатор файла")
        path, note = cinema_local_video(clean_id)
        if path is None:
            raise HTTPException(
                status_code=409 if note else 404,
                detail=note or "Файл не найден",
            )
        key = str(sid or "").strip()
        if key and not CINEMA_SID_RE.match(key):
            raise HTTPException(status_code=400, detail="Некорректный идентификатор зрителя")
        try:
            offset = max(0.0, float(start or 0.0))
        except (TypeError, ValueError):
            offset = 0.0
        probe = await run_blocking(cinema_transcode.probe_file, str(path), log)
        if not probe.get("ok"):
            raise HTTPException(
                status_code=415,
                detail=str(probe.get("error") or "Формат файла не читается"),
            )
        if key:
            # Перемотка того же зрителя: старый поток останавливаем до запуска
            # нового, иначе на каждый seek накапливался бы лишний ffmpeg.
            await run_blocking(cinema_streams.stop, key)
        # Номер дорожки приходит из адреса: проверяем его по списку файла,
        # чтобы ffmpeg не искал несуществующий звук.
        audio_tracks = probe.get("audioTracks") or []
        try:
            audio_index = int(audio or 0)
        except (TypeError, ValueError):
            audio_index = 0
        if audio_index < 0:
            audio_index = 0
        if audio_tracks and audio_index >= len(audio_tracks):
            raise HTTPException(status_code=400, detail="Нет такой звуковой дорожки")
        if not audio_tracks and audio_index >= CINEMA_TRACKS_MAX:
            audio_index = 0
        try:
            handle = await run_blocking(
                cinema_streams.start,
                key,
                ffmpeg,
                str(path),
                clean_id,
                path.name,
                offset,
                probe,
                audio_index,
            )
        except RuntimeError as exc:
            log("кинозал: не удалось запустить ffmpeg: %s" % exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return StreamingResponse(
            cinema_transcode.stream_chunks(handle),
            media_type="video/mp4",
            headers={
                "Cache-Control": "no-store",
                "Access-Control-Allow-Origin": "*",
                "X-Cinema-Copy": "1" if handle.copy_video else "0",
                "X-Cinema-Sid": key,
                "X-Cinema-Audio": str(handle.audio),
            },
        )

    @app.get("/api/cinema/subtitles")
    async def api_cinema_subtitles(fileId: str = "", track: int = 0) -> Response:
        """Субтитры фильма как WebVTT: каждый зритель включает их себе сам.

        Дорожка не вжигается в картинку и не зависит от потока ffmpeg:
        браузер сам накладывает текст на видео (``<track>``), поэтому у
        одного зрителя субтитры есть, у другого — нет, а ведущий ничего не
        переключает. Графические дорожки (PGS/DVD) не переводятся в текст —
        для них возвращается понятная ошибка.
        """
        if cinema_transcode is None:
            raise HTTPException(
                status_code=503,
                detail="Субтитры недоступны: модуль перекодирования не загружен",
            )
        clean_id = str(fileId or "").strip()
        if not FILE_ID_RE.match(clean_id):
            raise HTTPException(status_code=400, detail="Некорректный идентификатор файла")
        path, note = cinema_local_video(clean_id)
        if path is None:
            raise HTTPException(
                status_code=409 if note else 404,
                detail=note or "Файл не найден",
            )
        probe = await run_blocking(cinema_transcode.probe_file, str(path), log)
        if not probe.get("ok"):
            raise HTTPException(
                status_code=415,
                detail=str(probe.get("error") or "Формат файла не читается"),
            )
        tracks = probe.get("subtitleTracks") or []
        try:
            index = int(track)
        except (TypeError, ValueError):
            index = 0
        if index < 0 or index >= len(tracks):
            raise HTTPException(status_code=404, detail="Нет такой дорожки субтитров")
        if not tracks[index].get("supported"):
            raise HTTPException(
                status_code=415,
                detail="Графические субтитры (PGS/DVD) не поддерживаются: нужны текстовые (SRT/ASS)",
            )
        result = await run_blocking(
            cinema_transcode.extract_subtitles, str(path), index, log
        )
        if not result.get("ok"):
            raise HTTPException(
                status_code=422,
                detail=str(result.get("error") or "Субтитры не читаются"),
            )
        return Response(
            content=bytes(result.get("data") or b""),
            media_type="text/vtt; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "Access-Control-Allow-Origin": "*",
                "X-Cinema-Track": str(index),
            },
        )

    @app.post("/api/cinema/stream/stop")
    async def api_cinema_stream_stop(request: Request) -> JSONResponse:
        """Клиент закрыл кинозал или вышел из него: его ffmpeg гасится сразу."""
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001 — пустое тело допустимо
            payload = {}
        sid = ""
        if isinstance(payload, dict):
            sid = str(payload.get("sid") or "").strip()
        if cinema_streams is None or not sid or not CINEMA_SID_RE.match(sid):
            return JSONResponse({"stopped": 0})
        stopped = await run_blocking(cinema_streams.stop, sid)
        return JSONResponse({"stopped": int(stopped or 0)})

    # ----------------------------- Игры ----------------------------------- #
    tables = GameTables()

    def stop_bot_pump(table_id: Optional[str] = None) -> None:
        """Снимает фоновые ходы ботов у одного стола или у всех."""

        targets = [table_id] if table_id else list(bot_tasks.keys())
        for key in targets:
            if key is None:
                continue
            task = bot_tasks.pop(key, None)
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()

    async def game_pump(table_id: str) -> None:
        """Проигрывает ходы ботов с паузой, чтобы их было видно на экране.

        Пауза 1–3 секунды имитирует размышление человека: иначе бот отвечает
        мгновенно, и за столом невозможно уследить за его ходом.
        """

        try:
            for _ in range(BOT_MOVE_LIMIT):
                if not tables.bot_turn(table_id):
                    return
                await asyncio.sleep(random.uniform(*BOT_THINK_SECONDS))
                if not await run_blocking(tables.bot_step, table_id):
                    return
                await game_broadcast(table_id)
        except asyncio.CancelledError:
            raise
        finally:
            if bot_tasks.get(table_id) is asyncio.current_task():
                bot_tasks.pop(table_id, None)

    def ensure_bot_pump(table_id: Optional[str]) -> None:
        if not table_id:
            return
        task = bot_tasks.get(table_id)
        if task is not None and not task.done():
            return
        bot_tasks[table_id] = asyncio.create_task(game_pump(table_id))

    async def game_broadcast(table_id: Optional[str] = None) -> None:
        """Рассылает список столов и (если задан) состояние конкретного стола."""
        peers = await room.everyone()
        if not peers:
            return
        listing = {"type": "games-tables", "tables": tables.summaries()}
        for websocket in peers.values():
            await _safe_send(websocket, listing)
        if not table_id:
            return
        for peer_id, websocket in peers.items():
            payload = tables.payload(table_id, peer_id)
            if payload is None:
                await _safe_send(websocket, {"type": "game-table", "table": None, "tableId": table_id})
                continue
            await _safe_send(websocket, {"type": "game-table", "table": payload})

    def games_guard() -> None:
        if games_module is None:
            raise HTTPException(
                status_code=503,
                detail="Игровой модуль недоступен: %s"
                % (GAMES_IMPORT_ERROR or "нет файла games.py"),
            )

    @app.get("/api/games")
    async def api_games() -> JSONResponse:
        return JSONResponse(
            {
                "games": games_module.catalog() if games_module is not None else [],
                "tables": tables.summaries(),
                "error": "" if games_module is not None else GAMES_IMPORT_ERROR,
            }
        )

    @app.get("/api/games/tables/{table_id}")
    async def api_games_table(table_id: str, peer: str = "") -> JSONResponse:
        games_guard()
        payload = tables.payload(table_id, peer.strip() or None)
        if payload is None:
            raise HTTPException(status_code=404, detail="Стол не найден")
        return JSONResponse(payload)

    @app.post("/api/games/tables")
    async def api_games_create(payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        if not peer_id:
            raise HTTPException(status_code=400, detail="Не указан участник")
        options = payload.get("options")
        try:
            table_id = tables.create(
                str(payload.get("gameId") or ""),
                options if isinstance(options, dict) else {},
                peer_id,
                clean_peer_name(payload.get("name")),
                payload.get("players") or 2,
                payload.get("bots") or 0,
                str(payload.get("botLevel") or "medium"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        ensure_bot_pump(table_id)
        return JSONResponse(tables.payload(table_id, peer_id) or {})

    @app.post("/api/games/tables/{table_id}/join")
    async def api_games_join(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        if not peer_id:
            raise HTTPException(status_code=400, detail="Не указан участник")
        try:
            data = tables.join(table_id, peer_id, clean_peer_name(payload.get("name")))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        return JSONResponse(data)

    @app.post("/api/games/tables/{table_id}/start")
    async def api_games_start(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        try:
            data = tables.start(table_id, peer_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        ensure_bot_pump(table_id)
        return JSONResponse(data)

    @app.post("/api/games/tables/{table_id}/restart")
    async def api_games_restart(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        try:
            data = tables.restart(table_id, peer_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        ensure_bot_pump(table_id)
        return JSONResponse(data)

    @app.post("/api/games/tables/{table_id}/act")
    async def api_games_act(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        action = payload.get("action")
        if not isinstance(action, dict):
            action = {key: value for key, value in payload.items() if key != "peerId"}
        try:
            data = tables.act(table_id, peer_id, action)
        except games_module.GameError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        ensure_bot_pump(table_id)
        return JSONResponse(data)

    @app.post("/api/games/tables/{table_id}/bot")
    async def api_games_bot(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        try:
            data = tables.add_bot(
                table_id,
                peer_id,
                payload.get("count") or 1,
                str(payload.get("level") or "medium"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        return JSONResponse(data or {})

    @app.post("/api/games/tables/{table_id}/bot/remove")
    async def api_games_bot_remove(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        try:
            data = tables.remove_bot(table_id, peer_id, payload.get("seat"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await game_broadcast(table_id)
        return JSONResponse(data or {})

    @app.post("/api/games/tables/{table_id}/leave")
    async def api_games_leave(table_id: str, payload: Dict[str, Any]) -> JSONResponse:
        games_guard()
        peer_id = str(payload.get("peerId") or "").strip()[:32]
        closed = tables.leave(table_id, peer_id)
        if closed:
            stop_bot_pump(table_id)
        else:
            ensure_bot_pump(table_id)
        await game_broadcast(None if closed else table_id)
        return JSONResponse({"closed": closed})

    @app.delete("/api/games/tables/{table_id}")
    async def api_games_delete(table_id: str, peer: str = "") -> JSONResponse:
        games_guard()
        try:
            removed = tables.delete(table_id, peer.strip())
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if removed:
            stop_bot_pump(table_id)
        await game_broadcast(None if removed else table_id)
        return JSONResponse({"closed": removed})

    # --------------------------- WebSocket -------------------------------- #
    # Тикеты передач, по которым отправителю уже сказали остановиться: один
    # отказ на передачу вместо строки в журнале на каждый кусок.
    _fileStopSent: Dict[str, float] = {}

    async def handle_file_frame(peer_id: str, frame: bytes) -> None:
        """Кусок файла из WS: 32 байта номера передачи + данные файла.

        Бинарные кадры приходят только от владельца файла и только пока его
        передача открыта; всё остальное отбрасывается. Если передача уже
        закрыта (получатель скачал файл или ушёл), владельцу один раз
        отправляется file_stop — иначе он продолжал бы слать куски в никуда.
        """
        if len(frame) <= FILE_TUNNEL_TICKET_BYTES:
            return
        ticket = frame[:FILE_TUNNEL_TICKET_BYTES].decode("ascii", "ignore").strip()
        data = frame[FILE_TUNNEL_TICKET_BYTES:]
        if not ticket or not data:
            return
        if await file_tunnels.push(peer_id, ticket, data):
            return
        now = time.monotonic()
        for key, stamp in list(_fileStopSent.items()):
            if now - stamp > 60.0:
                _fileStopSent.pop(key, None)
        key = f"{peer_id}:{ticket}"
        if key in _fileStopSent:
            return
        if len(_fileStopSent) > 512:
            _fileStopSent.clear()
        _fileStopSent[key] = now
        log(
            "файлы: передача %s от %s закрыта — прошу отправителя остановиться"
            % (ticket[:8], peer_id)
        )
        await notify_file_stop(peer_id, ticket, "closed")

    async def kick_peer(
        peer_id: str, message: Dict[str, Any], code: int = 4003
    ) -> None:
        """Закрывает сокет участника с причиной (кик/бан от хоста)."""
        target_ws = await room.get(peer_id)
        if target_ws is not None:
            await _safe_send(target_ws, message)
            try:
                await target_ws.close(code=code)
            except Exception:  # noqa: BLE001
                pass
        await room.remove(peer_id)

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        client = getattr(websocket, "client", None)
        client_ip = str(getattr(client, "host", "") or "")
        # Хост — это тот, кто подключается с самого компьютера комнаты.
        is_host = guard.is_loopback(client_ip)
        ban_left = guard.ban_left(client_ip)
        if ban_left:
            await _safe_send(
                websocket,
                {
                    "type": "banned",
                    "retryAfter": ban_left,
                    "message": "Подключения с вашего IP заблокированы — попробуйте позже",
                },
            )
            await websocket.close(code=4003)
            log(f"WS отклонён: IP {client_ip} в бане ещё {ban_left} с")
            return
        provided = websocket.query_params.get("pw")
        if provided is None:
            provided = websocket.query_params.get("password")
        if not room.check_password(provided):
            ban = guard.register_failure(client_ip)
            if ban:
                await _safe_send(
                    websocket,
                    {
                        "type": "banned",
                        "retryAfter": ban,
                        "message": (
                            "%d неверных пароля подряд — подключения с вашего IP "
                            "заблокированы на %d минут"
                            % (LOGIN_FAIL_LIMIT, max(1, ban // 60))
                        ),
                    },
                )
                await websocket.close(code=4003)
                log(f"WS отклонён: неверный пароль, IP {client_ip} забанен на {ban} с")
                return
            await _safe_send(
                websocket,
                {"type": "bad-password", "message": "Неверный пароль комнаты"},
            )
            await websocket.close(code=4003)
            log("WS отклонён: неверный пароль комнаты")
            return
        guard.register_success(client_ip)
        peer_id = uuid.uuid4().hex[:8]
        name = clean_peer_name(websocket.query_params.get("name"))
        others = await room.add(
            peer_id,
            websocket,
            name,
            client_ip,
            websocket.query_params.get("avatar"),
        )
        own_avatar = room.avatar_of(peer_id)
        if is_host:
            # Создатель комнаты получает бейдж «Хост» и доступ к списку банов.
            room.set_host(peer_id)

        if len(others) >= MAX_PEERS:
            await kick_peer(
                peer_id, {"type": "room-full", "maxPeers": MAX_PEERS}, code=4000
            )
            return

        log(f"peer {peer_id} ({name}) подключился (в комнате: {len(others) + 1})")
        await _safe_send(
            websocket,
            {
                "type": "welcome",
                "peerId": peer_id,
                "name": name,
                "avatar": own_avatar,
                "peers": others,
                "port": host_port,
                "maxPeers": MAX_PEERS,
                "maxMessageBytes": MAX_WS_MESSAGE_BYTES,
                "isHost": is_host,
                "hostId": room.host_id() or (peer_id if is_host else ""),
                "e2ee": room.has_password(),
                "cinema": room.cinema_now(),
                "lan": lan_ctl.summary() if lan_ctl is not None else {},
                "lanIps": room.lan_ips_now(),
                "iceServers": ice_servers_payload(),
                "stun": {
                    "host": host_stun_status(),
                    "servers": active_stun_servers(),
                },
                "ipStatus": current_ip_status(),
            },
        )
        for info in others:
            other_ws = await room.get(info["id"])
            if other_ws is None:
                continue
            await _safe_send(
                other_ws,
                {
                    "type": "peer-joined",
                    "peerId": peer_id,
                    "name": name,
                    "avatar": own_avatar,
                },
            )
            log(f"peer {peer_id} уведомил {info['id']} о подключении")

        if is_host:
            # Обновляем бейдж «Хост» у тех, кто уже был в комнате.
            for other_ws in (await room.others(peer_id)).values():
                await _safe_send(other_ws, {"type": "host", "peerId": peer_id})

        await _safe_send(
            websocket,
            {
                "type": "games-tables",
                "tables": tables.summaries(),
                "games": games_module.catalog() if games_module is not None else [],
                "error": "" if games_module is not None else GAMES_IMPORT_ERROR,
            },
        )

        try:
            while True:
                try:
                    raw = await websocket.receive()
                except (RuntimeError, WebSocketDisconnect):
                    break
                if raw.get("type") == "websocket.disconnect":
                    break
                frame = raw.get("bytes")
                if frame is not None:
                    # Бинарный кадр — кусок файла для резервной передачи.
                    await handle_file_frame(peer_id, frame)
                    continue
                text = raw.get("text") or ""
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except (TypeError, ValueError) as exc:
                    log(f"peer {peer_id}: некорректное сообщение ({exc})")
                    continue
                if not isinstance(message, dict):
                    continue
                message.setdefault("from", peer_id)
                message_type = message.get("type")

                if message_type in ("file_end", "file_error"):
                    # Владелец закончил (или не смог) отдать файл через туннель.
                    ticket = str(message.get("ticket") or "")
                    if message_type == "file_end":
                        await file_tunnels.finish(peer_id, ticket)
                    else:
                        await file_tunnels.fail(
                            peer_id,
                            ticket,
                            str(message.get("error") or "ошибка отправителя"),
                        )
                    continue

                if message_type in RESERVED_SIGNALS:
                    # Служебные события формирует только сервер.
                    continue

                if message_type == "rename":
                    new_name = await room.set_name(peer_id, message.get("name"))
                    for other_ws in (await room.others(peer_id)).values():
                        await _safe_send(
                            other_ws,
                            {"type": "peer-renamed", "peerId": peer_id, "name": new_name},
                        )
                    continue

                if message_type == "hello":
                    # Клиент может уточнить ник уже после подключения.
                    new_name = await room.set_name(peer_id, message.get("name"))
                    # Аватарку участник тоже может сменить на ходу.
                    if "avatar" in message:
                        new_avatar = await room.set_avatar(peer_id, message.get("avatar"))
                        if new_avatar >= 0:
                            for other_ws in (await room.others(peer_id)).values():
                                await _safe_send(
                                    other_ws,
                                    {
                                        "type": "peer-avatar",
                                        "peerId": peer_id,
                                        "avatar": new_avatar,
                                    },
                                )
                    # Локальные адреса клиента (LAN/VPN): по ним сервер забирает
                    # его файлы, когда внешний IP участника совпал с адресом
                    # этого роутера и запрос вернулся бы на этот же сервер.
                    announced_hosts = room.set_hosts(peer_id, message.get("hosts"))
                    if announced_hosts:
                        log(
                            "peer %s сообщил адреса: %s"
                            % (peer_id, ", ".join(announced_hosts))
                        )
                    for other_ws in (await room.others(peer_id)).values():
                        await _safe_send(
                            other_ws,
                            {"type": "peer-renamed", "peerId": peer_id, "name": new_name},
                        )
                    await _safe_send(
                        websocket,
                        {"type": "hello-ack", "name": new_name, "avatar": room.avatar_of(peer_id)},
                    )
                    continue

                if message_type == "lan_request":
                    # Участник просит у хоста персональный конфиг WireGuard.
                    if (
                        lan_ctl is None
                        or not lan_ctl.enabled
                        or lan_ctl.role != "host"
                    ):
                        log(
                            "LAN: запрос конфига от %s отклонён — хост не включил сеть"
                            % (room.ip_of(peer_id) or "локальный клиент")
                        )
                        await _safe_send(
                            websocket,
                            {
                                "type": "lan_connect",
                                "error": "Хост не включил виртуальную LAN",
                            },
                        )
                        continue
                    issued = await run_blocking(
                        lan_ctl.peer_config, peer_id, room.ip_of(peer_id)
                    )
                    await broadcast_lan_state()
                    await _safe_send(
                        websocket,
                        {
                            "type": "lan_connect",
                            "config": str(issued.get("config") or ""),
                            "virtualIp": str(issued.get("virtualIp") or ""),
                            "endpoint": str(issued.get("endpoint") or ""),
                            "error": ""
                            if issued.get("ok")
                            else str(issued.get("error") or "хост не выдал конфиг"),
                        },
                    )
                    continue

                if message_type == "lan_ip":
                    # Виртуальный адрес участника: 10.10.0.x, пустой — убрать.
                    candidate = str(message.get("ip") or "").strip()
                    valid = bool(
                        lan_vpn is not None and lan_vpn.VIRTUAL_IP_RE.match(candidate)
                    )
                    ip = room.set_lan_ip(peer_id, candidate if valid else "")
                    if lan_ctl is not None:
                        if not ip:
                            await run_blocking(lan_ctl.drop_peer, peer_id)
                        lan_ctl.set_room_ips(list(room.lan_ips_now().values()))
                    announcement = {
                        "type": "lan_ip",
                        "peerId": peer_id,
                        "ip": ip,
                        "name": await room.name_of(peer_id),
                    }
                    for other_ws in (await room.everyone()).values():
                        await _safe_send(other_ws, announcement)
                    continue

                if message_type == "lan_state":
                    # Состояние сети формирует только сервер (lan_state/lan_connect).
                    continue

                if message_type == "moderate":
                    # Кик/бан участника: команду принимает только хост (loopback).
                    if not is_host:
                        continue
                    action = str(message.get("action") or "")
                    target = str(message.get("peerId") or "")
                    if action not in {"kick", "ban"} or not target or target == peer_id:
                        continue
                    target_name = await room.name_of(target)
                    target_ip = room.ip_of(target)
                    if action == "ban" and target_ip:
                        guard.ban(target_ip, HOST_BAN_SECONDS)
                        room.remember_ban(target_ip, target_name, target)
                    await kick_peer(
                        target,
                        {
                            "type": "kicked",
                            "message": (
                                "Хост забанил вас в этой комнате"
                                if action == "ban"
                                else "Хост удалил вас из комнаты"
                            ),
                            "banned": action == "ban",
                            "fromName": await room.name_of(peer_id),
                        },
                    )
                    log(
                        f"модерация: {peer_id} {'забанил' if action == 'ban' else 'кикнул'} "
                        f"{target} ({target_name}, IP {target_ip or '-'})"
                    )
                    continue

                if message_type == "media-state":
                    # Состояние камеры/микрофона/экрана запоминаем: участник,
                    # который перезашёл в комнату, получит снимок в welcome и
                    # сразу увидит плитку демонстрации. Поле from подставляет
                    # сервер — подделать чужой экран нельзя.
                    message["from"] = peer_id
                    message.update(room.set_media_state(peer_id, message))

                if message_type == "chat":
                    text = str(message.get("text") or "")[:MAX_CHAT_LENGTH].strip()
                    if not text:
                        continue
                    message["text"] = text
                    message["name"] = await room.name_of(peer_id)

                if message_type == "file":
                    # Файл остаётся на диске отправителя: сервер запоминает
                    # только метаданные и порт его раздатчика. Ссылку собирает
                    # сам сервер (/api/files/<id>/...), поэтому чужой адрес из
                    # приглашения в чат больше не попадает (отсюда были 404).
                    kind = str(message.get("kind") or "chat")[:16]
                    # Фильм с диска включает только хост комнаты: сервер
                    # перекодирует файлы своего компьютера, поэтому фильм гостя
                    # всё равно не откроется — объявление отклоняем.
                    if kind == "cinema" and not is_host:
                        log(f"peer {peer_id}: фильм с диска гостя отклонён")
                        continue
                    announced_hosts = room.set_hosts(peer_id, message.get("hosts"))
                    entry = room_files.announce(
                        str(message.get("fileId") or "").strip()[:64],
                        peer_id,
                        message.get("name"),
                        message.get("size"),
                        message.get("port"),
                        kind if kind in {"chat", "cinema"} else "chat",
                        message.get("roomPort"),
                        message.get("tunnel"),
                        message.get("scheme"),
                    )
                    if entry is None:
                        log(f"peer {peer_id}: объявление файла отклонено")
                        continue
                    if announced_hosts:
                        log(
                            "файл «%s»: адреса владельца %s"
                            % (entry["name"], ", ".join(announced_hosts))
                        )
                    message.pop("url", None)
                    message.pop("hosts", None)
                    message["fileId"] = entry["id"]
                    message["name"] = entry["name"]
                    message["size"] = entry["size"]
                    message["kind"] = entry["kind"]
                    # Клиент не должен видеть служебный флаг: он про резервный
                    # путь сервера, а не про содержимое объявления.
                    message.pop("tunnel", None)

                if message_type == "image":
                    # Картинка из буфера/скриншот: байты уже лежат в памяти
                    # сервера (/api/chat/images), тут только объявление о ней.
                    # Чужой imageId подставить нельзя: владелец проверяется.
                    payload_id = str(message.get("imageId") or "").strip()[:64]
                    entry = chat_images.get(payload_id)
                    owner_id = str(entry.get("peerId") or "") if entry else ""
                    allowed = bool(entry) and (
                        owner_id == peer_id
                        or (owner_id == "local" and is_host)
                    )
                    if not allowed:
                        log(
                            "peer %s: картинка %s отклонена"
                            % (peer_id, payload_id[:8] or "-")
                        )
                        continue
                    message["imageId"] = entry["id"]
                    message["mime"] = entry["mime"]
                    message["size"] = entry["size"]
                    message["width"] = entry["width"]
                    message["height"] = entry["height"]

                target = message.get("to")
                if message_type in {"description", "ice"} and target:
                    target_ws = await room.get(str(target))
                    if target_ws is not None:
                        message.setdefault("fromName", await room.name_of(peer_id))
                        await _safe_send(target_ws, message)
                    else:
                        log(f"peer {peer_id}: адресат {target} не найден")
                    continue

                message.setdefault("fromName", await room.name_of(peer_id))
                if message_type in {"cinema_load", "cinema_sync", "cinema_stop"}:
                    # Интернет-потоком управляет только ведущий: чужие команды
                    # не рассылаем, иначе зритель уводит фильм у всех.
                    if not room.cinema_can_control(peer_id):
                        continue
                    # Аудиодорожку фильма переключает ведущий: зритель не должен
                    # менять звук остальным участникам комнаты.
                    if (
                        message_type == "cinema_sync"
                        and str(message.get("action") or "") == "audio"
                        and not room.cinema_can_set_audio(peer_id)
                    ):
                        continue
                    # Отправителя подставляет сервер: клиент не подделает ведущего.
                    message["from"] = peer_id
                    if message_type == "cinema_load":
                        source = (
                            message.get("source")
                            if isinstance(message.get("source"), dict)
                            else {}
                        )
                        if (
                            str(source.get("provider") or "") == "room"
                            and not is_host
                        ):
                            # Файл гостя лежит на его компьютере: ffmpeg сервера
                            # его не прочитает, поэтому фильм не включаем.
                            log(f"peer {peer_id}: фильм с диска гостя не включён")
                            continue
                        room.set_cinema(message)
                    elif message_type == "cinema_sync":
                        room.merge_cinema_sync(message)
                    else:
                        room.set_cinema(None)
                        # Просмотр завершён для всех: ffmpeg-потоки зрителей
                        # больше не нужны и не должны читать диск.
                        if cinema_streams is not None:
                            await run_blocking(
                                cinema_streams.stop_all, "просмотр завершён"
                            )
                for other_ws in (await room.others(peer_id)).values():
                    await _safe_send(other_ws, message)

                if message_type == "leave":
                    break
        except WebSocketDisconnect:
            pass
        except (ValueError, TypeError) as exc:
            log(f"peer {peer_id}: некорректное сообщение ({exc})")
        except Exception as exc:  # noqa: BLE001
            log(f"peer {peer_id}: ошибка websocket ({exc})")
        finally:
            await room.remove(peer_id)
            host_left = room.clear_host(peer_id)
            # Участник вышел — его файлы и фильм из кинозала больше недоступны.
            room_files.drop_peer(peer_id)
            # Картинки из буфера вышедшего участника тоже забываем: память
            # сервера не должна держать чужие скриншоты.
            chat_images.drop_peer(peer_id)
            # Открытые передачи через WS закрываем: получатель не должен
            # ждать кусков от участника, которого уже нет в комнате.
            if file_tunnels.close_peer(peer_id):
                log(f"peer {peer_id}: передачи файлов через WS закрыты")
            # Ведущий потока вышел: фильм снимаем у всех, иначе зрители
            # остаются с «вечным» чужим ведущим и без управления.
            cinema_left = room.clear_cinema_leader(peer_id)
            if cinema_left and cinema_streams is not None:
                # Ведущий ушёл вместе с фильмом: его ffmpeg на сервере
                # останавливаем, иначе процесс читает файл без зрителей.
                await run_blocking(cinema_streams.stop_all, "ведущий вышел")
            if lan_ctl is not None:
                await run_blocking(lan_ctl.drop_peer, peer_id)
                lan_ctl.set_room_ips(list(room.lan_ips_now().values()))
            for other_ws in (await room.others(peer_id)).values():
                await _safe_send(other_ws, {"type": "peer-left", "peerId": peer_id})
                if host_left:
                    await _safe_send(other_ws, {"type": "host", "peerId": ""})
                if cinema_left:
                    await _safe_send(
                        other_ws,
                        {
                            "type": "cinema_stop",
                            "fromName": "Ведущий",
                            "reason": "leader-left",
                        },
                    )
            changed_tables = tables.drop_peer(peer_id)
            for table_id in changed_tables:
                await game_broadcast(table_id)
                ensure_bot_pump(table_id)
            log(f"peer {peer_id} отключился (в комнате: {room.count_now()})")

    return app


# --------------------------------------------------------------------------- #
#  Запуск uvicorn в фоне
# --------------------------------------------------------------------------- #
_ipv6_servers_lock = threading.Lock()
_ipv6_servers: List[Any] = []
# Реальные слушатели IPv6 по портам: порт есть в множестве, только пока
# параллельный uvicorn-сервер запущен. По нему интерфейс узнаёт, работает ли
# IPv6-ссылка (в APK слушатель не поднимается, при занятом порте — тоже).
_ipv6_listen_ok: set = set()
_ipv6_listen_errors: Dict[int, str] = {}
FIREWALL_RULE_PREFIX = "GarnyDS TCP"


def _set_ipv6_listener_state(port: int, ok: bool, error: str = "") -> None:
    """Запоминает, слушает ли IPv6-сервер порт (и текст последней ошибки)."""
    try:
        number = int(port)
    except (TypeError, ValueError):
        return
    with _ipv6_servers_lock:
        if ok:
            _ipv6_listen_ok.add(number)
            _ipv6_listen_errors.pop(number, None)
        else:
            _ipv6_listen_ok.discard(number)
            if error:
                _ipv6_listen_errors[number] = str(error)


def ipv6_listener_running(port: int) -> bool:
    """True, если IPv6-слушатель этого порта реально запущен."""
    try:
        number = int(port)
    except (TypeError, ValueError):
        return False
    with _ipv6_servers_lock:
        return number in _ipv6_listen_ok


def ipv6_listen_error(port: int) -> str:
    """Текст последней ошибки запуска IPv6-слушателя (пусто, если её нет)."""
    try:
        number = int(port)
    except (TypeError, ValueError):
        return ""
    with _ipv6_servers_lock:
        return str(_ipv6_listen_errors.get(number, ""))


def _run_netsh(args: Sequence[str]) -> int:
    """Вызов netsh без окна консоли; код возврата (1 — ошибка или нет прав)."""
    try:
        completed = subprocess.run(
            ["netsh", *args],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 1
    return int(completed.returncode)


def ensure_firewall_rules(ports: Sequence[int]) -> List[int]:
    """Разрешает входящий TCP на порты комнаты в брандмауэре Windows.

    Правило без ``remoteip`` действует сразу и для IPv4, и для IPv6,
    поэтому отдельный протокол не указывается. Нужны права администратора:
    без них netsh вернёт ошибку, порты останутся как были, а IPv4/IPv6
    продолжат работать (брандмауэр спросит пользователя при подключении).
    """
    if os.name != "nt" or IS_ANDROID:
        return []
    allowed: List[int] = []
    for port in ports:
        try:
            number = int(port)
        except (TypeError, ValueError):
            continue
        if not 1 <= number <= 65535:
            continue
        rule = "%s %d" % (FIREWALL_RULE_PREFIX, number)
        # Пересоздаём правило: так обновляется его действие после смены сети.
        _run_netsh(["advfirewall", "firewall", "delete", "rule", "name=%s" % rule])
        code = _run_netsh(
            [
                "advfirewall",
                "firewall",
                "add",
                "rule",
                "name=%s" % rule,
                "dir=in",
                "action=allow",
                "protocol=TCP",
                "localport=%d" % number,
                "profile=any",
                "enable=yes",
            ]
        )
        if code == 0:
            allowed.append(number)
    if allowed:
        log(
            "Брандмауэр: входящий TCP открыт (IPv4 и IPv6) — %s"
            % ", ".join(str(item) for item in allowed)
        )
    else:
        log("Брандмауэр: правила не добавлены (нужны права администратора)")
    return allowed


def _ipv6_listen_socket(port: int) -> Optional[socket.socket]:
    """Слушающий сокет IPv6-only; ``None``, если IPv6 нет или порт занят."""
    if not _ipv6_supported():
        _set_ipv6_listener_state(port, False, "IPv6 не поддерживается системой")
        return None
    sock = None
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        # V6ONLY: IPv4 остаётся за отдельным сервером на 0.0.0.0, поэтому
        # ошибка IPv6-сокета не может задеть уже работающий IPv4.
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("::", int(port)))
        sock.listen(2048)
        sock.set_inheritable(True)
        return sock
    except OSError as exc:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        log("IPv6: порт %d недоступен (%s) — работаем только по IPv4" % (int(port), exc))
        _set_ipv6_listener_state(port, False, "порт недоступен: %s" % exc)
        return None


def start_ipv6_server(
    app: Any,
    port: int,
    certificates: Optional[tuple] = None,
    name: str = "GarnyDS-IPv6",
) -> Optional[Any]:
    """Второй uvicorn-сервер на том же приложении, но только для IPv6.

    Любая ошибка (IPv6 отключён, порт занят, uvicorn не принимает готовый
    сокет) гасится в лог: IPv4-сервер уже работает и не должен падать.
    ``lifespan="off"`` обязателен — повторный lifespan закрыл бы правила
    UPnP и виртуальную LAN уже запущенной комнаты.

    В APK второй слушатель не поднимается: сервер на телефоне открыт на
    локальном адресе, а IPv6-сокет там только мешает запуску.
    """
    if IS_ANDROID:
        _set_ipv6_listener_state(port, False, "в APK IPv6-слушатель не поднимается")
        return None
    sock = _ipv6_listen_socket(port)
    if sock is None:
        return None
    try:
        import uvicorn
    except Exception as exc:  # noqa: BLE001
        log("IPv6: uvicorn недоступен (%s) — работаем только по IPv4" % exc)
        _set_ipv6_listener_state(port, False, "uvicorn недоступен: %s" % exc)
        try:
            sock.close()
        except OSError:
            pass
        return None
    options: Dict[str, Any] = {
        "app": app,
        "log_level": "warning",
        "access_log": False,
        "ws": "wsproto" if IS_ANDROID else "websockets-sansio",
        "ws_max_size": MAX_WS_MESSAGE_BYTES,
        "loop": "asyncio",
        "lifespan": "off",
    }
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    try:
        config = uvicorn.Config(**options)
        # Тот же TLS-контекст, что у IPv4-сервера: контекст кэширован по
        # файлам сертификата, второй экземпляр не создаёт.
        apply_tls(config)
        server = uvicorn.Server(config)
    except Exception as exc:  # noqa: BLE001
        log("IPv6: не удалось создать сервер (%s) — работаем по IPv4" % exc)
        _set_ipv6_listener_state(port, False, "не удалось создать сервер: %s" % exc)
        try:
            sock.close()
        except OSError:
            pass
        return None
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]

    def _serve() -> None:
        try:
            server.run(sockets=[sock])
        except Exception as exc:  # noqa: BLE001
            log("IPv6: сервер остановлен (%s)" % exc)
            _set_ipv6_listener_state(port, False, str(exc))
        finally:
            _set_ipv6_listener_state(port, False)
            try:
                sock.close()
            except OSError:
                pass

    thread = threading.Thread(target=_serve, name=name, daemon=True)
    thread.start()
    _set_ipv6_listener_state(port, True)
    with _ipv6_servers_lock:
        _ipv6_servers.append(server)
    log(
        "IPv6: параллельный сервер поднят на [%s]:%d"
        % (global_ipv6_address() or "::", int(port))
    )
    return server


def stop_ipv6_servers() -> None:
    """Останавливает IPv6-дубли (IPv4-серверы закрываются своим кодом)."""
    with _ipv6_servers_lock:
        servers = list(_ipv6_servers)
        _ipv6_servers.clear()
        _ipv6_listen_ok.clear()
    for server in servers:
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            continue


def start_server(
    port: int,
    registry: Optional[FileRegistry] = None,
    share_port: int = 0,
    upnp: Optional[UpnpController] = None,
) -> Any:
    import uvicorn

    ensure_standard_streams()
    app = create_app(
        host_port=port,
        host_mode=True,
        registry=registry,
        share_port=share_port,
        upnp=upnp,
    )
    certificates = ensure_certificates()
    options: Dict[str, Any] = {
        "app": app,
        "host": "0.0.0.0",
        "port": port,
        "log_level": "warning",
        "access_log": False,
        # На телефоне — реализация wsproto (чистый Python): её колесо ставится
        # в APK без компиляции, в отличие от websockets с C-ускорением.
        "ws": "wsproto" if IS_ANDROID else "websockets-sansio",
        "ws_max_size": MAX_WS_MESSAGE_BYTES,
        "loop": "asyncio",
        "lifespan": "on",
    }
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    config = uvicorn.Config(**options)
    if certificates:
        # Только TLS 1.2/1.3: свой контекст перекрывает дефолтный из uvicorn.
        apply_tls(config)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    thread = threading.Thread(target=server.run, name="GarnyDS-Server", daemon=True)
    thread.start()
    # Параллельный IPv6-слушатель на том же порту: то же приложение, свой
    # сокет [::]. Любая ошибка внутри не влияет на IPv4-сервер выше.
    start_ipv6_server(app, port, certificates, name="GarnyDS-IPv6")
    return server


def wait_for_server(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.15)
    return False


# --------------------------------------------------------------------------- #
#  Экономия ресурсов: автоопределение запущенной игры
# --------------------------------------------------------------------------- #
# Проверка ограничена именем файла процесса: OpenProcess с
# PROCESS_QUERY_LIMITED_INFORMATION не читает память и не мешает античитам —
# это тот же запрос, что делает диспетчер задач. Список расширяется в
# config.json (``perf_games``), исключения — в ``perf_ignore``.
GAME_PROCESS_HINTS: Tuple[str, ...] = (
    "cs2.exe",
    "csgo.exe",
    "dota2.exe",
    "valorant.exe",
    "league of legends.exe",
    "gta5.exe",
    "gtav.exe",
    "rdr2.exe",
    "r5apex.exe",
    "rust.exe",
    "worldoftanks.exe",
    "worldofwarships.exe",
    "warthunder.exe",
    "crossout.exe",
    "escapefromtarkov.exe",
    "tslgame.exe",
    "pubg.exe",
    "fortniteclient-win64-shipping.exe",
    "modernwarfare.exe",
    "cod.exe",
    "destiny2.exe",
    "rainbowsix.exe",
    "overwatch.exe",
    "squad.exe",
    "arma3.exe",
    "dayz.exe",
    "thefinals.exe",
    "helldivers2.exe",
    "palworld.exe",
    "phasmophobia.exe",
    "deadbydaylight.exe",
    "genshinimpact.exe",
    "starrail.exe",
    "warframe.exe",
    "pathofexile.exe",
    "eldenring.exe",
    "bg3.exe",
    "hunt.exe",
    "minecraft.exe",
    "javaw.exe",
    "robloxplayerbeta.exe",
    "hd-player.exe",
    "memu.exe",
    "bluestacks.exe",
)

# Эти процессы в полноэкранном режиме игрой не считаем: браузер с фильмом,
# редактор кода или сам GarnyDS не должны включать экономию.
IGNORED_PROCESS_HINTS: Tuple[str, ...] = (
    "explorer.exe",
    "chrome.exe",
    "msedge.exe",
    "msedgewebview2.exe",
    "firefox.exe",
    "opera.exe",
    "brave.exe",
    "vivaldi.exe",
    "code.exe",
    "notepad.exe",
    "vlc.exe",
    "wmplayer.exe",
    "mpc-hc64.exe",
    "python.exe",
    "pythonw.exe",
    "garnyds.exe",
)

# Опрос переднего окна стоит копейки, но клиент спрашивает его раз в 10 секунд —
# кэш на 5 секунд убирает лишние обращения при частых запросах.
_GAME_PROBE_TTL = 5.0
_game_probe_cache: Dict[str, Any] = {"stamp": 0.0, "value": {}}


def _win_foreground_process() -> Tuple[str, str]:
    """Имя exe и заголовок окна на переднем плане (вне Windows — пустые строки)."""
    if os.name != "nt":
        return "", ""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    title = ""
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length > 0:
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return "", title
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(
        process_query_limited_information, False, pid.value
    )
    if not handle:
        return "", title
    try:
        size = wintypes.DWORD(1024)
        path_buffer = ctypes.create_unicode_buffer(int(size.value))
        if kernel32.QueryFullProcessImageNameW(
            handle, 0, path_buffer, ctypes.byref(size)
        ):
            return os.path.basename(path_buffer.value), title
    finally:
        kernel32.CloseHandle(handle)
    return "", title


def _win_foreground_fullscreen() -> bool:
    """Окно на переднем плане занимает весь экран без рамки (похоже на игру)."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    # Развёрнутое окно с заголовком — это браузер или проводник, не игра.
    if user32.IsZoomed(hwnd):
        return False
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    width = int(user32.GetSystemMetrics(0))
    height = int(user32.GetSystemMetrics(1))
    if width <= 0 or height <= 0:
        return False
    return (
        rect.left <= 0
        and rect.top <= 0
        and rect.right >= width
        and rect.bottom >= height
    )


def _perf_process_names(values: Any) -> set:
    """Приводит список из конфига к именам процессов с расширением .exe."""
    result = set()
    for item in values or []:
        name = str(item or "").strip().lower()
        if not name:
            continue
        result.add(name if name.endswith(".exe") else name + ".exe")
    return result


def detect_game_mode(force: bool = False) -> Dict[str, Any]:
    """Определяет, запущена ли игра на переднем плане.

    Возвращает словарь ``active``/``game``/``process``/``title``/``reason``/
    ``auto``/``checked``. Результат кэшируется на ``_GAME_PROBE_TTL`` секунд,
    поэтому частые запросы клиента не дёргают WinAPI.
    """
    now = time.monotonic()
    cached = _game_probe_cache.get("value") or {}
    if (
        not force
        and cached
        and now - float(_game_probe_cache.get("stamp") or 0.0) < _GAME_PROBE_TTL
    ):
        return cached

    config = load_config()
    games = {name.lower() for name in GAME_PROCESS_HINTS}
    games |= _perf_process_names(config.get("perf_games"))
    ignored = {name.lower() for name in IGNORED_PROCESS_HINTS}
    ignored |= _perf_process_names(config.get("perf_ignore"))

    process, title = _win_foreground_process()
    lowered = process.lower()
    active = False
    reason = ""
    if lowered and lowered not in ignored:
        if lowered in games:
            active = True
            reason = "process"
        elif _win_foreground_fullscreen():
            active = True
            reason = "fullscreen"

    name = process.rsplit(".", 1)[0] if process else ""
    if active and not name:
        name = title[:60]
    result: Dict[str, Any] = {
        "active": active,
        "game": name,
        "process": process,
        "title": title[:120],
        "reason": reason,
        "auto": bool(config.get("perf_auto", True)),
        "checked": time.time(),
    }
    previous = bool(cached.get("active"))
    _game_probe_cache["stamp"] = now
    _game_probe_cache["value"] = result
    if active != previous:
        log(
            "Игра на переднем плане: "
            + (f"{name or title or process} ({reason})" if active else "нет")
        )
    return result


# --------------------------------------------------------------------------- #
#  Очистка профиля WebView2 (кэш и отчёты о падениях)
# --------------------------------------------------------------------------- #
# Edge не ограничивает дисковый кэш: за месяцы работы папка webview доходит до
# сотен мегабайт. Удаляются только кэш и дампы падений — имя, пароль комнаты и
# список STUN лежат в других файлах профиля.
WEBVIEW_CACHE_LIMIT_BYTES = 300 * 1024 * 1024


def _dir_size(root: Path) -> int:
    total = 0
    for item in root.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _purge_files(root: Path) -> int:
    """Удаляет файлы каталога (рекурсивно) и возвращает освобождённые байты."""
    freed = 0
    for item in root.rglob("*"):
        try:
            if not item.is_file():
                continue
            size = item.stat().st_size
            item.unlink()
            freed += size
        except OSError:
            continue
    return freed


def trim_webview_cache(storage: Path) -> None:
    """Убирает крэш-дампы и разросшийся дисковый кэш профиля WebView2."""
    try:
        root = storage / "EBWebView"
        if not root.is_dir():
            root = storage
        if not root.is_dir():
            return
        freed = 0
        for folder in (
            root / "Crashpad" / "reports",
            root / "Crashpad" / "attachments",
        ):
            if folder.is_dir():
                freed += _purge_files(folder)
        cache = root / "Default" / "Cache" / "Cache_Data"
        if cache.is_dir() and _dir_size(cache) > WEBVIEW_CACHE_LIMIT_BYTES:
            freed += _purge_files(cache)
    except OSError as exc:
        log(f"WebView2: не удалось почистить кэш: {exc}")
        return
    if freed:
        log(f"WebView2: очищено {freed // (1024 * 1024)} МБ кэша и отчётов о сбоях")


# --------------------------------------------------------------------------- #
#  Настройка WebView2 (доступ к камере/микрофону по HTTP)
# --------------------------------------------------------------------------- #
def configure_webview2(port: int) -> None:
    """Разрешаем камеру/микрофон/демонстрацию экрана в Edge WebView2.

    Интерфейс открывается с https://127.0.0.1:<port> по самоподписанному
    сертификату, поэтому помечаем локальные адреса как безопасные. Сама ошибка
    сертификата снимается настройкой pywebview ``IGNORE_SSL_ERRORS`` (см. main):
    ``--ignore-certificate-errors`` здесь бесполезен — WebView2 игнорирует
    переменную окружения, если аргументы заданы в CreationProperties.
    Отдельные флаги включают захват экрана (getDisplayMedia).
    Автовыбор источника («--auto-select-desktop-capture-source») и
    «--use-fake-ui-for-media-stream» намеренно не используются: они закрывают
    диалог выбора молча, из-за чего галочка «Поделиться системным звуком» не
    появляется и собеседник слышит тишину. Разрешения камеры/микрофона выдаёт
    attach_webview2_media() через PermissionRequested.
    """
    origins = [
        f"https://127.0.0.1:{port}",
        f"https://localhost:{port}",
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        "https://127.0.0.1",
        "https://localhost",
        "http://127.0.0.1",
        "http://localhost",
    ]
    for ip in collect_ipv4_addresses():
        origins.append(f"https://{ip}:{port}")
        origins.append(f"http://{ip}:{port}")

    flags = [
        "--ignore-certificate-errors",
        # ВАЖНО: без --use-fake-ui-for-media-stream — этот флаг глушит диалог
        # выбора источника, из-за чего getDisplayMedia сразу отдаёт экран без
        # системного звука. Разрешения камеры/микрофона выдаёт
        # attach_webview2_media() через PermissionRequested.
        "--enable-media-stream",
        "--allow-running-insecure-content",
        "--autoplay-policy=no-user-gesture-required",
        "--unsafely-treat-insecure-origin-as-secure=" + ",".join(origins),
        "--enable-usermedia-screen-capturing",
        "--allow-http-screen-capture",
        # Экономия памяти и диска у WebView2: без крэш-дампов, с ограниченным
        # дисковым кэшем (по умолчанию Edge растёт до сотен мегабайт) и кучей
        # JS 512 МБ — при 8 участниках этого достаточно.
        "--disable-breakpad",
        "--disk-cache-size=67108864",
        "--media-cache-size=16777216",
        "--js-flags=--max-old-space-size=512",
        # Окно перекрыли другим приложением — это не «свернуто»: без этих
        # флагов Chromium душит таймеры и считает окно скрытым, из-за чего
        # кинозал (heartbeat, сверка времени) и звонок замирали в фоне.
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-features=BlockInsecurePrivateNetworkRequests,"
        "PrivateNetworkAccessSendPreflights,"
        "PrivateNetworkAccessRespectPreflightResults,"
        "CalculateNativeWinOcclusion",
    ]
    previous = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    combined = (previous + " " + " ".join(flags)).strip()
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = combined
    log(f"WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = {combined}")


# Обработчик ставится один раз: подписка выполняется и по events.loaded, и из
# webview.start(func=...) — повторная установка дала бы дубли событий.
_media_permissions_attached = False
_media_probe_attempts = 0


def attach_webview2_media(window: Any) -> bool:
    """Разрешает камеру/микрофон и оставляет выбор источника при захвате экрана.

    pywebview (движок edgechromium) не обрабатывает ``PermissionRequested``,
    поэтому без этого запросы getUserMedia отклонялись бы. Здесь они получают
    ``Allow``, а ``ScreenCaptureStarting`` остаётся необработанным
    (``Handled = False``) — тогда WebView2 показывает штатный диалог выбора
    источника с галочкой «Поделиться системным звуком», которая и добавляет
    аудиодорожку демонстрации экрана.

    Возвращает True, когда обработчики установлены (или уже были установлены).
    """
    global _media_permissions_attached
    if _media_permissions_attached:
        return True
    try:
        return _attach_webview2_media(window)
    except Exception as exc:  # noqa: BLE001
        log(f"WebView2: ошибка настройки разрешений: {exc!r}")
        return False


def _attach_webview2_media(window: Any) -> bool:
    global _media_permissions_attached, _media_probe_attempts
    from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

    try:
        from System import Action
    except Exception:  # noqa: BLE001
        Action = None  # type: ignore[assignment]

    _media_probe_attempts += 1
    verbose = _media_probe_attempts <= 3 or _media_probe_attempts % 10 == 0
    native = getattr(window, "native", None)
    control = getattr(native, "webview", None)
    if control is None:
        if verbose:
            log(f"WebView2: окно ещё не создано (попытка {_media_probe_attempts})")
        return False

    attached = {"done": False, "core": False}

    def subscribe() -> None:
        global _media_permissions_attached
        if attached["done"]:
            return
        # CoreWebView2 доступен только из UI-потока WebView2.
        core = getattr(control, "CoreWebView2", None)
        if core is None:
            if verbose:
                log("WebView2: CoreWebView2 ещё создаётся")
            return
        attached["core"] = True

        def on_permission_requested(sender, args) -> None:
            try:
                kind = str(getattr(args, "PermissionKind", "") or "")
                args.State = CoreWebView2PermissionState.Allow
                log(f"WebView2: разрешение {kind} — Allow ({getattr(args, 'Uri', '')})")
            except Exception as exc:  # noqa: BLE001
                log(f"WebView2: не удалось выдать разрешение: {exc}")

        def on_screen_capture_starting(sender, args) -> None:
            try:
                # Диалог не перехватываем: пользователь сам выбирает экран/окно
                # и отмечает «Поделиться системным звуком».
                args.Handled = False
                args.Cancel = False
                log("WebView2: запрос захвата экрана — показываю выбор источника")
            except Exception as exc:  # noqa: BLE001
                log(f"WebView2: не удалось обработать ScreenCaptureStarting: {exc}")

        try:
            core.PermissionRequested += on_permission_requested
            attached["done"] = True
        except Exception as exc:  # noqa: BLE001
            log(f"WebView2: не удалось подписаться на PermissionRequested: {exc!r}")
        try:
            core.ScreenCaptureStarting += on_screen_capture_starting
            attached["done"] = True
        except Exception as exc:  # noqa: BLE001
            log(f"WebView2: событие ScreenCaptureStarting недоступно: {exc!r}")
        if attached["done"]:
            _media_permissions_attached = True
            log("WebView2: медиа-разрешения настроены (камера, микрофон, выбор источника экрана)")

    # CoreWebView2 и его COM-события доступны только в UI-потоке WinForms,
    # а pywebview зовёт обработчики событий из фонового потока.
    try:
        need_invoke = bool(getattr(control, "InvokeRequired", False))
        if verbose:
            log(
                "WebView2: окно готово, InvokeRequired=%s, handle=%s"
                % (need_invoke, bool(getattr(control, "IsHandleCreated", False)))
            )
        if Action is not None and need_invoke:
            # BeginInvoke не блокирует поток ожидания: подписка выполнится в
            # UI-потоке, а bootstrap проверит результат на следующем шаге.
            control.BeginInvoke(Action(subscribe))
            return False
        subscribe()
    except Exception as exc:  # noqa: BLE001
        log(f"WebView2: не удалось настроить разрешения: {exc!r}")
        return False
    return attached["done"]



# --------------------------------------------------------------------------- #
#  main
# --------------------------------------------------------------------------- #
def run_server_only(
    port: int,
    registry: Optional[FileRegistry] = None,
    share_port: int = 0,
    upnp: Optional[UpnpController] = None,
) -> int:
    import uvicorn

    # Сертификат уже обновлён в main(): повторная ротация здесь развела бы
    # сертификаты сигналинга и раздатчика файлов, поднятого раньше.
    app = create_app(
        host_port=port,
        host_mode=True,
        registry=registry,
        share_port=share_port,
        upnp=upnp,
    )
    certificates = ensure_certificates()
    scheme = "https" if certificates else "http"
    log(f"GarnyDS сервер: {scheme}://0.0.0.0:{port}")
    for ip in collect_ipv4_addresses():
        log(f"  доступен по адресу {scheme}://{ip}:{port} ({describe_ip(ip)})")
        if share_port:
            log(f"  раздача файлов: {scheme}://{ip}:{share_port}")
    options: Dict[str, Any] = {
        "host": "0.0.0.0",
        "port": port,
        "log_level": "info",
        "ws": "wsproto" if IS_ANDROID else "websockets-sansio",
        "ws_max_size": MAX_WS_MESSAGE_BYTES,
    }
    if certificates:
        options["ssl_certfile"] = str(certificates[0])
        options["ssl_keyfile"] = str(certificates[1])
    config = uvicorn.Config(app, **options)
    if certificates:
        apply_tls(config)
    server = uvicorn.Server(config)
    # Параллельный IPv6-слушатель: сервер без окна тоже доступен по IPv6.
    # Адреса попадают в журнал только если слушатель реально поднялся:
    # в APK и при занятом порте IPv6-доступа нет.
    if start_ipv6_server(app, port, certificates, name="GarnyDS-IPv6") is not None:
        for ipv6 in collect_ipv6_addresses():
            log(f"  доступен по IPv6: {scheme}://[{ipv6}]:{port}")
            if share_port:
                log(f"  раздача файлов: {scheme}://[{ipv6}]:{share_port}")
    try:
        server.run()
    finally:
        stop_ipv6_servers()
        shutdown_upnp("server-only-exit")
        if lan_vpn is not None:
            lan_vpn.shutdown("server-only-exit")
    return 0


# --------------------------------------------------------------------------- #
#  Мост pywebview <-> Python: выбор файла и потоковое сохранение
# --------------------------------------------------------------------------- #
def _set_clipboard_text(text: str) -> bool:
    """Кладёт Unicode-текст в системный буфер обмена Windows через user32."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.CloseClipboard.restype = wintypes.BOOL

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.02)
    if not opened:
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        data = (text + "\x00").encode("utf-16-le")
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _first_path(value: Any) -> str:
    """pywebview возвращает str или последовательность путей."""
    if not value:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str) and item:
                return item
    return ""


# Пути последнего перетаскивания живут в буфере не дольше 3 секунд: JS
# забирает их сразу после события drop, а старые пути не должны попасть
# в следующую отправку.
DROP_PATHS_TTL = 3.0


class DownloadCancelled(Exception):
    """Пользователь нажал «Отменить» в карточке файла: скачивание прервано."""


class DesktopApi:
    """JS-мост окна: системный диалог выбора файла и скачивание по ссылке."""

    def __init__(self, downloads: Optional[Path] = None) -> None:
        self._downloads_dir = downloads or (data_dir() / "downloads")
        self._lock = threading.Lock()
        self._fullscreen = False
        # Замок полного экрана: enterCinemaFullscreen и обработчик
        # fullscreenchange приходят из JS почти одновременно, а pywebview
        # умеет только переключение — два параллельных вызова рассинхронят окно.
        self._fs_lock = threading.Lock()
        # Реальные пути файлов из нативного drop окна pywebview. Буфер
        # заполняет обработчик DOM-события, а JS забирает его через
        # consume_dropped_paths(), поэтому доступ закрыт отдельным замком.
        self._dropped_paths: List[str] = []
        self._dropped_at: float = 0.0
        self._drop_lock = threading.Lock()
        # Плавающие окна настольных партий: номер стола -> окно pywebview.
        # Главное окно и адрес локального сервера нужны, чтобы открыть второе
        # окно на ту же страницу с флагами ?mini=1&table=….
        self._mini: Dict[str, Any] = {}
        self._mini_lock = threading.Lock()
        # Создание окна — долгая операция (WebView2), её не держим под общим
        # замком списка окон.
        self._mini_create_lock = threading.Lock()
        # Идущие скачивания файлов из чата: токен из JS -> событие отмены и
        # HTTP-ответ. Кнопка «Отменить» в карточке файла вызывает
        # cancel_download(token): чтение потока прерывается, .part удаляется.
        self._downloads: Dict[str, Dict[str, Any]] = {}
        self._download_lock = threading.Lock()
        self._main_window: Optional[Any] = None
        self._base_url = ""

    def _fullscreen_window(self) -> Optional[Any]:
        """Главное окно pywebview (или активное, если это не окно партии).

        Плавающие окна партий (``on_top``) из полноэкранного режима исключены:
        иначе разворот кинозала в главном окне переключал бы маленькое окно.
        """
        import webview

        with self._mini_lock:
            mini = list(self._mini.values())
        try:
            active = webview.active_window()
        except Exception as exc:  # noqa: BLE001
            log(f"fullscreen: активное окно недоступно ({exc})")
            active = None
        if active is not None and active not in mini:
            return active
        windows = [item for item in (getattr(webview, "windows", []) or []) if item not in mini]
        return windows[0] if windows else None

    def _native_fullscreen(self, window: Optional[Any]) -> Optional[bool]:
        """Реальное состояние полного экрана окна на Windows.

        ``pywebview`` при ``toggle_fullscreen()`` не обновляет
        ``Window.fullscreen``, поэтому фактическое состояние берём у WinForms
        окна; на других платформах (и в тестах без GUI) — ``None``.
        """
        try:
            from webview.platforms.winforms import BrowserView
        except Exception:  # noqa: BLE001
            return None
        view = BrowserView.instances.get(getattr(window, "uid", ""))
        if view is None:
            return None
        return bool(getattr(view, "is_fullscreen", False))

    def _sync_fullscreen(self, window: Optional[Any]) -> bool:
        """Подтягивает ``self._fullscreen`` к фактическому состоянию окна."""
        native = self._native_fullscreen(window)
        if native is not None:
            self._fullscreen = native
        return bool(self._fullscreen)

    def _apply_fullscreen(self, desired: bool, action: str) -> bool:
        """Переводит окно в нужное состояние без рассинхрона (вызов под замком)."""
        desired = bool(desired)
        window = self._fullscreen_window()
        if window is None:
            log(f"{action}: окно ещё не создано")
            return bool(self._fullscreen)
        current = self._sync_fullscreen(window)
        if current == desired:
            return bool(self._fullscreen)
        try:
            window.toggle_fullscreen()
        except Exception as exc:  # noqa: BLE001
            log(f"{action}: недоступен ({exc})")
            return self._sync_fullscreen(window)
        self._fullscreen = desired
        log(f"{action}: {'полный экран' if desired else 'обычное окно'}")
        return bool(self._fullscreen)

    def toggle_fullscreen(self) -> bool:
        """Переключает полноэкранный режим окна Windows (без рамки и панели задач).

        Вызывается из JS через ``window.pywebview.api.toggle_fullscreen()``.
        Возвращает новое состояние: ``True`` — окно развёрнуто на весь монитор.
        """
        with self._fs_lock:
            window = self._fullscreen_window()
            if window is None:
                log("toggle_fullscreen: окно ещё не создано")
                return False
            desired = not self._sync_fullscreen(window)
            return self._apply_fullscreen(desired, "toggle_fullscreen")

    def is_fullscreen(self) -> bool:
        """Текущее состояние полноэкранного режима окна."""
        with self._fs_lock:
            window = self._fullscreen_window()
            if window is None:
                return bool(self._fullscreen)
            return self._sync_fullscreen(window)

    def set_fullscreen(self, state: bool = True) -> bool:
        """Включает или выключает нативный полноэкранный режим окна Windows.

        Вызывается из JS через ``window.pywebview.api.set_fullscreen(true/false)``:
        кнопка полного экрана в плеере кинозала переводит окно Windows в
        настоящий полный экран монитора, а выход возвращает обычное окно.
        Возвращает фактическое состояние окна после вызова.
        """
        with self._fs_lock:
            return self._apply_fullscreen(bool(state), "set_fullscreen")

    def remember_dropped_paths(self, paths: List[str]) -> int:
        """Запоминает реальные пути файлов из нативного drop окна pywebview.

        Вызывается из обработчика DOM-события ``drop`` (см. ``main``), а не из
        JS. Пустые пути и дубликаты отбрасываются, буфер заменяется целиком:
        перетаскивание всегда относится к последнему событию.
        """
        cleaned: List[str] = []
        for item in paths or []:
            value = str(item or "").strip()
            if value and value not in cleaned:
                cleaned.append(value)
        if not cleaned:
            return 0
        with self._drop_lock:
            self._dropped_paths = cleaned
            self._dropped_at = time.monotonic()
        log(f"drop: запомнено путей {len(cleaned)}")
        return len(cleaned)

    def consume_dropped_paths(self) -> List[str]:
        """Отдаёт пути последнего drop (не старше 3 секунд) и очищает буфер.

        Вызывается из JS через ``window.pywebview.api.consume_dropped_paths()``.
        Пустой список означает обычный браузер, смартфон или старый pywebview —
        тогда файл остаётся в памяти страницы и идёт через WS-туннель.
        """
        with self._drop_lock:
            fresh = bool(self._dropped_paths) and (
                time.monotonic() - self._dropped_at
            ) <= DROP_PATHS_TTL
            paths = list(self._dropped_paths) if fresh else []
            self._dropped_paths = []
            self._dropped_at = 0.0
        if paths:
            log(f"drop: отдано путей {len(paths)}")
        return paths

    def pick_file(self) -> str:
        """Открывает системный диалог и возвращает реальный путь к файлу."""
        import webview

        windows = list(getattr(webview, "windows", []) or [])
        window = windows[0] if windows else None
        if window is None:
            log("pick_file: окно ещё не создано")
            return ""
        try:
            with self._lock:
                result = window.create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=False
                )
        except Exception as exc:  # noqa: BLE001
            log(f"pick_file: диалог недоступен ({exc})")
            return ""
        path = _first_path(result)
        log(f"pick_file: выбран {path or 'ничего'}")
        return path

    def open_external(self, url: str) -> bool:
        """Открывает ссылку-приглашение в системном браузере."""
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            return False
        try:
            opened = webbrowser.open(target)
        except Exception as exc:  # noqa: BLE001
            log(f"open_external: браузер недоступен ({exc})")
            return False
        log(f"open_external: {target} -> {opened}")
        return bool(opened)

    def copy_text(self, text: str) -> bool:
        """Копирует текст в системный буфер обмена (запасной путь для чата)."""
        value = str(text or "")
        if not value:
            return False
        try:
            return _set_clipboard_text(value)
        except Exception as exc:  # noqa: BLE001
            log(f"copy_text: буфер недоступен ({exc})")
            return False

    def game_mode(self, force: bool = False) -> Dict[str, Any]:
        """Запущена ли игра на переднем плане (для авто-режима экономии).

        Вызывается из JS через ``window.pywebview.api.game_mode()``.
        """
        try:
            return detect_game_mode(bool(force))
        except Exception as exc:  # noqa: BLE001
            log(f"game_mode: проверка недоступна ({exc})")
            return {"active": False, "game": "", "reason": "error"}

    def set_perf_auto(self, enabled: bool = True) -> Dict[str, Any]:
        """Запоминает выбор «экономить при запущенной игре» в config.json."""
        value = bool(enabled)
        try:
            save_config({"perf_auto": value})
        except Exception as exc:  # noqa: BLE001
            log(f"set_perf_auto: не удалось сохранить ({exc})")
            return {"auto": value, "saved": False}
        log(f"set_perf_auto: {value}")
        return {"auto": value, "saved": True}

    def perf_settings(self) -> Dict[str, Any]:
        """Текущие настройки экономии: авто-режим и дополнительные игры."""
        config = load_config()
        return {
            "auto": bool(config.get("perf_auto", True)),
            "games": [str(item) for item in (config.get("perf_games") or [])],
            "ignore": [str(item) for item in (config.get("perf_ignore") or [])],
        }

    def _download_begin(self, token: str) -> Tuple[str, threading.Event]:
        """Регистрирует скачивание и отдаёт ключ и событие его отмены."""
        event = threading.Event()
        base = str(token or "").strip() or "download"
        key = base
        with self._download_lock:
            # Повторный клик по тому же файлу не затирает прошлую запись:
            # иначе отмена закрыла бы чужой поток, а старый потерялся бы.
            if key in self._downloads:
                key = base + "#" + uuid.uuid4().hex[:8]
            self._downloads[key] = {
                "base": base,
                "cancel": event,
                "response": None,
                "done": 0,
                "total": 0,
            }
        return key, event

    def _download_attach(self, key: str, response: Any) -> None:
        """Запоминает ответ: отмена закроет его из другого потока."""
        length = 0
        try:
            headers = getattr(response, "headers", None)
            if headers is not None:
                length = int(headers.get("Content-Length") or 0)
        except Exception:  # noqa: BLE001
            length = 0
        with self._download_lock:
            item = self._downloads.get(key)
            if item is not None:
                item["response"] = response
                item["total"] = max(0, length)

    def _download_set_done(self, key: str, done: int) -> None:
        """Запоминает, сколько байт уже записано (для полосы в карточке)."""
        with self._download_lock:
            item = self._downloads.get(key)
            if item is not None:
                item["done"] = max(0, int(done or 0))

    def download_progress(self, token: str = "") -> Dict[str, Any]:
        """Сколько байт скачано: опрашивается из карточки файла во время загрузки.

        Вызывается из JS через ``window.pywebview.api.download_progress(token)``:
        сам pywebview о ходе работы другого метода не сообщает.
        """
        wanted = str(token or "").strip()
        with self._download_lock:
            for key, item in self._downloads.items():
                if wanted and key != wanted and item.get("base") != wanted:
                    continue
                event = item.get("cancel")
                return {
                    "active": True,
                    "done": int(item.get("done") or 0),
                    "total": int(item.get("total") or 0),
                    "cancelled": bool(event is not None and event.is_set()),
                }
        return {"active": False, "done": 0, "total": 0, "cancelled": False}

    def _download_end(self, key: str) -> None:
        """Убирает скачивание из реестра (файл сохранён, отменён или сорвался)."""
        with self._download_lock:
            self._downloads.pop(key, None)

    def cancel_download(self, token: str = "") -> bool:
        """Прерывает скачивание файла из чата (кнопка «Отменить» в карточке)."""
        wanted = str(token or "").strip()
        with self._download_lock:
            items = [
                dict(item)
                for key, item in self._downloads.items()
                if not wanted or key == wanted or item.get("base") == wanted
            ]
        if not items:
            return False
        for item in items:
            event = item.get("cancel")
            if event is not None:
                event.set()
            response = item.get("response")
            if response is not None:
                # Закрытие ответа из другого потока разблокирует read().
                try:
                    response.close()
                except Exception:  # noqa: BLE001
                    pass
        log(f"cancel_download: {wanted or 'все'} -> отмена ({len(items)})")
        return True

    def download_file(self, url: str, name: str = "", token: str = "") -> Dict[str, Any]:
        """Скачивает файл от отправителя потоком и сохраняет по выбору пользователя."""
        target_url = str(url or "").strip()
        if not target_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "Некорректная ссылка"}
        safe_name = clean_file_name(name or target_url.rsplit("/", 1)[-1] or "file")
        # Сначала проверяем ссылку: иначе диалог сохранения открывается, файл
        # создаётся пустым (.part) и «скачивание» висит до таймаута.
        probe_error = ""
        try:
            with open_peer_url(target_url, timeout=20, method="HEAD") as probe:
                status = int(getattr(probe, "status", 200) or 200)
        except Exception as exc:  # noqa: BLE001
            status = 0
            probe_error = str(exc)
        if status >= 400 and status not in {405, 501}:
            log(f"download_file: {target_url} -> HTTP {status}")
            return {
                "ok": False,
                "error": (
                    "файл недоступен (HTTP %d): передайте его в комнату заново"
                    % status
                ),
            }
        if probe_error and status == 0:
            log(f"download_file: {target_url} недоступен ({probe_error})")
            return {"ok": False, "error": f"файл недоступен: {probe_error}"}
        log(f"download_file: HEAD {status} — открываю диалог сохранения")
        destination = self._ask_save_path(safe_name)
        if destination is None:
            log(f"download_file: {safe_name} — сохранение отменено")
            return {"ok": False, "cancelled": True}
        partial = destination.with_name(destination.name + ".part")
        total = 0
        key, cancel = self._download_begin(token)
        try:
            with open_peer_url(target_url, timeout=60) as response:
                relax_stream_timeout(response, FILE_STREAM_TIMEOUT)
                self._download_attach(key, response)
                with open(partial, "wb") as handle:
                    while True:
                        if cancel.is_set():
                            raise DownloadCancelled()
                        chunk = response.read(262144)
                        if not chunk:
                            break
                        handle.write(chunk)
                        total += len(chunk)
                        self._download_set_done(key, total)
            if cancel.is_set():
                raise DownloadCancelled()
            partial.replace(destination)
        except DownloadCancelled:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            log(f"download_file: {target_url} -> остановлено пользователем")
            return {"ok": False, "cancelled": True, "stopped": True}
        except Exception as exc:  # noqa: BLE001
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            if cancel.is_set():
                # Отмена закрыла ответ: read() упал не из-за сети.
                log(f"download_file: {target_url} -> остановлено пользователем")
                return {"ok": False, "cancelled": True, "stopped": True}
            log(f"download_file: {target_url} -> ошибка ({exc})")
            return {"ok": False, "error": str(exc)}
        finally:
            self._download_end(key)
        log(f"download_file: сохранено {destination} ({human_size(total)})")
        return {"ok": True, "path": str(destination), "size": total}

    def open_downloads(self) -> str:
        folder = self._downloads_dir
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return ""
        if os.name == "nt":
            try:
                os.startfile(str(folder))  # type: ignore[attr-defined]
            except OSError:
                pass
        return str(folder)

    def _ask_save_path(self, filename: str) -> Optional[Path]:
        import webview

        try:
            self._downloads_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        windows = list(getattr(webview, "windows", []) or [])
        window = windows[0] if windows else None
        control = (
            getattr(getattr(window, "native", None), "webview", None)
            if window is not None
            else None
        )

        # pywebview зовёт js_api в фоновом потоке, а окно «Сохранить как» оттуда
        # не показывается — поэтому диалог открываем в UI-потоке (Invoke).
        def ask() -> str:
            if window is not None:
                try:
                    with self._lock:
                        result = window.create_file_dialog(
                            webview.SAVE_DIALOG,
                            directory=str(self._downloads_dir),
                            save_filename=filename,
                        )
                except Exception as exc:  # noqa: BLE001
                    log(f"download_file: диалог сохранения недоступен ({exc})")
                else:
                    # Отмена штатного диалога завершает выбор пути. Повторный
                    # диалог нужен только при сбое его открытия.
                    return _first_path(result)
            return self._ask_save_path_tk(filename)

        chosen = _invoke_ui(control, ask)
        return Path(str(chosen)) if chosen else None

    def _ask_save_path_tk(self, filename: str) -> str:
        """Диалог сохранения через tkinter (работает из фонового потока)."""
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
            chosen = filedialog.asksaveasfilename(
                title="Сохранить файл",
                initialdir=str(self._downloads_dir),
                initialfile=filename,
            )
        except Exception as exc:  # noqa: BLE001
            log(f"download_file: tkinter-диалог сохранения недоступен ({exc})")
            chosen = ""
        finally:
            if root is not None:
                try:
                    root.destroy()
                except Exception:  # noqa: BLE001
                    pass
        return str(chosen or "").strip()

    # --------------------- Плавающее окно настольной партии ------------------ #
    # Кнопка «В окно» в игровом зале открывает партию в отдельном компактном
    # окне поверх всех окон: можно ходить и параллельно заниматься другими
    # делами. Окно показывает тот же интерфейс с флагами ?mini=1&table=…,
    # поэтому правила, ходы, звуки и таймеры работают так же, как в главном.

    def _bind_window(self, window: Any, url: str) -> None:
        """Запоминает главное окно и адрес локального сервера (вызывает main)."""
        with self._mini_lock:
            self._main_window = window
            self._base_url = str(url or "").rstrip("/")

    def _mini_window(self, table_id: str) -> Optional[Any]:
        """Окно партии для стола ``table_id`` (или ``None``)."""
        with self._mini_lock:
            return self._mini.get(table_id)

    def _mini_geometry(self) -> Tuple[Optional[int], Optional[int]]:
        """Координаты окна партии: правый нижний угол основного экрана."""
        import webview

        width, height = MINI_WINDOW_SIZE
        try:
            screens = list(webview.screens or [])
        except Exception as exc:  # noqa: BLE001
            log(f"Мини-окно: экраны недоступны ({exc})")
            screens = []
        if not screens:
            return None, None
        screen = screens[0]
        left = int(screen.x)
        top = int(screen.y)
        x = left + int(screen.width) - width - MINI_WINDOW_MARGIN
        y = top + int(screen.height) - height - MINI_WINDOW_MARGIN * 2
        return max(left, x), max(top, y)

    def _close_mini(self, table_id: str, window: Any) -> bool:
        """Закрывает окно партии и убирает его из списка открытых."""
        try:
            window.destroy()
        except Exception as exc:  # noqa: BLE001
            log(f"Мини-окно {table_id}: не закрылось ({exc})")
            with self._mini_lock:
                self._mini.pop(table_id, None)
            return False
        with self._mini_lock:
            self._mini.pop(table_id, None)
        return True

    def open_game_mini(
        self,
        table_id: str = "",
        title: str = "",
        peer_id: str = "",
        name: str = "",
        room: str = "",
    ) -> bool:
        """Открывает партию в отдельном компактном окне поверх всех окон.

        Вызывается из JS через ``window.pywebview.api.open_game_mini(...)``.
        Если окно этого стола уже открыто — поднимаем его, второе не создаём.
        Пустой ``table_id`` открывает окно игрового зала: в нём можно выбрать
        игру и создать стол, не открывая главное окно.
        Возвращает ``True``, когда окно партии есть на экране.
        """
        import webview

        raw = str(table_id or "").strip()
        ident = raw or MINI_LOBBY_KEY
        if not MINI_TABLE_RE.match(ident):
            log(f"open_game_mini: недопустимый номер стола {ident!r}")
            return False
        existing = self._mini_window(ident)
        if existing is not None:
            try:
                existing.restore()
                existing.show()
            except Exception as exc:  # noqa: BLE001
                log(f"open_game_mini: окно не поднято ({exc})")
            return True
        with self._mini_lock:
            base = self._base_url
        if not base:
            log("open_game_mini: адрес локального сервера ещё не известен")
            return False
        label = str(title or "").strip()
        if raw:
            window_title = (MINI_WINDOW_TITLE + " · " + label) if label else MINI_WINDOW_TITLE
        else:
            window_title = MINI_LOBBY_TITLE
        # Адрес сервера комнаты: мини-окно открыто с локального сервера
        # приложения, а столы комнаты живут на сервере комнаты. Без него гость
        # видел в окне зала пустой список столов.
        room_url = str(room or "").strip()
        if not room_url.startswith(("http://", "https://")):
            room_url = ""
        params = {
            "mini": "1",
            "peer": str(peer_id or "").strip(),
            "name": str(name or "").strip(),
        }
        if room_url:
            params["room"] = room_url[:200]
        if raw:
            params["table"] = ident
        else:
            # Окно без стола: страница показывает зал целиком (?mini=1&lobby=1).
            params["lobby"] = "1"
        query = urlencode(params)
        width, height = MINI_WINDOW_SIZE
        x, y = self._mini_geometry()
        try:
            with self._mini_create_lock:
                window = webview.create_window(
                    window_title[:64],
                    url=f"{base}/?{query}",
                    width=width,
                    height=height,
                    x=x,
                    y=y,
                    min_size=MINI_WINDOW_MIN_SIZE,
                    resizable=True,
                    # Окно партии остаётся поверх остальных окон: играть можно,
                    # параллельно работая в других программах.
                    on_top=True,
                    background_color="#1e1f22",
                    text_select=True,
                    # Системной рамки и заголовка Windows у окна нет: их заменяет
                    # своя шапка внутри страницы (#game-mini-bar). Она же служит
                    # ручкой перетаскивания — pywebview сам вешает перетаскивание
                    # на элементы с классом .pywebview-drag-region, поэтому
                    # easy_drag не нужен (он тащил бы окно с любого места).
                    frameless=True,
                    shadow=True,
                    easy_drag=False,
                    confirm_close=False,
                    js_api=self,
                )
        except Exception as exc:  # noqa: BLE001
            log(f"open_game_mini: окно не создано ({exc})")
            return False
        if window is None:
            log("open_game_mini: создание окна отменено")
            return False

        def on_closed() -> None:
            with self._mini_lock:
                if self._mini.get(ident) is window:
                    self._mini.pop(ident, None)
            log(f"Мини-окно партии закрыто: {ident}")

        try:
            window.events.closed += on_closed
        except Exception as exc:  # noqa: BLE001
            log(f"open_game_mini: подписка на закрытие не удалась ({exc})")
        with self._mini_lock:
            self._mini[ident] = window
        log(f"Мини-окно партии открыто: {ident} ({window_title})")
        return True

    def mini_windows(self) -> List[str]:
        """Номера столов, открытых в отдельных окнах (список для JS)."""
        with self._mini_lock:
            return list(self._mini.keys())

    def close_game_mini(self, table_id: str) -> bool:
        """Закрывает окно партии: стол закрыт, игрок вышел или ушёл в зал."""
        ident = str(table_id or "").strip()
        if not ident:
            return False
        window = self._mini_window(ident)
        if window is None:
            return False
        closed = self._close_mini(ident, window)
        if closed:
            log(f"Мини-окно партии закрыто по запросу: {ident}")
        return closed

    def close_all_mini(self) -> int:
        """Закрывает все окна партий (выход из программы, обновление)."""
        with self._mini_lock:
            items = list(self._mini.items())
        closed = 0
        for ident, window in items:
            if self._close_mini(ident, window):
                closed += 1
        if closed:
            log(f"Мини-окна партии закрыты: {closed}")
        return closed

    def mini_minimize(self, table_id: str = "") -> bool:
        """Сворачивает окно партии (кнопка «Свернуть» в его шапке).

        У безрамочного окна нет системной кнопки сворачивания, поэтому её
        заменяет своя кнопка внутри страницы.
        """
        ident = str(table_id or "").strip() or MINI_LOBBY_KEY
        window = self._mini_window(ident)
        if window is None:
            return False
        try:
            window.minimize()
        except Exception as exc:  # noqa: BLE001
            log(f"mini_minimize {ident}: окно не свёрнуто ({exc})")
            return False
        return True

    def _screen_size(self) -> Tuple[int, int]:
        """Размер основного экрана — предел для ручки размера окна партии."""
        import webview

        try:
            screens = list(webview.screens or [])
        except Exception as exc:  # noqa: BLE001
            log(f"Мини-окно: экраны недоступны ({exc})")
            screens = []
        if not screens:
            return MINI_WINDOW_SIZE[0] * 4, MINI_WINDOW_SIZE[1] * 4
        screen = screens[0]
        return int(screen.width), int(screen.height)

    def mini_resize(self, table_id: str = "", width: Any = 0, height: Any = 0) -> bool:
        """Меняет размер безрамочного окна партии (ручка в правом нижнем углу).

        Размер приходит из JS в логических пикселях и ограничивается снизу
        MINI_WINDOW_MIN_SIZE, а сверху — размером экрана.
        """
        ident = str(table_id or "").strip() or MINI_LOBBY_KEY
        window = self._mini_window(ident)
        if window is None:
            return False
        try:
            want_w = int(round(float(width)))
            want_h = int(round(float(height)))
        except (TypeError, ValueError):
            return False
        min_w, min_h = MINI_WINDOW_MIN_SIZE
        max_w, max_h = self._screen_size()
        want_w = max(min_w, min(want_w, max_w))
        want_h = max(min_h, min(want_h, max_h))
        try:
            window.resize(want_w, want_h)
        except Exception as exc:  # noqa: BLE001
            log(f"mini_resize {ident}: размер не изменён ({exc})")
            return False
        return True

    def mini_to_main(self, table_id: str) -> bool:
        """Закрывает окно партии и поднимает главное окно на передний план."""
        self.close_game_mini(table_id)
        raised = False
        try:
            raised = activate_existing_window()
        except Exception as exc:  # noqa: BLE001
            log(f"mini_to_main: главное окно не поднято ({exc})")
        if not raised:
            with self._mini_lock:
                main = self._main_window
            if main is not None:
                try:
                    main.show()
                except Exception as exc:  # noqa: BLE001
                    log(f"mini_to_main: главное окно не показано ({exc})")
        return True


# --------------------------------------------------------------------------- #
#  Один экземпляр программы и профиль WebView2
# --------------------------------------------------------------------------- #
# Хендл мьютекса держим до выхода процесса: с его закрытием защита снимается.
_single_instance_handle: Optional[int] = None


def ensure_single_instance() -> bool:
    """True — этот процесс первый, False — программа уже запущена.

    Именованный мьютекс Windows: второй процесс получает ERROR_ALREADY_EXISTS
    (183). Пробуем глобальное имя (сессия пользователя + все сессии), а при
    отсутствии прав на ``Global\\`` — локальное имя текущей сессии.
    """
    global _single_instance_handle
    if IS_ANDROID:
        # В APK мьютекс не нужен: Android сам держит один экземпляр Activity,
        # а WinAPI-вызовов там нет.
        return True
    if os.name != "nt":
        return True
    try:
        # use_last_error=True: код ошибки читается из thread-local ctypes, иначе
        # значения между CreateMutexW и GetLastError может затереть Python.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except AttributeError as exc:  # noqa: BLE001
        log(f"Мьютекс: WinAPI недоступен ({exc})")
        return True
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    kernel32.CloseHandle.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    for name in (APP_MUTEX_NAME, APP_MUTEX_NAME_FALLBACK):
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            log(f"Мьютекс {name}: не создан (ошибка {ctypes.get_last_error()})")
            continue
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            log(f"Мьютекс {name}: программа уже запущена")
            return False
        _single_instance_handle = int(handle)
        log(f"Мьютекс {name}: этот экземпляр первый")
        return True
    return True


def release_single_instance() -> bool:
    """Отдаёт именованный мьютекс перед запуском установщика обновления.

    В installer.iss задан ``AppMutex``: пока мьютекс существует, Inno Setup
    показывает окно «Обнаружен запущенный экземпляр GarnyDS» и ждёт нажатия
    «Повторить» (даже при /SILENT). Поэтому перед стартом установщика хендл
    закрывается, а окно и серверы закрывает хук выхода. Возвращает True, если
    мьютекс был и закрыт.
    """
    global _single_instance_handle
    handle = _single_instance_handle
    if not handle:
        return False
    _single_instance_handle = None
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        closed = bool(kernel32.CloseHandle(handle))
    except AttributeError as exc:  # noqa: BLE001
        log(f"Мьютекс: не удалось освободить ({exc})")
        return False
    log("Мьютекс: освобождён перед запуском установщика обновления")
    return closed


def find_app_window(timeout: float = 3.0) -> int:
    """Ищет главное окно программы.

    Окно pywebview — WinForms-окно с заголовком "GarnyDS"; у WebView2 есть свои
    окна (класс ``Chrome_WidgetWin_1``) с похожим заголовком, поэтому класс окна
    проверяется явно. Заголовок может быть ещё не установлен, поэтому поиск
    повторяется до ``timeout`` секунд.
    """
    if os.name != "nt":
        return 0
    try:
        user32 = ctypes.windll.user32
    except AttributeError:  # noqa: BLE001
        return 0
    user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]

    def _collect(exact_only: bool) -> List[int]:
        found: List[int] = []

        def _visit(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                return True
            length = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(ctypes.c_void_p(hwnd), buffer, length + 1)
            title = buffer.value
            if exact_only:
                if title == APP_TITLE:
                    found.append(int(hwnd))
                    return False
                return True
            if APP_NAME.lower() not in title.lower():
                return True
            class_name = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(ctypes.c_void_p(hwnd), class_name, 256)
            if class_name.value.startswith("WindowsForms10"):
                found.append(int(hwnd))
                return False
            return True

        callback = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
        )(_visit)
        user32.EnumWindows(callback, None)
        return found

    deadline = time.monotonic() + timeout
    while True:
        found = _collect(exact_only=False)
        if not found:
            found = _collect(exact_only=True)
        if found:
            return found[0]
        if time.monotonic() >= deadline:
            return 0
        time.sleep(0.15)


def activate_existing_window() -> bool:
    """Разворачивает и выводит на передний план окно запущенной программы."""
    if os.name != "nt":
        return False
    hwnd = find_app_window()
    if not hwnd:
        log(f"Окно {APP_TITLE!r} не найдено — возможно, оно ещё создаётся")
        return False
    try:
        user32 = ctypes.windll.user32
    except AttributeError:  # noqa: BLE001
        return False
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.ShowWindow(ctypes.c_void_p(hwnd), SW_RESTORE)
    user32.BringWindowToTop(ctypes.c_void_p(hwnd))
    user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
    log(f"Окно {APP_TITLE!r} восстановлено и выведено на передний план")
    return True


def profile_writable(folder: Path) -> bool:
    """Проверяет, что каталог профиля создаётся и доступен для записи."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".write-probe-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError as exc:  # noqa: BLE001
        log(f"Профиль WebView2 {folder} недоступен: {exc}")
        return False


def profile_locked(folder: Path) -> bool:
    """True — профиль занят другим живым процессом WebView2.

    Edge WebView2 удерживает блокировку файла ``EBWebView\\lockfile`` (как
    Chromium). Пробуем взять её сами: если она уже установлена, профиль
    используется другим процессом, и второй WebView2 на этом каталоге не
    запустится (кэш заблокирован).
    """
    if os.name != "nt":
        return False
    lockfile = folder / "EBWebView" / "lockfile"
    if not lockfile.exists():
        return False
    try:
        handle = os.open(str(lockfile), os.O_RDWR)
    except OSError as exc:  # noqa: BLE001
        log(f"Профиль WebView2 {folder} занят: {exc}")
        return True
    try:
        import msvcrt

        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        return False
    except OSError:
        return True
    finally:
        os.close(handle)


def temp_webview_profile() -> Path:
    """Временный профиль WebView2 с привязкой к текущему PID."""
    folder = Path(tempfile.gettempdir()) / f"{WEBVIEW_PROFILE_TMP_PREFIX}{os.getpid()}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def cleanup_temp_profiles(active: Optional[Path] = None) -> None:
    """Удаляет временные профили WebView2 прошлых запусков.

    Каталог живого процесса занят файлами кэша — rmtree молча пропустит его.
    """
    base = Path(tempfile.gettempdir())
    try:
        entries = list(base.glob(f"{WEBVIEW_PROFILE_TMP_PREFIX}*"))
    except OSError:
        return
    for entry in entries:
        if active is not None and entry == active:
            continue
        shutil.rmtree(entry, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="GarnyDS - групповой видеочат (WebRTC Mesh, до 8 участников)"
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="порт сервера")
    parser.add_argument(
        "--server-only", action="store_true", help="только сервер, без окна"
    )
    parser.add_argument("--debug", action="store_true", help="режим отладки webview")
    args = parser.parse_args(argv)

    ensure_standard_streams()
    log(f"=== Запуск {APP_NAME} {APP_VERSION} ===")

    # Проверка до занятия портов и правил UPnP: второй экземпляр не должен
    # перетягивать порты 8000–8002, портить проброс на роутере и кэш WebView2.
    if not ensure_single_instance():
        log("Программа уже запущена — активирую открытое окно и выхожу")
        activate_existing_window()
        return 0

    # Свежий сертификат на каждый запуск: тема нейтральная (CN=localhost),
    # отпечаток не переиспользуется между запусками.
    rotate_certificates()

    try:
        port = find_free_port(args.port)
    except RuntimeError as exc:
        log(str(exc))
        port = args.port
    if port != args.port:
        log(f"Порт {args.port} занят, используется {port}")

    registry = FileRegistry()
    try:
        share_port = find_free_port(SHARE_PORT_BASE, SHARE_PORT_ATTEMPTS)
    except RuntimeError as exc:
        log(f"Раздатчик файлов недоступен: {exc}")
        share_port = 0
    if share_port:
        start_share_server(share_port, registry)
        if wait_for_server(share_port, 12):
            log(f"Раздатчик файлов: https://0.0.0.0:{share_port}")
        else:
            log("Раздатчик файлов не отвечает — ссылки на файлы будут недоступны")

    # Брандмауэр Windows: входящий TCP на порты комнаты одним правилом сразу
    # для IPv4 и IPv6. Без прав администратора правила не создаются, работа
    # IPv4/IPv6 от этого не зависит.
    firewall_ports = [port] + ([share_port] if share_port else [])
    ensure_firewall_rules(firewall_ports)

    upnp = UpnpController()
    upnp.configure(port, share_port)
    # Страховка: правила UPnP удаляются и при аварийном завершении процесса.
    register_upnp(upnp)
    log(f"UPnP: порты комнаты {upnp.ports} (модуль {'ok' if upnp_helper else UPNP_IMPORT_ERROR})")

    if args.server_only:
        return run_server_only(port, registry, share_port, upnp)

    configure_webview2(port)

    server = start_server(port, registry, share_port, upnp)
    if not wait_for_server(port):
        log("Не удалось запустить локальный сервер")
        shutdown_upnp("server-start-failed")
        return 1

    import webview

    # Интерфейс открывается по https с самоподписанным сертификатом. pywebview 6
    # подписывается на CoreWebView2.ServerCertificateErrorDetected и отвечает
    # AlwaysAllow — только так сертификат принимается: флаг
    # --ignore-certificate-errors из WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS
    # WebView2 не применяет, потому что pywebview сам задаёт
    # AdditionalBrowserArguments (--disable-features=ElasticOverscroll).
    # Без этой настройки окно показывало страницу «Ваше подключение не является
    # закрытым» (ERR_CERT_AUTHORITY_INVALID), а wss-подключение к комнате
    # обрывалось: сертификат хоста тоже самоподписанный.
    try:
        webview.settings["IGNORE_SSL_ERRORS"] = True
        log("WebView2: самоподписанный сертификат принимается (IGNORE_SSL_ERRORS)")
    except Exception as exc:  # noqa: BLE001
        log(f"WebView2: не удалось включить приём самоподписанного сертификата: {exc}")

    if args.debug:
        # Порт CDP для отладки интерфейса в WebView2 (по умолчанию 9222).
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(
            os.environ.get("GARNYDS_DEBUG_PORT", "9222")
        )

    scheme = "https" if ensure_certificates() else "http"
    url = f"{scheme}://127.0.0.1:{port}/"
    log(f"Открываю окно: {url}")

    # Профиль WebView2: по умолчанию постоянный каталог — в нём браузер хранит
    # имя, IP хоста, пароль комнаты и список STUN. Временный профиль в %TEMP%
    # (с привязкой к PID) нужен только если основной недоступен для записи или
    # уже занят другим процессом WebView2: иначе кэш Edge блокируется и окно
    # не открывается.
    cleanup_temp_profiles()
    storage = data_dir() / "webview"
    temporary_profile = False
    if not profile_writable(storage) or profile_locked(storage):
        storage = temp_webview_profile()
        temporary_profile = True
    log(
        f"Профиль WebView2: {storage}"
        + (" (временный, будет удалён при закрытии)" if temporary_profile else "")
    )
    # Кэш и дампы чистим до старта окна: файлы профиля сейчас никто не держит.
    trim_webview_cache(storage)

    api = DesktopApi()
    window = webview.create_window(
        APP_TITLE,
        url=url,
        width=1200,
        height=820,
        min_size=WINDOW_MIN_SIZE,
        resizable=True,
        background_color="#1e1f22",
        # Выделение и вставка в полях ввода: при text_select=False pywebview
        # добавляет body{user-select:none}, и правый клик в поле кода комнаты,
        # ссылки кинозала и чата не даёт вставить текст. Вид интерфейса
        # сохраняет CSS (body без выделения) в styles.css.
        text_select=True,
        easy_drag=False,
        confirm_close=False,
        js_api=api,
    )
    # Окно партии открывается вторым окном на тот же адрес: запоминаем главное
    # окно и адрес локального сервера.
    api._bind_window(window, url)

    def on_dom_drop(event: Dict[str, Any]) -> None:
        """Нативный drop pywebview: реальные пути файлов с диска (WebView2)."""
        try:
            transfer = (event or {}).get("dataTransfer") or {}
            paths: List[str] = []
            for item in transfer.get("files") or []:
                if not isinstance(item, dict):
                    continue
                value = str(item.get("pywebviewFullPath") or "").strip()
                if value:
                    paths.append(value)
            api.remember_dropped_paths(paths)
        except Exception as exc:  # noqa: BLE001
            log(f"drop: не удалось прочитать пути ({exc})")

    def attach_dom_drop() -> None:
        """Подписка на drop в DOM: реальные пути перетащенных файлов.

        Слушатель нужен pywebview, чтобы WebView2 прислал пути файлов
        (``pywebviewFullPath``): без него файлы приходят только как File без
        пути, и пришлось бы копировать их в uploads. В старых версиях pywebview
        модуля ``webview.dom`` нет — тогда окно работает по-прежнему.
        """
        try:
            from webview.dom import DOMEventHandler
        except Exception as exc:  # noqa: BLE001
            log(f"drop: DOM-события недоступны ({exc})")
            return
        try:
            window.dom.document.events.drop += DOMEventHandler(
                on_dom_drop, prevent_default=False, stop_propagation=False
            )
        except Exception as exc:  # noqa: BLE001
            log(f"drop: подписка не удалась ({exc})")
            return
        log("drop: реальные пути файлов с диска включены")

    window.events.loaded += attach_dom_drop

    # Разрешения камеры/микрофона и штатный диалог выбора источника экрана
    # выдаём после загрузки страницы, когда CoreWebView2 уже создан.
    def bootstrap_media() -> None:
        for _ in range(40):
            try:
                if attach_webview2_media(window):
                    return
            except Exception as exc:  # noqa: BLE001
                log(f"WebView2: bootstrap: {exc!r}")
                return
            time.sleep(0.5)
        log("WebView2: медиа-разрешения не настроены за 20 с")

    window.events.loaded += lambda: attach_webview2_media(window)

    def on_window_closed() -> None:
        """Крестик окна pywebview: останавливаем сервер, UPnP и виртуальную LAN."""
        log("Окно pywebview закрыто — останавливаю сервер, UPnP и виртуальную LAN")
        # Окна партий поверх всех окон держат GUI-цикл живым: закрываем их
        # вместе с главным окном, иначе программа не завершится.
        try:
            api.close_all_mini()
        except Exception as exc:  # noqa: BLE001
            log(f"Мини-окна партии не закрыты: {exc}")
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        stop_ipv6_servers()
        shutdown_upnp("window-closed")
        if lan_vpn is not None:
            try:
                lan_vpn.shutdown("window-closed")
            except Exception as exc:  # noqa: BLE001
                log(f"LAN: ошибка остановки при закрытии окна: {exc}")

    window.events.closed += on_window_closed

    # Автообновление: установщик заменяет файлы GarnyDS.exe, поэтому перед
    # установкой приложение само закрывает окно, серверы и UPnP. Вызывается
    # из фонового потока updater уже после запуска установщика.
    def close_for_update() -> None:
        log("Обновление: закрываю окно, сервер и UPnP для установки новой версии")
        try:
            api.close_all_mini()
        except Exception as exc:  # noqa: BLE001
            log(f"Обновление: мини-окна партии не закрыты: {exc}")
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        stop_ipv6_servers()
        shutdown_upnp("update")
        if lan_vpn is not None:
            try:
                lan_vpn.shutdown("update")
            except Exception as exc:  # noqa: BLE001
                log(f"LAN: ошибка остановки перед обновлением: {exc}")
        try:
            window.destroy()
        except Exception as exc:  # noqa: BLE001
            log(f"Обновление: окно не закрылось: {exc}")

    register_update_exit(close_for_update)

    try:
        webview.start(
            gui="edgechromium",
            debug=args.debug,
            private_mode=False,
            storage_path=str(storage),
            icon=str(STATIC_DIR / "icon.ico"),
            func=bootstrap_media,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"Ошибка запуска WebView2: {exc}")
        return 1
    finally:
        try:
            server.should_exit = True  # type: ignore[attr-defined]
        except Exception:
            pass
        stop_ipv6_servers()
        # Удаляем UPnP-правила: после закрытия окна порты на роутере закрыты.
        shutdown_upnp("window-finally")
        if lan_vpn is not None:
            try:
                lan_vpn.shutdown("window-finally")
            except Exception as exc:  # noqa: BLE001
                log(f"LAN: ошибка остановки при выходе: {exc}")
        if temporary_profile:
            # Временный профиль больше не нужен: WebView2 уже закрыт.
            shutil.rmtree(storage, ignore_errors=True)
            log("Временный профиль WebView2 удалён")
        log("Окно закрыто, выход")

    time.sleep(0.2)
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as error:  # noqa: BLE001
        log(f"Критическая ошибка: {error}")
        import traceback

        log(traceback.format_exc())
        exit_code = 1
    # os._exit не запускает atexit: закрываем UPnP-порты и виртуальную LAN явно.
    shutdown_upnp("process-exit")
    if lan_vpn is not None:
        try:
            lan_vpn.shutdown("process-exit")
        except Exception:  # noqa: BLE001
            pass
    os._exit(exit_code)


