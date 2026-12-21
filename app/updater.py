"""Автообновление GarnyDS с GitHub Releases (только стандартная библиотека).

Как работает:

  1. ``check()`` читает последний релиз через GitHub API, выбирает установщик
     Windows (``GarnyDS-<версия>-setup.exe``) и запоминает его адрес; результат
     кэшируется на ``CHECK_TTL`` секунд, чтобы не упираться в лимит GitHub;
  2. ``status()`` отдаёт состояние без сети — его опрашивает интерфейс;
  3. ``install()`` скачивает установщик в фоне (прогресс виден в статусе),
     сверяет SHA-256 (digest из API или файл ``SHA256SUMS.txt`` релиза),
     отдаёт мьютекс одного экземпляра (``before_launch``) и запускает
     установщик с ключами ``/SILENT /CLOSEAPPLICATIONS /RESTARTAPPLICATIONS``.
     Сразу после запуска приложение закрывается: Inno Setup сам освобождает
     занятые файлы, а программу после тихой установки запускает [Run] из
     installer.iss. Мьютекс отдаётся ДО запуска: с открытым хендлом установщик
     (``AppMutex`` в installer.iss) показал бы окно «обнаружен запущенный
     экземпляр GarnyDS» и ждал бы нажатия «Повторить»;
  4. ``cleanup_downloads()`` полностью очищает папку скачанных обновлений —
     её вызывает новая версия при старте: удалить установщик изнутри установки
     нельзя, Inno Setup ещё держит файл.

Модуль намеренно не знает про FastAPI и pywebview: пути и «как закрыться»
передаёт ``main.py``. На телефоне (APK) установка не поддерживается — интерфейс
показывает ссылку на страницу релизов.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

APP_NAME = "GarnyDS"
# Репозиторий с релизами: можно переопределить переменной окружения.
REPO = os.environ.get("GARNYDS_UPDATE_REPO", "romanchic35-netizen/GarnyDS-P2P").strip()
RELEASES_API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases" % REPO
# Проверку версии кэшируем: GitHub API пускает без токена только 60 запросов в час.
CHECK_TTL = 600
# Таймаут сети: проверка идёт в фоне и не должна задерживать интерфейс.
NETWORK_TIMEOUT = 6
DOWNLOAD_CHUNK = 262144
SETUP_SUFFIX = "-setup.exe"
APK_SUFFIX = ".apk"
SUMS_SUFFIX = "sha256sums.txt"
# Версия релиза: тег бывает нечисловым («P2P») или с префиксом v («v4.2.3.2»),
# поэтому номер X.Y.Z[.B] ищем без привязки к границе слова, но не внутри числа
# и не внутри более длинного номера версии.
VERSION_RE = re.compile(r"(?<![\d.])(\d+\.\d+\.\d+(?:\.\d+)?)(?!\d)")
# Ключи Inno Setup: без окон, мастер сам закрывает занятые файлы и возвращает
# приложение после установки. Программу дополнительно запускает [Run].
SETUP_ARGS = ["/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"]
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

_lock = threading.Lock()
_log: Callable[[str], None] = lambda message: None
_state: Dict[str, Any] = {
    "stage": "idle",
    "version": "",
    "tag": "",
    "notes": "",
    "assetUrl": "",
    "assetName": "",
    "assetSize": 0,
    "apkUrl": "",
    "sha256": "",
    "htmlUrl": RELEASES_PAGE,
    "error": "",
    "checkedAt": 0.0,
    "downloaded": 0,
    "total": 0,
    "percent": 0.0,
}
_worker: Optional[threading.Thread] = None


# --------------------------------------------------------------------------- #
#  Вспомогательные функции
# --------------------------------------------------------------------------- #
def set_logger(func: Callable[[str], None]) -> None:
    """Подключает журнал приложения (main.log) к сообщениям обновления."""
    global _log
    if callable(func):
        _log = func


def releases_page() -> str:
    return RELEASES_PAGE


def platform_mode() -> str:
    """windows — установщик, apk — только ссылка, none — обновление не нужно."""
    if os.environ.get("GARNYDS_ANDROID", "").strip() == "1":
        return "apk"
    return "windows" if os.name == "nt" else "none"


def version_tuple(value: str) -> tuple:
    """«1.5.2» → (1, 5, 2, 0): сравнение версий без внешних библиотек.

    Номер бывает из трёх или четырёх чисел («4.2.3» / «4.2.3.2»), поэтому
    кортеж всегда добивается нулями до четырёх элементов — иначе «4.2.3» и
    «4.2.3.1» сравнивались бы как разные длины.
    """
    parts = []
    for chunk in str(value or "").replace("-", ".").replace("_", ".").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def _version_from_text(value: Any) -> str:
    """Первый номер X.Y.Z[.B] в строке: «GarnDS 4.0.0 release» → «4.0.0»."""
    match = VERSION_RE.search(str(value or ""))
    return match.group(1) if match else ""


def _release_version(tag: str, name: str, assets: List[Dict[str, Any]]) -> str:
    """Версия релиза: тег, затем название, затем имена файлов установщика/APK.

    Тег бывает нечисловым («P2P»), поэтому одного тега недостаточно: версия
    берётся из названия релиза или из ``GarnyDS-4.0.0-setup.exe``.
    """
    version = _version_from_text(tag) or _version_from_text(name)
    if version:
        return version
    for asset in assets:
        if isinstance(asset, dict):
            found = _version_from_text(asset.get("name"))
            if found:
                return found
    return ""


def _asset_sha256(asset: Dict[str, Any]) -> str:
    """SHA-256 из поля digest GitHub API вида «sha256:...» (иначе пусто)."""
    digest = str(asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        value = digest.split(":", 1)[1].strip()
        if re.fullmatch(r"[0-9a-f]{64}", value):
            return value
    return ""


def _read_sums(url: str) -> Dict[str, str]:
    """Разбирает SHA256SUMS.txt релиза: имя файла → контрольная сумма."""
    if not url:
        return {}
    request = urllib.request.Request(
        url, headers={"User-Agent": "%s updater" % APP_NAME}
    )
    with urllib.request.urlopen(request, timeout=NETWORK_TIMEOUT) as response:
        text = response.read(262144).decode("utf-8", "replace")
    sums: Dict[str, str] = {}
    for line in text.splitlines():
        parts = line.replace("*", " ").split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sums[parts[1].strip().lower()] = parts[0].lower()
    return sums


def _fail(message: str) -> None:
    text = str(message or "").strip() or "неизвестная ошибка"
    _log("Обновление: %s" % text)
    with _lock:
        _state.update({"stage": "error", "error": text})


def _fetch_release() -> Dict[str, Any]:
    """Читает последний релиз GitHub: версия, установщик, APK и SHA-256."""
    if not REPO:
        raise RuntimeError("репозиторий обновлений не задан")
    request = urllib.request.Request(
        RELEASES_API,
        headers={
            "User-Agent": "%s updater" % APP_NAME,
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=NETWORK_TIMEOUT) as response:
        raw = response.read().decode("utf-8", "replace")
    payload = json.loads(raw or "{}")
    if not isinstance(payload, dict):
        raise RuntimeError("ответ GitHub не разобран")
    tag = str(payload.get("tag_name") or "").strip()
    title = str(payload.get("name") or "").strip()
    assets = [item for item in (payload.get("assets") or []) if isinstance(item, dict)]
    version = _release_version(tag, title, assets)
    if not version:
        raise RuntimeError("в релизе нет номера версии")
    asset_url = ""
    asset_name = ""
    asset_size = 0
    asset_sha = ""
    apk_url = ""
    sums_url = ""
    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not url:
            continue
        lower = name.lower()
        if lower.endswith(SUMS_SUFFIX):
            sums_url = url
            continue
        if not asset_url and lower.endswith(SETUP_SUFFIX):
            asset_url = url
            asset_name = name
            try:
                asset_size = int(asset.get("size") or 0)
            except (TypeError, ValueError):
                asset_size = 0
            asset_sha = _asset_sha256(asset)
        elif not apk_url and lower.endswith(APK_SUFFIX):
            apk_url = url
    if asset_name and not asset_sha and sums_url:
        try:
            asset_sha = _read_sums(sums_url).get(asset_name.lower(), "")
        except Exception as exc:  # noqa: BLE001 - файл сумм не обязателен
            _log("Обновление: SHA256SUMS.txt не прочитан: %s" % exc)
    return {
        "version": version,
        "tag": tag,
        "notes": str(payload.get("body") or "").strip(),
        "assetUrl": asset_url,
        "assetName": asset_name,
        "assetSize": asset_size,
        "sha256": asset_sha,
        "apkUrl": apk_url,
        "htmlUrl": str(payload.get("html_url") or RELEASES_PAGE).strip(),
    }


# --------------------------------------------------------------------------- #
#  Публичный интерфейс
# --------------------------------------------------------------------------- #
def status(current: str) -> Dict[str, Any]:
    """Состояние обновления без обращения к сети — для опроса из интерфейса."""
    with _lock:
        data = dict(_state)
    mode = platform_mode()
    latest = str(data.get("version") or "").strip()
    available = bool(latest) and is_newer(latest, current)
    asset_url = str(data.get("assetUrl") or "")
    apk_url = str(data.get("apkUrl") or "")
    installable = mode == "windows" and bool(asset_url)
    stage = str(data.get("stage") or "idle")
    if not available and stage != "error":
        # Обновления нет — незачем показывать «скачиваю» или «готово».
        stage = "idle"
    return {
        "ok": True,
        "mode": mode,
        "current": str(current or ""),
        "latest": latest,
        "tag": str(data.get("tag") or ""),
        "available": available,
        "installable": installable,
        "stage": stage,
        "percent": int(round(float(data.get("percent") or 0))),
        "downloaded": int(data.get("downloaded") or 0),
        "total": int(data.get("total") or 0),
        "error": str(data.get("error") or ""),
        "notes": str(data.get("notes") or ""),
        "checkedAt": float(data.get("checkedAt") or 0),
        "htmlUrl": str(data.get("htmlUrl") or RELEASES_PAGE),
        "assetName": str(data.get("assetName") or ""),
        "assetUrl": asset_url,
        "sha256": str(data.get("sha256") or ""),
        "apkUrl": apk_url,
    }


def check(current: str, force: bool = False) -> Dict[str, Any]:
    """Проверяет последний релиз GitHub (кэш ``CHECK_TTL`` секунд)."""
    with _lock:
        checked = float(_state.get("checkedAt") or 0)
        stage = str(_state.get("stage") or "idle")
        busy = stage in ("downloading", "installing")
        fresh = bool(checked) and (time.time() - checked) < CHECK_TTL
        if busy or (fresh and not force):
            return status(current)
        _state["stage"] = "checking"
    release: Dict[str, Any] = {}
    error = ""
    try:
        release = _fetch_release()
    except Exception as exc:  # noqa: BLE001 - сеть бывает недоступна
        error = str(exc) or exc.__class__.__name__
    with _lock:
        if error:
            _state.update(
                {"stage": "error", "error": error, "checkedAt": time.time()}
            )
        else:
            _state.update(
                {
                    "stage": "idle",
                    "error": "",
                    "version": str(release.get("version") or ""),
                    "tag": str(release.get("tag") or ""),
                    "notes": str(release.get("notes") or ""),
                    "assetUrl": str(release.get("assetUrl") or ""),
                    "assetName": str(release.get("assetName") or ""),
                    "assetSize": int(release.get("assetSize") or 0),
                    "sha256": str(release.get("sha256") or ""),
                    "apkUrl": str(release.get("apkUrl") or ""),
                    "htmlUrl": str(release.get("htmlUrl") or RELEASES_PAGE),
                    "checkedAt": time.time(),
                }
            )
    if error:
        _log("Обновление: проверка не удалась: %s" % error)
    else:
        _log(
            "Обновление: последний релиз %s (установщик %s)"
            % (release.get("version"), release.get("assetName") or "нет")
        )
    return status(current)


def _open_apk(current: str) -> Dict[str, Any]:
    """Android: установка внутри приложения недоступна — отдаём ссылку на APK."""
    with _lock:
        apk_url = str(_state.get("apkUrl") or "")
        html_url = str(_state.get("htmlUrl") or RELEASES_PAGE)
    if not apk_url:
        # Данные могли устареть — перечитываем релиз.
        check(current, force=True)
        with _lock:
            apk_url = str(_state.get("apkUrl") or "")
            html_url = str(_state.get("htmlUrl") or RELEASES_PAGE)
    url = apk_url or html_url
    _log("Обновление: APK — открываю ссылку %s" % url)
    data = status(current)
    data.update({"ok": True, "action": "open", "url": url})
    return data


def _keeps_installer(name: str, current: str) -> bool:
    """Установщик новее установленной версии не трогаем: обновление не прошло."""
    if not name.lower().endswith(SETUP_SUFFIX):
        return False
    version = _version_from_text(name)
    return bool(version) and is_newer(version, current)


def cleanup_downloads(target_dir: Path, current: str) -> int:
    """Полностью очищает папку скачанных обновлений; возвращает число оставшихся.

    Вызывается новая версия при старте (после установки обновления) и
    ``install()`` перед новой загрузкой. Установщик новее текущей версии
    остаётся: значит, установка не состоялась и файл ещё пригодится. Занятые
    файлы (их ещё держит установщик) пропускаются — попытку повторит фоновый
    поток при старте или следующий запуск. Несуществующую папку не создаёт.
    """
    folder = Path(target_dir)
    with _lock:
        if str(_state.get("stage") or "") in ("downloading", "installing", "ready"):
            return 0
    if not folder.is_dir():
        return 0
    try:
        entries = list(folder.iterdir())
    except OSError as exc:
        _log("Обновление: папка загрузок недоступна: %s" % exc)
        return 0
    removed = 0
    left = 0
    for item in entries:
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
                if item.exists():
                    left += 1
                else:
                    removed += 1
                continue
            if _keeps_installer(item.name, current):
                left += 1
                continue
            item.unlink(missing_ok=True)
            removed += 1
        except OSError:
            left += 1
            continue
    if removed:
        _log("Обновление: папка загрузок очищена (удалено файлов %d)" % removed)
    if left:
        _log("Обновление: в папке загрузок осталось файлов %d" % left)
    return left


def install(
    current: str,
    target_dir: Path,
    before_install: Optional[Callable[[], None]] = None,
    before_launch: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Скачивает установщик в фоне и запускает его.

    ``before_launch`` вызывается перед запуском установщика: приложение отдаёт
    именованный мьютекс одного экземпляра (``AppMutex`` в installer.iss), иначе
    Inno Setup показывает окно «обнаружен запущенный экземпляр GarnyDS» и ждёт,
    пока программу закроют вручную. ``before_install`` вызывается после запуска
    установщика: приложение закрывает окно и серверы, чтобы Inno Setup заменил
    файлы. На Android вместо загрузки возвращается ссылка на APK
    (``action=open``).
    """
    global _worker
    mode = platform_mode()
    if mode == "apk":
        return _open_apk(current)
    with _lock:
        stage = str(_state.get("stage") or "idle")
        if stage in ("downloading", "installing"):
            return status(current)
        asset_url = str(_state.get("assetUrl") or "")
        asset_name = str(_state.get("assetName") or "")
        version = str(_state.get("version") or "")
        asset_size = int(_state.get("assetSize") or 0)
        asset_sha = str(_state.get("sha256") or "")
    if mode != "windows":
        _fail("Обновление доступно только в приложении GarnyDS для Windows")
        return status(current)
    if not asset_url or not is_newer(version, current):
        # Ссылка на файл могла протухнуть — обновляем данные о релизе.
        check(current, force=True)
        with _lock:
            asset_url = str(_state.get("assetUrl") or "")
            asset_name = str(_state.get("assetName") or "")
            version = str(_state.get("version") or "")
            asset_size = int(_state.get("assetSize") or 0)
            asset_sha = str(_state.get("sha256") or "")
    if not asset_url or not is_newer(version, current):
        _fail("в последнем релизе нет установщика для Windows")
        return status(current)
    # Прежние установщики в папке загрузок не копим: убираем их до скачивания.
    try:
        cleanup_downloads(Path(target_dir), current)
    except Exception as exc:  # noqa: BLE001 - уборка не должна мешать обновлению
        _log("Обновление: очистка папки загрузок не удалась: %s" % exc)
    with _lock:
        _state.update(
            {
                "stage": "downloading",
                "error": "",
                "downloaded": 0,
                "total": asset_size,
                "percent": 0.0,
            }
        )
        _worker = threading.Thread(
            target=_download_and_launch,
            args=(
                asset_url,
                asset_name,
                version,
                Path(target_dir),
                asset_sha,
                before_install,
                before_launch,
            ),
            name="garnyds-updater",
            daemon=True,
        )
        thread = _worker
    thread.start()
    return status(current)


