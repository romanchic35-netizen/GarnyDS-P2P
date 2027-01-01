"""Приглашения в комнату по электронной почте (stdlib + cryptography).

Модуль не зависит от main.py: чтение и запись config.json выполняют переданные
функции ``config_get``/``config_set``, поэтому настройки попадают в тот же файл,
что и остальные параметры приложения, без циклических импортов и без гонок.

Что умеет:
  * автоопределение SMTP/IMAP по домену (Яндекс, Mail.ru, Gmail, Rambler) и
    ручные хосты для остальных доменов;
  * проверка входа в SMTP и IMAP без отправки письма;
  * отправка приглашения выбранному другу (код комнаты + пароль комнаты);
  * поиск входящих приглашений в IMAP («Входящие», при их отсутствии — «Спам»):
    только письма от друзей из белого списка, не старше 10 минут, без повторной
    обработки одного UID;
  * письма-приглашения удаляются из ящика только в режиме ``auto``: в режиме
    ``notify`` письмо остаётся у пользователя, обработанный UID запоминается;
  * фоновая сессия поиска ровно на 10 минут с опросом раз в 25 секунд.

Пароль приложения хранится в config.json только в зашифрованном виде: ключ
Fernet выводится из идентификатора компьютера (MachineGuid) и соли, поэтому
скопированный на другой ПК config.json не раскрывает пароль.
"""

from __future__ import annotations

import base64
import binascii
import email
import email.policy
import email.utils
import hashlib
import hmac
import imaplib
import json
import os
import re
import smtplib
import socket
import ssl
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:  # cryptography уже в requirements.txt (сертификаты и E2EE чата)
    from cryptography.fernet import Fernet, InvalidToken
except Exception as _crypto_exc:  # noqa: BLE001 - модуль остаётся импортируемым
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment,misc]
    _CRYPTO_ERROR = str(_crypto_exc)
else:
    _CRYPTO_ERROR = ""

# Android-сборка идёт без пакета cryptography: только там включается резервное
# шифрование на стандартной библиотеке (см. encrypt_secret/decrypt_secret).
# На Windows и в браузере поведение прежнее — исключительно Fernet.
_IS_ANDROID = (
    sys.platform == "android"
    or hasattr(sys, "getandroidapilevel")
    or bool(os.environ.get("ANDROID_ROOT"))
)

try:  # Windows: стабильный идентификатор компьютера
    import winreg
except Exception:  # noqa: BLE001 - не Windows
    winreg = None  # type: ignore[assignment]

# --------------------------------------------------------------------------- #
#  Константы
# --------------------------------------------------------------------------- #
APP_MARK = "GarnyDS"
SUBJECT_TEXT = "GarnyDS: приглашение в комнату"
POLL_INTERVAL = 25.0
SESSION_SECONDS = 600.0
MAX_AGE_SECONDS = 600
MAX_FRIENDS = 24
MAX_SEEN_UIDS = 300
FETCH_LIMIT = 25
NETWORK_TIMEOUT = 20.0
LAST_CHECK_FILE = "last_checked.json"
# Ключ установки Android: PID/MAC и имя хоста там меняются (Wi-Fi ↔ 4G),
# поэтому идентификатор устройства хранится в постоянной папке приложения.
DEVICE_KEY_FILE = ".device_key"
DEVICE_KEY_LEN = 32
KEY_PURPOSE = "email-invite-v1"
# Резервный формат Android: «py1:» + urlsafe_b64(nonce | шифртекст | HMAC).
FALLBACK_PREFIX = "py1:"
FALLBACK_NONCE = 16
FALLBACK_TAG = 16

ROOM_CODE_RE = re.compile(r"(?<![0-9A-Za-z])([0-9A-Za-z]{15}|[0-9A-Za-z]{31})(?![0-9A-Za-z])")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CODE_LINE_RE = re.compile(r"код\s+комнаты\s*[:\-]\s*([0-9A-Za-z]{15,31})", re.IGNORECASE)
PASSWORD_LINE_RE = re.compile(r"пароль\s+комнаты\s*[:\-]\s*(.+)$", re.IGNORECASE | re.MULTILINE)

PROVIDERS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "Яндекс",
        "domains": ("yandex.ru", "yandex.com", "yandex.by", "yandex.kz", "ya.ru"),
        "smtp": ("smtp.yandex.ru", 465),
        "imap": ("imap.yandex.ru", 993),
    },
    {
        "name": "Mail.ru",
        "domains": ("mail.ru", "inbox.ru", "list.ru", "bk.ru", "internet.ru"),
        "smtp": ("smtp.mail.ru", 465),
        "imap": ("imap.mail.ru", 993),
    },
    {
        "name": "Gmail",
        "domains": ("gmail.com", "googlemail.com"),
        "smtp": ("smtp.gmail.com", 465),
        "imap": ("imap.gmail.com", 993),
    },
    {
        "name": "Rambler",
        "domains": ("rambler.ru", "lenta.ru", "autorambler.ru", "myrambler.ru", "ro.ru"),
        "smtp": ("smtp.rambler.ru", 465),
        "imap": ("imap.rambler.ru", 993),
    },
)