# --------------------------------------------------------------------------- #
#  Загрузка и запуск установщика (фоновый поток)
# --------------------------------------------------------------------------- #
def _download(url: str, target: Path) -> None:
    request = urllib.request.Request(
        url, headers={"User-Agent": "%s updater" % APP_NAME}
    )
    temp = target.with_name(target.name + ".part")
    try:
        with urllib.request.urlopen(request, timeout=NETWORK_TIMEOUT) as response:
            try:
                total = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            with _lock:
                _state.update({"total": total, "downloaded": 0, "percent": 0.0})
            done = 0
            with temp.open("wb") as handle:
                while True:
                    chunk = response.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    percent = (done * 100.0 / total) if total else 0.0
                    with _lock:
                        _state.update(
                            {"downloaded": done, "percent": round(percent, 1)}
                        )
        temp.replace(target)
    except BaseException:
        # Обрыв сети, отмена или ошибка диска: недокачанный .part не оставляем.
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _sha256_file(path: Path) -> str:
    """SHA-256 файла: контрольная сумма скачанного установщика."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _launch(path: Path) -> None:
    """Запускает установщик отдельным процессом — он переживёт закрытие окна.

    ``/CLOSEAPPLICATIONS`` позволяет Inno Setup самому закрыть GarnyDS и
    освободить файлы, ``/RESTARTAPPLICATIONS`` — вернуть приложение после
    установки. Процесс отвязан от консоли и группы процессов, поэтому
    закрытие приложения не прерывает установку.
    """
    if os.name != "nt":
        raise RuntimeError("установка доступна только в Windows")
    if not path.is_file():
        raise RuntimeError("файл установщика не найден: %s" % path)
    subprocess.Popen(
        [str(path)] + SETUP_ARGS,
        close_fds=True,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
    )


def _download_and_launch(
    asset_url: str,
    asset_name: str,
    version: str,
    target_dir: Path,
    expected_sha: str,
    before_install: Optional[Callable[[], None]],
    before_launch: Optional[Callable[[], None]] = None,
) -> None:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", asset_name or "")
    if not name.lower().endswith(SETUP_SUFFIX):
        name = "%s-%s%s" % (APP_NAME, version or "new", SETUP_SUFFIX)
    target = target_dir / name
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _fail("нет доступа к папке загрузок: %s" % exc)
        return
    _log("Обновление: скачиваю %s" % asset_url)
    try:
        _download(asset_url, target)
    except Exception as exc:  # noqa: BLE001 - сеть, диск, антивирус
        _fail(str(exc) or exc.__class__.__name__)
        return
    if expected_sha:
        try:
            actual_sha = _sha256_file(target)
        except OSError as exc:
            _fail("не удалось прочитать скачанный файл: %s" % exc)
            return
        if actual_sha != str(expected_sha).strip().lower():
            try:
                target.unlink()
            except OSError:
                pass
            _fail("контрольная сумма установщика не совпала — файл удалён")
            return
        _log("Обновление: SHA-256 совпала (%s)" % actual_sha[:16])
    try:
        size = target.stat().st_size
    except OSError:
        size = 0
    with _lock:
        _state.update(
            {
                "stage": "ready",
                "percent": 100.0,
                "downloaded": size,
                "total": size or int(_state.get("total") or 0),
            }
        )
    _log("Обновление: файл готов (%s байт), запускаю установщик" % size)
    # Мьютекс одного экземпляра отдаём ДО старта установщика: с открытым
    # хендлом Inno Setup (AppMutex в installer.iss) показал бы окно «обнаружен
    # запущенный экземпляр GarnyDS» и ждал бы нажатия «Повторить».
    if before_launch is not None:
        try:
            before_launch()
        except Exception as exc:  # noqa: BLE001 - установку это не срывает
            _log("Обновление: подготовка к запуску установщика не удалась: %s" % exc)
    try:
        _launch(target)
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc) or exc.__class__.__name__)
        return
    # Установщик уже работает из своей временной копии: если Windows отдала
    # файл — убираем его сразу, иначе папку очистит старт новой версии.
    try:
        target.unlink(missing_ok=True)
        _log("Обновление: установщик удалён из папки загрузок")
    except OSError:
        pass
    with _lock:
        _state.update({"stage": "installing"})
    _log("Обновление: установщик запущен, закрываю приложение")
    if before_install is None:
        return
    # Небольшая пауза: интерфейс успевает получить ответ «установка пошла».
    time.sleep(0.3)
    try:
        before_install()
    except Exception as exc:  # noqa: BLE001 - окно уже могло закрыться
        _log("Обновление: приложение не закрылось: %s" % exc)