class EmailInviteError(Exception):
    """Ошибка с текстом, который можно показать пользователю."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------- #
#  Настройки: схема, нормализация, публичное представление
# --------------------------------------------------------------------------- #
def default_settings() -> Dict[str, Any]:
    return {
        "address": "",
        "appPassword": "",
        "keySalt": "",
        "smtpHost": "",
        "smtpPort": 465,
        "imapHost": "",
        "imapPort": 993,
        "friends": [],
        "incoming": {"enabled": False, "mode": "notify"},
    }


def normalize_address(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if not EMAIL_RE.match(text):
        raise EmailInviteError("Адрес почты указан неверно: нужен вид name@example.com")
    return text


def clean_friend_name(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:40]


def sanitize_friends(raw: Any) -> List[Dict[str, str]]:
    """Оставляет корректные пары имя+адрес, убирает повторы адресов."""
    items: List[Dict[str, str]] = []
    if not isinstance(raw, (list, tuple)):
        return items
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        address = str(entry.get("email") or "").strip().lower()
        if not EMAIL_RE.match(address) or address in seen:
            continue
        seen.add(address)
        items.append(
            {"name": clean_friend_name(entry.get("name")) or address, "email": address}
        )
        if len(items) >= MAX_FRIENDS:
            break
    return items


def normalize_port(value: Any, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(fallback)
    return number if 0 < number < 65536 else int(fallback)


def sanitize_settings(raw: Any) -> Dict[str, Any]:
    """Приводит произвольный словарь (в том числе из config.json) к схеме."""
    settings = default_settings()
    if not isinstance(raw, dict):
        return settings
    address = str(raw.get("address") or "").strip().lower()
    if address and EMAIL_RE.match(address):
        settings["address"] = address
    secret = raw.get("appPassword")
    if isinstance(secret, str):
        settings["appPassword"] = secret.strip()
    salt = raw.get("keySalt")
    if isinstance(salt, str):
        settings["keySalt"] = salt.strip()
    host = str(raw.get("smtpHost") or "").strip()
    if host:
        settings["smtpHost"] = host[:120]
    host = str(raw.get("imapHost") or "").strip()
    if host:
        settings["imapHost"] = host[:120]
    settings["smtpPort"] = normalize_port(raw.get("smtpPort"), 465)
    settings["imapPort"] = normalize_port(raw.get("imapPort"), 993)
    settings["friends"] = sanitize_friends(raw.get("friends"))
    incoming = raw.get("incoming") if isinstance(raw.get("incoming"), dict) else {}
    settings["incoming"] = {
        "enabled": bool(incoming.get("enabled")),
        "mode": "auto" if str(incoming.get("mode") or "").lower() == "auto" else "notify",
    }
    return settings


def provider_for(address: str) -> Optional[Dict[str, Any]]:
    domain = str(address or "").split("@")[-1].strip().lower()
    if not domain:
        return None
    for provider in PROVIDERS:
        if domain in provider["domains"]:
            return provider
    return None


def server_endpoints(settings: Dict[str, Any]) -> Dict[str, Any]:
    """SMTP/IMAP хосты и порты: ручные настройки приоритетнее автоопределения."""
    address = str(settings.get("address") or "")
    provider = provider_for(address)
    smtp_host = str(settings.get("smtpHost") or "").strip()
    imap_host = str(settings.get("imapHost") or "").strip()
    if not smtp_host:
        if provider is None:
            raise EmailInviteError(
                "Не удалось определить сервер отправки: укажите SMTP-сервер вручную"
            )
        smtp_host = provider["smtp"][0]
    if not imap_host:
        if provider is None:
            raise EmailInviteError(
                "Не удалось определить сервер входящей почты: укажите IMAP-сервер вручную"
            )
        imap_host = provider["imap"][0]
    smtp_port = normalize_port(
        settings.get("smtpPort"), provider["smtp"][1] if provider else 465
    )
    imap_port = normalize_port(
        settings.get("imapPort"), provider["imap"][1] if provider else 993
    )
    return {
        "provider": provider["name"] if provider else "",
        "smtp": {"host": smtp_host, "port": smtp_port, "ssl": smtp_port == 465},
        "imap": {"host": imap_host, "port": imap_port},
    }


def friend_emails(settings: Dict[str, Any]) -> List[str]:
    return [item["email"] for item in sanitize_friends(settings.get("friends"))]


# --------------------------------------------------------------------------- #
#  Шифрование пароля приложения (ключ привязан к компьютеру)
# --------------------------------------------------------------------------- #
def _android_sandbox_root() -> str:
    """Постоянный корень песочницы пакета Android из пути к этому файлу.

    Chaquopy кладёт исходники в ``/data/user/0/<пакет>/files/...`` (или
    ``/data/data/<пакет>/...``), поэтому путь к пакету одинаков при каждом
    запуске и не зависит от сети.
    """
    try:
        parts = Path(os.path.abspath(__file__)).parts
    except Exception:  # noqa: BLE001 - путь недоступен
        return ""
    for index in range(len(parts) - 2):
        if parts[index] != "data":
            continue
        if parts[index + 1] == "user" and len(parts) > index + 3:
            return str(Path(*parts[: index + 4]))
        if parts[index + 1] == "data" and len(parts) > index + 2:
            return str(Path(*parts[: index + 3]))
    return ""


def _android_key_dirs() -> List[Path]:
    """Постоянные папки приложения Android для файла .device_key."""
    raw: List[str] = []
    for name in ("ANDROID_PRIVATE", "GARNYDS_DATA_DIR", "HOME"):
        value = os.environ.get(name, "").strip()
        if value:
            raw.append(value)
    root = _android_sandbox_root()
    if root:
        raw.append(os.path.join(root, "files"))
        raw.append(root)
    folders: List[Path] = []
    seen = set()
    for item in raw:
        try:
            folder = Path(item)
        except Exception:  # noqa: BLE001 - некорректный путь
            continue
        if not folder.is_absolute():
            continue
        key = str(folder)
        if key in seen:
            continue
        seen.add(key)
        folders.append(folder)
    return folders


def _read_device_key(path: Path) -> str:
    """Читает сохранённый ключ установки (пустая строка, если его нет)."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""
    if len(text) != DEVICE_KEY_LEN:
        return ""
    if any(ch not in "0123456789abcdef" for ch in text):
        return ""
    return text


def _store_device_key(path: Path, value: str) -> str:
    """Пишет ключ установки; возвращает ключ с диска (свой или уже имевшийся)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        with open(path, "x", encoding="ascii") as handle:
            handle.write(value)
    except FileExistsError:
        saved = _read_device_key(path)
        if saved:
            return saved
        try:  # повреждённый файл заменяем новым ключом
            path.unlink()
            with open(path, "x", encoding="ascii") as handle:
                handle.write(value)
        except OSError:
            return ""
    except OSError:
        return ""
    try:  # ключ не должен читаться другими приложениями
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def _android_device_id() -> str:
    """Идентификатор установки Android, не зависящий от MAC и имени сети.

    При первом обращении генерируется uuid4 и сохраняется в .device_key в
    постоянной папке приложения; дальше читается оттуда. Если запись
    невозможна, ключом служит стабильный путь песочницы пакета.
    """
    folders = _android_key_dirs()
    for folder in folders:
        saved = _read_device_key(folder / DEVICE_KEY_FILE)
        if saved:
            return "android|" + saved
    generated = uuid.uuid4().hex
    for folder in folders:
        stored = _store_device_key(folder / DEVICE_KEY_FILE, generated)
        if stored:
            return "android|" + stored
    return "android-root|" + (_android_sandbox_root() or "garnyds")


def machine_id() -> str:
    """Идентификатор компьютера: MachineGuid, ключ установки Android, MAC и хост."""
    if winreg is not None:
        try:
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography"
            )
            try:
                value, _kind = winreg.QueryValueEx(key, "MachineGuid")
                if value:
                    return str(value)
            finally:
                winreg.CloseKey(key)
        except OSError:
            pass
    # Android: MAC-адрес (uuid.getnode) и socket.gethostname() меняются при
    # переключении Wi-Fi/4G, поэтому берём ключ установки из постоянной папки.
    if _IS_ANDROID:
        return _android_device_id()
    try:
        node = "%012x" % uuid.getnode()
    except Exception:  # noqa: BLE001 - идентификатор не критичен
        node = ""
    return (node or "garnyds") + "|" + socket.gethostname()


def new_salt() -> str:
    return binascii.hexlify(os.urandom(16)).decode("ascii")


def fernet_key(salt: str) -> bytes:
    if Fernet is None:
        raise EmailInviteError(
            "Модуль шифрования недоступен: " + (_CRYPTO_ERROR or "cryptography")
        )
    material = "%s|%s|%s" % (machine_id(), KEY_PURPOSE, str(salt or ""))
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _fallback_keypair(salt: str) -> Tuple[bytes, bytes]:
    """Ключи резервного шифрования: один материал, два независимых ключа."""
    material = "%s|%s|%s" % (machine_id(), KEY_PURPOSE, str(salt or ""))
    base = hashlib.sha256(material.encode("utf-8")).digest()
    enc_key = hashlib.sha256(base + b"|enc").digest()
    mac_key = hashlib.sha256(base + b"|mac").digest()
    return enc_key, mac_key


def _fallback_stream(key: bytes, nonce: bytes, length: int) -> bytes:
    """Ключевой поток: SHA-256(ключ | nonce | счётчик) до нужной длины."""
    chunks: List[bytes] = []
    counter = 0
    ready = 0
    while ready < length:
        chunks.append(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        ready += 32
        counter += 1
    return b"".join(chunks)[:length]


def _fallback_encrypt(secret: str, salt: str) -> str:
    """Android без cryptography: XOR на SHA-256 + HMAC-SHA256, префикс «py1:»."""
    enc_key, mac_key = _fallback_keypair(salt)
    nonce = os.urandom(FALLBACK_NONCE)
    plain = secret.encode("utf-8")
    stream = _fallback_stream(enc_key, nonce, len(plain))
    cipher = bytes(left ^ right for left, right in zip(plain, stream))
    tag = hmac.new(
        mac_key, FALLBACK_PREFIX.encode("ascii") + nonce + cipher, hashlib.sha256
    ).digest()[:FALLBACK_TAG]
    packed = nonce + cipher + tag
    return FALLBACK_PREFIX + base64.urlsafe_b64encode(packed).decode("ascii")


def _fallback_decrypt(token: str, salt: str) -> str:
    """Обратная операция к _fallback_encrypt с проверкой тега целостности."""
    enc_key, mac_key = _fallback_keypair(salt)
    raw = base64.urlsafe_b64decode(str(token).encode("ascii"))
    if len(raw) < FALLBACK_NONCE + FALLBACK_TAG:
        raise ValueError("слишком короткий блок")
    nonce = raw[:FALLBACK_NONCE]
    cipher = raw[FALLBACK_NONCE:-FALLBACK_TAG]
    tag = raw[-FALLBACK_TAG:]
    expected = hmac.new(
        mac_key, FALLBACK_PREFIX.encode("ascii") + nonce + cipher, hashlib.sha256
    ).digest()[:FALLBACK_TAG]
    if not hmac.compare_digest(tag, expected):
        raise ValueError("тег целостности не совпал")
    stream = _fallback_stream(enc_key, nonce, len(cipher))
    plain = bytes(left ^ right for left, right in zip(cipher, stream))
    return plain.decode("utf-8")


def encrypt_secret(secret: str, salt: str) -> str:
    if not secret:
        return ""
    if Fernet is not None:
        return Fernet(fernet_key(salt)).encrypt(secret.encode("utf-8")).decode("ascii")
    if _IS_ANDROID:
        return _fallback_encrypt(secret, salt)
    raise EmailInviteError(
        "Модуль шифрования недоступен: " + (_CRYPTO_ERROR or "cryptography")
    )


def decrypt_secret(token: str, salt: str) -> str:
    if not token:
        return ""
    if Fernet is not None:
        try:
            return (
                Fernet(fernet_key(salt))
                .decrypt(str(token).encode("ascii"))
                .decode("utf-8")
            )
        except InvalidToken:
            raise EmailInviteError(
                "Сохранённый пароль приложения не расшифровывается на этом компьютере — "
                "введите пароль заново"
            ) from None
        except (ValueError, binascii.Error) as exc:
            raise EmailInviteError(
                "Сохранённый пароль приложения повреждён: %s" % exc
            ) from None
    if not _IS_ANDROID:
        raise EmailInviteError(
            "Модуль шифрования недоступен: " + (_CRYPTO_ERROR or "cryptography")
        )
    text = str(token).strip()
    if not text.startswith(FALLBACK_PREFIX):
        raise EmailInviteError(
            "Сохранённый пароль приложения не расшифровывается на этом устройстве — "
            "введите пароль заново"
        )
    try:
        return _fallback_decrypt(text[len(FALLBACK_PREFIX):], salt)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise EmailInviteError(
            "Сохранённый пароль приложения не расшифровывается на этом устройстве — "
            "введите пароль заново"
        ) from None


def settings_password(settings: Dict[str, Any]) -> str:
    return decrypt_secret(
        settings.get("appPassword") or "", settings.get("keySalt") or ""
    )


# --------------------------------------------------------------------------- #
#  Сеть: SMTP (отправка) и IMAP (приём)
# --------------------------------------------------------------------------- #
def _friendly_network_error(exc: Exception) -> EmailInviteError:
    if isinstance(exc, EmailInviteError):
        return exc
    if isinstance(exc, (smtplib.SMTPAuthenticationError, imaplib.IMAP4.error)):
        return EmailInviteError(
            "Почта не приняла логин или пароль приложения. Проверьте адрес и "
            "пароль приложения (обычный пароль почты не подходит)"
        )
    if isinstance(exc, ssl.SSLError):
        return EmailInviteError("Ошибка защищённого соединения с сервером почты")
    if isinstance(exc, socket.gaierror):
        return EmailInviteError("Не удалось найти сервер почты: проверьте интернет")
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return EmailInviteError("Сервер почты не отвечает: проверьте интернет")
    if isinstance(exc, smtplib.SMTPException):
        return EmailInviteError("Сервер почты вернул ошибку: %s" % exc)
    return EmailInviteError("Не удалось связаться с почтой: %s" % exc)


def smtp_connect(settings: Dict[str, Any]) -> smtplib.SMTP:
    """Подключение к SMTP: 465 — SSL, 587/25 — STARTTLS."""
    endpoints = server_endpoints(settings)
    host = endpoints["smtp"]["host"]
    port = endpoints["smtp"]["port"]
    context = ssl.create_default_context()
    try:
        if port == 465:
            return smtplib.SMTP_SSL(
                host, port, timeout=NETWORK_TIMEOUT, context=context
            )
        client = smtplib.SMTP(host, port, timeout=NETWORK_TIMEOUT)
        client.ehlo()
        client.starttls(context=context)
        client.ehlo()
        return client
    except Exception as exc:  # noqa: BLE001 - преобразуем в понятный текст
        raise _friendly_network_error(exc) from None


def imap_connect(settings: Dict[str, Any]) -> imaplib.IMAP4:
    endpoints = server_endpoints(settings)
    host = endpoints["imap"]["host"]
    port = endpoints["imap"]["port"]
    try:
        return imaplib.IMAP4_SSL(
            host, port, timeout=NETWORK_TIMEOUT, ssl_context=ssl.create_default_context()
        )
    except Exception as exc:  # noqa: BLE001
        raise _friendly_network_error(exc) from None


def test_connection(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Проверяет вход в SMTP и IMAP, ничего не отправляя и не читая."""
    address = normalize_address(settings.get("address"))
    if not address:
        raise EmailInviteError("Сначала укажите адрес почты")
    password = settings_password(settings)
    if not password:
        raise EmailInviteError("Сначала укажите пароль приложения")
    endpoints = server_endpoints(settings)
    smtp_ok = False
    imap_ok = False
    smtp_error = ""
    imap_error = ""
    client: Optional[smtplib.SMTP] = None
    try:
        client = smtp_connect(settings)
        client.login(address, password)
        smtp_ok = True
    except Exception as exc:  # noqa: BLE001 - отчёт по каждой службе отдельно
        smtp_error = _friendly_network_error(exc).message
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:  # noqa: BLE001
                pass
    mailbox: Optional[imaplib.IMAP4] = None
    try:
        mailbox = imap_connect(settings)
        mailbox.login(address, password)
        imap_ok = True
    except Exception as exc:  # noqa: BLE001
        imap_error = _friendly_network_error(exc).message
    finally:
        if mailbox is not None:
            try:
                mailbox.logout()
            except Exception:  # noqa: BLE001
                pass
    return {
        "ok": smtp_ok and imap_ok,
        "smtp": {"ok": smtp_ok, "error": smtp_error},
        "imap": {"ok": imap_ok, "error": imap_error},
        "servers": endpoints,
    }


def valid_code(value: Any) -> str:
    code = str(value or "").strip()
    return code if ROOM_CODE_RE.fullmatch(code) else ""


def build_message(
    settings: Dict[str, Any],
    to_email: str,
    code: str,
    password: str = "",
    inviter_name: str = "",
) -> EmailMessage:
    """Письмо-приглашение: только текст, код комнаты и (если задан) пароль."""
    sender = normalize_address(settings.get("address"))
    if not sender:
        raise EmailInviteError("Сначала настройте адрес почты")
    recipient = normalize_address(to_email)
    room_code = valid_code(code)
    if not room_code:
        raise EmailInviteError("Код комнаты не готов — повторите через секунду")
    inviter = clean_friend_name(inviter_name) or sender
    lines = [
        "Здравствуйте!",
        "",
        "%s приглашает вас в комнату GarnyDS." % inviter,
        "",
        "Код комнаты: %s" % room_code,
    ]
    secret = str(password or "").strip()
    if secret:
        lines.append("Пароль комнаты: %s" % secret)
    lines.extend(
        [
            "",
            "Откройте GarnyDS, введите своё имя, вставьте код комнаты в поле "
            "«Код комнаты» и нажмите «Подключиться».",
            "Если задан пароль комнаты — введите его в поле «Пароль комнаты».",
            "",
            "Письмо отправлено автоматически, отвечать на него не нужно.",
        ]
    )
    message = EmailMessage()
    message["Subject"] = SUBJECT_TEXT
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = email.utils.formatdate(localtime=True)
    domain = sender.split("@")[-1] if "@" in sender else None
    try:
        message["Message-ID"] = email.utils.make_msgid(domain=domain)
    except Exception:  # noqa: BLE001 - без Message-ID письмо всё равно уйдёт
        pass
    message.set_content("\n".join(lines), subtype="plain", charset="utf-8")
    return message


def send_invite(
    settings: Dict[str, Any],
    to_email: str,
    code: str,
    password: str = "",
    inviter_name: str = "",
) -> Dict[str, Any]:
    """Отправляет приглашение другу из белого списка через SMTP."""
    sender = normalize_address(settings.get("address"))
    if not sender:
        raise EmailInviteError("Сначала настройте почту: укажите адрес и пароль приложения")
    recipient = normalize_address(to_email)
    if not recipient:
        raise EmailInviteError("Не указан адрес друга")
    if recipient not in friend_emails(settings):
        raise EmailInviteError("Этот адрес не входит в список друзей — добавьте его")
    secret = settings_password(settings)
    if not secret:
        raise EmailInviteError("Сначала укажите пароль приложения")
    message = build_message(settings, recipient, code, password, inviter_name)
    client = smtp_connect(settings)
    try:
        client.login(sender, secret)
        client.send_message(message)
    except Exception as exc:  # noqa: BLE001
        raise _friendly_network_error(exc) from None
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "to": recipient, "servers": server_endpoints(settings)}


# --------------------------------------------------------------------------- #
#  Разбор входящих писем
# --------------------------------------------------------------------------- #
INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')


def message_text(message: email.message.Message) -> str:
    """Текстовое тело письма без вложений (plain и html — как есть)."""
    chunks: List[str] = []
    try:
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_maintype() != "text":
                    continue
                if part.get_content_disposition() == "attachment":
                    continue
                try:
                    chunks.append(str(part.get_content() or ""))
                except Exception:  # noqa: BLE001 - битая кодировка части
                    continue
        else:
            chunks.append(str(message.get_content() or ""))
    except Exception:  # noqa: BLE001 - запасной путь через raw payload
        raw = message.get_payload(decode=True)
        if isinstance(raw, bytes):
            chunks.append(raw.decode("utf-8", "replace"))
    return "\n".join(chunks)


def internaldate(header: bytes, message: email.message.Message) -> Optional[datetime]:
    """Дата получения письма: INTERNALDATE сервера, иначе заголовок Date.

    Время всегда с часовым поясом: раньше наивный ``datetime`` сравнивался с
    ``datetime.now(timezone.utc)``, вызов падал с ``TypeError``, и письмо
    молча пропускалось (его UID при этом попадал в кэш обработанных).
    """
    value: Optional[datetime] = None
    match = INTERNALDATE_RE.search(header or b"")
    if match:
        try:
            value = email.utils.parsedate_to_datetime(
                match.group(1).decode("ascii", "replace")
            )
        except (TypeError, ValueError, IndexError):
            value = None
    if value is None:
        try:
            value = email.utils.parsedate_to_datetime(str(message.get("Date") or ""))
        except (TypeError, ValueError):
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def clean_invite_password(value: str) -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"нет", "(нет)", "-", "—", "без пароля"}:
        return ""
    return text[:64]


def parse_invite(
    message: email.message.Message,
    allowed: Iterable[str],
    received: datetime,
    uid: str = "",
) -> Optional[Dict[str, Any]]:
    """Приглашение из письма или None, если письмо не подходит.

    Подходит только письмо от адреса из белого списка, с упоминанием GarnyDS
    и кодом комнаты (15 или 31 символ Base62).
    """
    display, address = email.utils.parseaddr(str(message.get("From") or ""))
    sender = str(address or "").strip().lower()
    if not sender or sender not in set(allowed):
        return None
    subject = str(message.get("Subject") or "").strip()
    body = message_text(message)
    text = subject + "\n" + body
    if APP_MARK.lower() not in text.lower():
        return None
    match = CODE_LINE_RE.search(text) or ROOM_CODE_RE.search(text)
    if not match:
        return None
    code = valid_code(match.group(1))
    if not code:
        return None
    password = ""
    secret_match = PASSWORD_LINE_RE.search(text)
    if secret_match:
        password = clean_invite_password(secret_match.group(1))
    return {
        "uid": str(uid or ""),
        "code": code,
        "password": password,
        "from": sender,
        "fromName": clean_friend_name(display) or sender,
        "subject": subject[:120],
        "received": int(received.timestamp()),
    }


def normalize_subject(value: Any) -> str:
    """Тема без лишних пробелов и регистра — для точного сравнения."""
    return " ".join(str(value or "").split()).casefold()


def is_invite_letter(
    message: email.message.Message,
    allowed: Iterable[str],
) -> bool:
    """Письмо-приглашение GarnyDS от друга из белого списка.

    Удалять из ящика разрешено только такие письма: отправитель обязан быть
    в белом списке, тема — точно «GarnyDS: приглашение в комнату».
    """
    _display, address = email.utils.parseaddr(str(message.get("From") or ""))
    sender = str(address or "").strip().lower()
    if not sender or sender not in set(allowed):
        return False
    return normalize_subject(message.get("Subject")) == normalize_subject(SUBJECT_TEXT)


class SeenCache:
    """Помнит обработанные UID писем по папкам, чтобы приглашение не срабатывало дважды."""

    def __init__(self, folder: Path) -> None:
        self._path = Path(folder) / LAST_CHECK_FILE
        self._lock = threading.Lock()
        self._address = ""
        self._folder = "INBOX"
        self._stores: Dict[str, Dict[str, Any]] = {}
        self._loaded = False

    def prepare(self, address: str, folder: str = "INBOX") -> None:
        """Загружает состояние для адреса и папки (повторный вызов безопасен)."""
        name = str(folder or "INBOX")
        with self._lock:
            if self._loaded and self._address == address and self._folder == name:
                return
            self._address = str(address or "")
            self._folder = name
            self._loaded = True
            self._stores = {}
        data: Any = {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            return
        if str(data.get("address") or "") != self._address:
            return
        stores = self._read_stores(data)
        with self._lock:
            self._stores = stores

    @staticmethod
    def _read_stores(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Новый формат — по папкам, старый (один список UID) — только для INBOX."""
        stores: Dict[str, Dict[str, Any]] = {}
        folders = data.get("folders")
        if isinstance(folders, dict):
            for name, entry in folders.items():
                if not isinstance(entry, dict):
                    continue
                stores[str(name)] = {
                    "uidValidity": str(entry.get("uidValidity") or ""),
                    "seen": {
                        str(item) for item in (entry.get("seen") or []) if str(item)
                    },
                }
        if not stores:
            stores["INBOX"] = {
                "uidValidity": str(data.get("uidValidity") or ""),
                "seen": {str(item) for item in (data.get("seen") or []) if str(item)},
            }
        return stores

    def known(self, uidvalidity: str) -> set:
        with self._lock:
            entry = self._stores.get(self._folder) or {}
            stored = str(entry.get("uidValidity") or "")
            seen = {str(item) for item in (entry.get("seen") or set()) if str(item)}
        if uidvalidity and not stored:
            # Старым UID без UIDVALIDITY не доверяем: папку могли пересоздать.
            return set()
        if uidvalidity and stored and uidvalidity != stored:
            # UID сменились вместе с папкой: старые записи ничего не значат.
            return set()
        return seen

    @staticmethod
    def _ordered(values: Iterable[str]) -> List[str]:
        return sorted(values, key=lambda item: int(item) if str(item).isdigit() else 0)

    def remember(self, uidvalidity: str, uids: Iterable[str]) -> None:
        with self._lock:
            entry = self._stores.setdefault(
                self._folder, {"uidValidity": "", "seen": set()}
            )
            stored = str(entry.get("uidValidity") or "")
            seen = {str(item) for item in (entry.get("seen") or set()) if str(item)}
            if uidvalidity and stored != uidvalidity:
                seen = set()
            if uidvalidity:
                entry["uidValidity"] = str(uidvalidity)
            seen.update(str(uid) for uid in uids if str(uid))
            if len(seen) > MAX_SEEN_UIDS:
                seen = set(self._ordered(seen)[-MAX_SEEN_UIDS:])
            entry["seen"] = seen
            snapshot = {
                "address": self._address,
                "folders": {
                    name: {
                        "uidValidity": str(item.get("uidValidity") or ""),
                        "seen": self._ordered(item.get("seen") or set()),
                    }
                    for name, item in self._stores.items()
                },
            }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._path.with_suffix(".tmp")
            temp.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(temp, self._path)
        except OSError:
            pass


def _quote_folder(name: str) -> str:
    """Имя папки в кавычках с экранированием — для SELECT."""
    text = str(name or "").replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % text


def _uidvalidity(mailbox: imaplib.IMAP4) -> str:
    """UIDVALIDITY открытой папки (пусто, если сервер не сообщил)."""
    try:
        _name, values = mailbox.response("UIDVALIDITY")
    except Exception:  # noqa: BLE001 - сервер мог не сообщить UIDVALIDITY
        return ""
    if not values or not values[0]:
        return ""
    first = values[0]
    if isinstance(first, bytes):
        return first.decode("ascii", "ignore")
    return str(first)


def _supports_uidplus(mailbox: imaplib.IMAP4) -> bool:
    """Сервер умеет UID EXPUNGE: удалять письма точечно, не трогая чужие."""
    try:
        for item in mailbox.capabilities:
            text = item.decode("ascii", "ignore") if isinstance(item, bytes) else str(item)
            if text.strip().upper() == "UIDPLUS":
                return True
    except Exception:  # noqa: BLE001 - capabilities недоступны
        return False
    return False


def _folder_from_list_line(line: str) -> str:
    """Имя папки из строки LIST: после флагов идёт разделитель, затем имя."""
    text = str(line or "").strip()
    if text.startswith("("):
        end = text.find(")")
        if end < 0:
            return ""
        text = text[end + 1:].strip()
    parts = text.split(None, 1)
    if len(parts) < 2:
        return ""
    name = parts[1].strip()
    if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
        name = name[1:-1]
    return re.sub(r"\\(.)", r"\1", name).strip()


# Стандартные имена папки спама: флаг \\Junk есть не у всех серверов, а
# Mail.ru отдаёт имя в mUTF-7 ("&BCEEPwQwBDw-" — это «Спам»).
JUNK_FOLDER_NAMES = ("Spam", "Junk", "&BCEEPwQwBDw-", "[Gmail]/Spam")


def junk_folder_name(mailbox: imaplib.IMAP4) -> str:
    """Папка «Спам»: сначала флаг \\Junk в ответе LIST, затем известные имена."""
    try:
        status, data = mailbox.list()
    except Exception:  # noqa: BLE001 - список папок не критичен
        return ""
    if status != "OK" or not data:
        return ""
    names: List[str] = []
    for item in data:
        if not item:
            continue
        line = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
        flags = ""
        if line.strip().startswith("("):
            end = line.find(")")
            if end > 0:
                flags = line[1:end]
        name = _folder_from_list_line(line)
        if not name:
            continue
        if "\\JUNK" in flags.upper():
            return name
        names.append(name)
    # Сервер не пометил спам флагом \\Junk: ищем стандартное имя папки.
    lowered = {name.casefold(): name for name in names}
    for candidate in JUNK_FOLDER_NAMES:
        found = lowered.get(candidate.casefold())
        if found:
            return found
    return ""


def _scan_folder(
    mailbox: imaplib.IMAP4,
    address: str,
    folder: str,
    cache: SeenCache,
    allowed: Iterable[str],
    moment: datetime,
    auto_mode: bool,
) -> List[Dict[str, Any]]:
    """Открывает папку и собирает свежие приглашения.

    Письма-приглашения удаляются только в режиме ``auto``: в режиме ``notify``
    письмо остаётся в ящике, а обработанный UID лишь запоминается в кэше.
    """
    cache.prepare(address, folder)
    # Не readonly: в режиме auto письмо-приглашение удаляется после проверки.
    status, _data = mailbox.select(_quote_folder(folder), readonly=False)
    if status != "OK":
        status, _data = mailbox.select(folder, readonly=False)
    if status != "OK":
        if folder.upper() == "INBOX":
            raise EmailInviteError("Не удалось открыть папку «Входящие»")
        return []
    uidvalidity = _uidvalidity(mailbox)
    status, data = mailbox.uid("search", None, "ALL")
    if status != "OK":
        return []
    raw = data[0] if data else b""
    if isinstance(raw, tuple):
        raw = raw[0]
    listing = raw.decode("ascii", "ignore") if isinstance(raw, bytes) else str(raw or "")
    # UID — числа: сортировка строками поставила бы «9» после «10», и срез
    # uids[-FETCH_LIMIT:] взял бы не самые свежие письма.
    uids = sorted([item for item in listing.split() if item.isdigit()], key=int)
    known = cache.known(uidvalidity)
    fresh = [uid for uid in uids[-FETCH_LIMIT:] if uid not in known]
    handled: List[str] = []
    to_delete: List[str] = []
    invites: List[Dict[str, Any]] = []
    for uid in reversed(fresh):
        status, chunk = mailbox.uid("fetch", uid, "(UID INTERNALDATE BODY.PEEK[])")
        if status != "OK" or not chunk:
            continue
        header = b""
        body = b""
        for item in chunk:
            if isinstance(item, tuple) and len(item) == 2:
                header = item[0] or b""
                body = item[1] or b""
                break
        if not body:
            continue
        try:
            message = email.message_from_bytes(body, policy=email.policy.default)
        except Exception:  # noqa: BLE001 - битое письмо пропускаем
            continue
        # Письмо разобрано — только теперь запоминаем UID (старое или чужое
        # письмо тоже, иначе оно разбирается на каждом опросе). При сбое
        # декодирования UID не запоминается: письмо проверим ещё раз.
        handled.append(uid)
        # Из ящика убираем только письма-приглашения GarnyDS от друзей и
        # только в режиме auto: в notify письмо остаётся у пользователя.
        letter = is_invite_letter(message, allowed)
        if letter and auto_mode:
            to_delete.append(uid)
        received = internaldate(header, message)
        if received is None:
            if letter:
                # Письмо от друга из белого списка, но заголовок даты потерян:
                # считаем его свежим, иначе приглашение пропадёт молча.
                received = moment
            else:
                continue
        try:
            age = (moment - received).total_seconds()
        except TypeError:
            continue
        if age > MAX_AGE_SECONDS or age < -3600:
            # Приглашение слишком старое (или письмо из далёкого будущего):
            # не используем, но UID уже в handled — повторно не разбираем.
            continue
        invite = parse_invite(message, allowed, received, uid)
        if invite is not None:
            invite["removed"] = bool(letter and auto_mode)
            invites.append(invite)
    if to_delete:
        uid_set = ",".join(to_delete)
        try:
            mailbox.uid("store", uid_set, "+FLAGS", r"(\Deleted)")
            # Без UIDPLUS expunge() вымел бы все письма с \Deleted, включая чужие.
            if _supports_uidplus(mailbox):
                mailbox.uid("expunge", uid_set)
        except Exception:  # noqa: BLE001 - сбой очистки не мешает приглашениям
            pass
    if handled:
        cache.remember(uidvalidity, handled)
    return invites


def fetch_invites(
    settings: Dict[str, Any],
    cache: SeenCache,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Читает свежие письма из «Входящих» (при их отсутствии — «Спама»)."""
    address = normalize_address(settings.get("address"))
    if not address:
        raise EmailInviteError("Сначала укажите адрес почты")
    allowed = set(friend_emails(settings))
    if not allowed:
        return []
    password = settings_password(settings)
    if not password:
        raise EmailInviteError("Сначала укажите пароль приложения")
    incoming = settings.get("incoming")
    incoming = incoming if isinstance(incoming, dict) else {}
    auto_mode = str(incoming.get("mode") or "") == "auto"
    moment = now or datetime.now(timezone.utc)
    invites: List[Dict[str, Any]] = []
    mailbox = imap_connect(settings)
    try:
        mailbox.login(address, password)
        invites = _scan_folder(
            mailbox, address, "INBOX", cache, allowed, moment, auto_mode
        )
        if not invites:
            # Письмо от незнакомца часто попадает в «Спам» — проверяем и его.
            junk = junk_folder_name(mailbox)
            if junk:
                invites.extend(
                    _scan_folder(
                        mailbox, address, junk, cache, allowed, moment, auto_mode
                    )
                )
    except EmailInviteError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _friendly_network_error(exc) from None
    finally:
        try:
            mailbox.logout()
        except Exception:  # noqa: BLE001
            pass
    return invites


# --------------------------------------------------------------------------- #
#  Фоновая служба: настройки, отправка, сессия поиска 10 минут
# --------------------------------------------------------------------------- #
class EmailInviteService:
    """Держит настройки почты и фоновый поиск приглашений.

    Сеть не трогается в конструкторе и при старте приложения: только когда
    пользователь сохранил почту и включил поиск. Поток — daemon, при выходе
    останавливается через ``shutdown()``.
    """

    def __init__(
        self,
        config_get: Any,
        config_set: Any,
        storage_dir: Path,
        logger: Any = None,
    ) -> None:
        self._config_get = config_get
        self._config_set = config_set
        self._logger = logger
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stopped = False
        self._thread: Optional[threading.Thread] = None
        self._status = "off"
        self._deadline = 0.0
        self._next_poll = 0.0
        self._last_check = 0.0
        self._last_error = ""
        self._invite: Optional[Dict[str, Any]] = None
        self._cache = SeenCache(storage_dir)

    # ----------------------------- служебное ------------------------------- #
    def _log(self, message: str) -> None:
        if self._logger is None:
            return
        try:
            self._logger(message)
        except Exception:  # noqa: BLE001
            pass

    def _read_settings(self) -> Dict[str, Any]:
        try:
            raw = self._config_get().get("email")
        except Exception as exc:  # noqa: BLE001
            self._log("почта: не удалось прочитать настройки: %s" % exc)
            raw = {}
        return sanitize_settings(raw)

    @staticmethod
    def _configured(settings: Dict[str, Any]) -> bool:
        if not settings.get("address") or not settings.get("appPassword"):
            return False
        try:
            server_endpoints(settings)
        except EmailInviteError:
            return False
        return True

    # ------------------------------- поток --------------------------------- #
    def start(self) -> None:
        """Запускает фоновый поток (повторный вызов безопасен)."""
        with self._lock:
            thread = self._thread
            if thread is not None and thread.is_alive():
                return
            self._stopped = False
            self._thread = threading.Thread(
                target=self._worker, name="GarnyDS-Email", daemon=True
            )
            thread = self._thread
        thread.start()

    def shutdown(self) -> None:
        with self._lock:
            self._stopped = True
            self._status = "off"
            self._invite = None
            thread = self._thread
            self._thread = None
        self._wake.set()
        if thread is not None and thread.is_alive():
            if thread is not threading.current_thread():
                thread.join(timeout=2.5)

    def autostart(self) -> None:
        """После запуска приложения поиск ждёт кнопки «Искать приглашение»."""
        settings = self._read_settings()
        if not settings["incoming"]["enabled"]:
            return
        if not self._configured(settings):
            return
        # Автозапуска нет: при открытии программы сессия не открывается.
        # Поток опроса поднимет start_search() по нажатию кнопки на главной.
        self._log("почта: поиск приглашений ждёт кнопки «Искать приглашение»")

    def _worker(self) -> None:
        while True:
            with self._lock:
                if self._stopped:
                    return
                status = self._status
                deadline = self._deadline
                next_poll = self._next_poll
            if status not in ("searching", "error"):
                if self._wake.wait(1.0):
                    self._wake.clear()
                continue
            now = time.time()
            if deadline and now >= deadline:
                with self._lock:
                    if (
                        self._status in ("searching", "error")
                        and self._deadline
                        and now >= self._deadline
                    ):
                        self._status = "expired"
                continue
            if next_poll > now:
                if self._wake.wait(min(next_poll - now, 1.0)):
                    self._wake.clear()
                continue
            self._poll_once()

    def _poll_once(self) -> None:
        settings = self._read_settings()
        if not self._configured(settings):
            with self._lock:
                self._status = "off"
                self._next_poll = time.time() + POLL_INTERVAL
            return
        try:
            invites = fetch_invites(settings, self._cache)
        except EmailInviteError as exc:
            self._log("почта: %s" % exc.message)
            with self._lock:
                if self._stopped:
                    return
                self._last_error = exc.message
                self._status = "error"
                self._next_poll = time.time() + POLL_INTERVAL
            return
        except Exception as exc:  # noqa: BLE001 - поток не должен падать
            self._log("почта: неожиданная ошибка опроса: %s" % exc)
            with self._lock:
                if self._stopped:
                    return
                self._last_error = "Не удалось проверить почту: %s" % exc
                self._status = "error"
                self._next_poll = time.time() + POLL_INTERVAL
            return
        with self._lock:
            if self._stopped:
                return
            self._last_error = ""
            self._last_check = int(time.time())
            self._next_poll = time.time() + POLL_INTERVAL
            if self._status == "error":
                self._status = "searching"
            if invites:
                if self._invite is None:
                    self._invite = invites[0]
                # Приглашение получено: фоновый опрос больше не нужен —
                # сессия закрывается сразу, кнопка на главной возвращается
                # в состояние «Искать приглашение».
                self._status = "idle"
                self._deadline = 0.0
        if invites:
            self._log(
                "почта: приглашение от %s (код комнаты получен)"
                % invites[0].get("from", "")
            )

    # --------------------------- публичное API ---------------------------- #
    def public_config(self) -> Dict[str, Any]:
        """Настройки без секрета: пароль приложения наружу не отдаётся."""
        settings = self._read_settings()
        server_error = ""
        try:
            endpoints = server_endpoints(settings)
        except EmailInviteError as exc:
            endpoints = {
                "provider": "",
                "smtp": {"host": "", "port": 0, "ssl": False},
                "imap": {"host": "", "port": 0},
            }
            server_error = exc.message
        with self._lock:
            status = self._status
            deadline = self._deadline
            last_check = self._last_check
            last_error = self._last_error
            invite_waiting = self._invite is not None
            stopped = self._stopped
        if stopped:
            status = "off"
        now = time.time()
        remaining = 0
        if deadline and now < deadline and status in ("searching", "error", "paused"):
            remaining = max(0, int(deadline - now))
        elif deadline and now >= deadline and status != "expired":
            status = "expired"
        if status == "off" and not stopped and settings["incoming"]["enabled"]:
            if self._configured(settings):
                status = "idle"
        return {
            "ok": True,
            "available": bool(Fernet is not None or _IS_ANDROID),
            "address": settings["address"],
            "hasPassword": bool(settings["appPassword"]),
            "provider": endpoints["provider"],
            "servers": endpoints,
            "serverError": server_error,
            "friends": settings["friends"],
            "incoming": settings["incoming"],
            "status": status,
            "remaining": remaining,
            "lastCheck": int(last_check),
            "lastError": last_error,
            "inviteWaiting": invite_waiting,
            "sessionSeconds": int(SESSION_SECONDS),
            "pollInterval": int(POLL_INTERVAL),
        }

    def update_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Сохраняет настройки почты. Пароль приложения шифруется сразу."""
        payload = payload if isinstance(payload, dict) else {}
        current = self._read_settings()
        updated = dict(current)
        if "address" in payload:
            updated["address"] = normalize_address(payload.get("address"))
        if payload.get("clearPassword"):
            updated["appPassword"] = ""
            updated["keySalt"] = ""
        else:
            secret = payload.get("appPassword")
            if isinstance(secret, str) and secret.strip():
                salt = str(updated.get("keySalt") or "") or new_salt()
                updated["keySalt"] = salt
                updated["appPassword"] = encrypt_secret(secret.strip(), salt)
        if "friends" in payload:
            updated["friends"] = sanitize_friends(payload.get("friends"))
        incoming = payload.get("incoming")
        if isinstance(incoming, dict):
            mode = str(incoming.get("mode") or current["incoming"]["mode"]).lower()
            updated["incoming"] = {
                "enabled": bool(incoming.get("enabled", current["incoming"]["enabled"])),
                "mode": "auto" if mode == "auto" else "notify",
            }
        if "smtpHost" in payload:
            updated["smtpHost"] = str(payload.get("smtpHost") or "").strip()[:120]
        if "imapHost" in payload:
            updated["imapHost"] = str(payload.get("imapHost") or "").strip()[:120]
        if "smtpPort" in payload:
            updated["smtpPort"] = normalize_port(payload.get("smtpPort"), 465)
        if "imapPort" in payload:
            updated["imapPort"] = normalize_port(payload.get("imapPort"), 993)
        self._config_set({"email": updated})
        now = time.time()
        if not updated["incoming"]["enabled"]:
            with self._lock:
                if self._status != "off":
                    self._status = "paused"
        else:
            # Флажок «Искать приглашения в письмах» включили снова: живая сессия
            # (пауза от кнопки или от входа в комнату) продолжается. Иначе
            # статус «пауза» оставался бы навсегда и поиск не запускался бы до
            # перезапуска программы.
            with self._lock:
                if self._status == "paused" and self._deadline:
                    if self._deadline > now:
                        self._status = "searching"
                        self._next_poll = min(self._next_poll or now, now)
                    else:
                        self._status = "expired"
        self._wake.set()
        self._log("почта: настройки сохранены (%s)" % (updated["address"] or "без адреса"))
        return self.public_config()

    def test_now(self) -> Dict[str, Any]:
        settings = self._read_settings()
        if not settings.get("address"):
            raise EmailInviteError("Сначала укажите адрес почты и сохраните настройки")
        return test_connection(settings)

    def send(
        self,
        friend_email: str,
        code: str,
        password: str = "",
        inviter_name: str = "",
    ) -> Dict[str, Any]:
        settings = self._read_settings()
        if not settings.get("address"):
            raise EmailInviteError("Сначала настройте почту и сохраните настройки")
        result = send_invite(settings, friend_email, code, password, inviter_name)
        self._log("почта: приглашение отправлено на %s" % result.get("to", ""))
        return result

    # --------------------------- сессия поиска ---------------------------- #
    def start_search(
        self, resume: bool = False, silent: bool = False
    ) -> Dict[str, Any]:
        """Открывает 10-минутную сессию поиска входящих приглашений."""
        settings = self._read_settings()
        if not self._configured(settings):
            if silent:
                return self.public_config()
            raise EmailInviteError(
                "Сначала сохраните адрес почты и пароль приложения в настройках почты"
            )
        self.start()
        now = time.time()
        with self._lock:
            if resume and self._deadline:
                if self._deadline > now:
                    if self._status in ("paused", "error", "off", "idle"):
                        self._status = "searching"
                    self._next_poll = min(self._next_poll, now)
                else:
                    self._status = "expired"
            else:
                self._deadline = now + SESSION_SECONDS
                self._status = "searching"
                self._next_poll = now
                self._last_error = ""
                self._invite = None
        self._wake.set()
        self._log("почта: поиск приглашений запущен на 10 минут")
        return self.public_config()

    def stop_search(self) -> Dict[str, Any]:
        """Пауза сессии: время сессии при этом продолжает идти."""
        with self._lock:
            if self._status in ("searching", "error"):
                self._status = "paused"
        return self.public_config()

    def incoming(self) -> Dict[str, Any]:
        """Забирает найденное приглашение один раз (после выдачи — очистка)."""
        with self._lock:
            invite = self._invite
            self._invite = None
        payload = self.public_config()
        payload["invite"] = invite
        return payload
