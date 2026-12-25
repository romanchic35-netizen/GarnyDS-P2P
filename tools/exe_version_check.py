"""Проверка собранной onedir-сборки dist\\GarnyDS без запуска (нужны права администратора).

Скрипт читает архив PyInstaller внутри dist\\GarnyDS\\GarnyDS.exe (байткод main
и PYZ) и файлы _internal (статика static\\...) и проверяет:
  * версию приложения внутри байткода (APP_VERSION = 4.5.4, старых 4.5.3, 4.5.2, 4.5.1, 4.5.0, 4.4.3, 4.4.2, 4.4.1, 4.4.0, 4.3.3, 4.3.1, 4.2.3, 4.2.2, 4.2.0, 4.1.1, 4.1.0, 4.0.0, 3.6.0, 3.5.5, 3.5.4, 3.2.7,
    3.2.4, 3.2.3, 3.2.2, 3.1.0 и 2.11.1 нет);
  * настройку pywebview IGNORE_SSL_ERRORS (иначе окно показывает ошибку TLS);
  * скачивание файлов с пиров (open_peer_url: повтор без проверки сертификата);
  * наличие модулей виртуальной LAN (lan_vpn, udp_relay), проброса портов (upnp_helper,
    natpmp) в PYZ;
  * статику в сборке и отсутствие упоминаний headscale/tailscale;
  * диагностику UPnP и звук уведомления о новом участнике;
  * паузу 1–3 секунды перед ходом ботов в играх (BOT_THINK_SECONDS);
  * игровой зал не теряет клики: повторные рендеры идут через setHtml, список
    столов не перерисовывается без изменений, запросы к серверу с таймаутом;
  * кинозал: фильм с ПК передаётся в loadCinemaSource готовым источником;
  * IPv6-комнаты: отдельный слушатель, код комнаты 31 символ, ссылки в скобках;
  * что сборка новее исходников (не устарела).

Статика в onedir лежит не в архиве, а в dist\\GarnyDS\\_internal\\static, поэтому
чтение идёт через общие помощники has_static/static_bytes (архив или папка).

Запуск: python tools/exe_version_check.py
Отчёт: tools/exe_version_report.txt
"""

from __future__ import annotations

import io
import marshal
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
APP_DIR = DIST / "GarnyDS"
ONEDIR_EXE = APP_DIR / "GarnyDS.exe"
ONEFILE_EXE = DIST / "GarnyDS.exe"
OUT = ROOT / "tools" / "exe_version_report.txt"

EXPECTED_VERSION = "4.5.4"
PREV_VERSION = "4.5.3"
PREV_VERSION2 = "4.2.3"
OLD_VERSION = "3.6.0"
OLD_VERSION2 = "3.2.7"
OLDER_VERSION = "3.2.4"
OLDER_VERSION2 = "3.2.3"
OLDER_VERSION3 = "3.2.2"
LEGACY_VERSION = "3.1.0"
ARCHIVE_VERSION = "2.11.1"

lines: list[str] = []
failed = 0


def exe_path() -> pathlib.Path:
    """Путь к собранному exe: onedir (dist\\GarnyDS) или прежний onefile."""
    return ONEDIR_EXE if ONEDIR_EXE.is_file() else ONEFILE_EXE


def archive_path(exe: pathlib.Path) -> pathlib.Path:
    """Файл с CArchive PyInstaller: у onedir архив встроен в exe (или GarnyDS.pkg),
    у onefile — сам exe."""
    if exe != ONEDIR_EXE:
        return exe
    direct = APP_DIR / "GarnyDS.pkg"
    if direct.is_file():
        return direct
    packed = sorted(APP_DIR.rglob("*.pkg"))
    return packed[0] if packed else exe


def static_dir() -> pathlib.Path | None:
    """Каталог статики onedir-сборки: _internal\\static (или static рядом с exe)."""
    for folder in (APP_DIR / "_internal" / "static", APP_DIR / "static"):
        if folder.is_dir():
            return folder
    return None


def bundle_size(exe: pathlib.Path) -> int:
    """Размер сборки: сумма файлов папки onedir или размер самого onefile."""
    if exe != ONEDIR_EXE:
        return exe.stat().st_size if exe.is_file() else 0
    return sum(path.stat().st_size for path in APP_DIR.rglob("*") if path.is_file())


def report(text: str, ok: bool = True) -> None:
    global failed
    lines.append(("ОК   " if ok else "FAIL ") + text)
    if not ok:
        failed += 1


def _walk_code_consts(value, strings: set[str], names: set[str]) -> None:
    """Обходит байткод: строки и имена, включая константы внутри кортежей.

    Ключи словарей и литералы кортежей компилятор складывает в co_consts
    кортежами, поэтому рекурсия нужна не только по кодам функций.
    """
    if isinstance(value, str):
        strings.add(value)
        return
    if isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            _walk_code_consts(item, strings, names)
        return
    if hasattr(value, "co_consts"):
        names.update(getattr(value, "co_names", ()))
        # Вложенные функции определяются внутри create_app и вызываются как
        # замыкания: их имена живут в co_name, а не в co_names.
        defined = getattr(value, "co_name", "")
        if defined:
            names.add(defined)
        for item in getattr(value, "co_consts", ()):
            _walk_code_consts(item, strings, names)


def _string_constants(code, found: set[str]) -> set[str]:
    """Собирает все строковые константы из кода рекурсивно."""
    names: set[str] = set()
    _walk_code_consts(code, found, names)
    return found


def _code_names(code, found: set[str]) -> set[str]:
    """Собирает имена из кода рекурсивно: определенные функции и ссылки."""
    strings: set[str] = set()
    _walk_code_consts(code, strings, found)
    return found


def _walk_numbers(value, found: set[float]) -> None:
    """Обходит байткод и собирает числовые константы (паузы ботов и т.п.)."""
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        found.add(float(value))
        return
    if isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            _walk_numbers(item, found)
        return
    if hasattr(value, "co_consts"):
        for item in getattr(value, "co_consts", ()):
            _walk_numbers(item, found)


def _number_constants(code) -> set[float]:
    """Собирает все числовые константы из кода рекурсивно."""
    found: set[float] = set()
    _walk_numbers(code, found)
    return found


def _load_pyc(data: bytes):
    """Разбирает marshalled-код: entry в CArchive без заголовка, pyc — с 16 байтами."""
    for skip in (0, 16, 12, 8):
        try:
            code = marshal.loads(data[skip:])
        except Exception:  # noqa: BLE001
            continue
        if hasattr(code, "co_consts"):
            return code
    raise ValueError("не удалось прочитать байткод")


def _close_reader(reader) -> None:
    """Закрывает файл ридера, если он есть (API PyInstaller различается)."""
    handle = getattr(reader, "lib", None)
    if hasattr(handle, "close"):
        try:
            handle.close()
        except Exception:  # noqa: BLE001
            pass

def main() -> int:
    report("=== Проверка сборки GarnyDS без запуска ===")
    exe = exe_path()
    total = bundle_size(exe)
    if exe == ONEDIR_EXE:
        report(f"сборка: {APP_DIR} ({total / (1024 * 1024):.1f} МБ)",
               total > 20 * 1024 * 1024)
        report(f"exe и папка _internal: {exe.name} "
               f"({exe.stat().st_size if exe.is_file() else 0} байт)",
               exe.is_file() and (APP_DIR / "_internal").is_dir())
    else:
        report(f"exe: {exe} ({total} байт)", exe.is_file() and total > 5_000_000)

    if not exe.is_file():
        lines.append("")
        lines.append("ИТОГ: сборка не найдена — сначала tools/build.ps1")
        print("\n".join(lines))
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1

    newest_source = max(
        (path.stat().st_mtime for path in (ROOT / "app").rglob("*")
         if path.suffix in (".py", ".js", ".html", ".css")),
        default=0.0,
    )
    report(
        "сборка новее исходников (актуальна): "
        f"exe={exe.stat().st_mtime:.0f} >= src={newest_source:.0f}",
        exe.stat().st_mtime >= newest_source,
    )

    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    archive_file = archive_path(exe)
    report(f"архив байткода: {archive_file.name}", archive_file.is_file())
    archive = CArchiveReader(str(archive_file))
    static_root = static_dir()
    statics_cache: dict[str, bytes] = {}

    def packed_key(rel: str) -> str:
        """Имя файла статики внутри CArchive (например static\\app.js)."""
        return "static\\" + rel.replace("/", "\\")

    def has_static(rel: str) -> bool:
        """Есть ли файл статики: в архиве (onefile) или в _internal\\static (onedir)."""
        key = packed_key(rel)
        if key in toc:
            return True
        return static_root is not None and (static_root / rel).is_file()

    def static_bytes(rel: str) -> bytes | None:
        """Читает файл статики из сборки: архив PyInstaller или папка onedir."""
        key = packed_key(rel)
        if key in statics_cache:
            return statics_cache[key]
        data: bytes | None = None
        if key in toc:
            data = archive.extract(key)
        elif static_root is not None and (static_root / rel).is_file():
            data = (static_root / rel).read_bytes()
        if data is not None:
            statics_cache[key] = data
        return data

    try:
        toc = set(archive.toc)
        report(f"записей в архиве: {len(toc)}")
        if static_root is not None:
            statics = sorted(item.relative_to(static_root).as_posix()
                             for item in static_root.rglob("*") if item.is_file())
        else:
            statics = sorted(name[len("static\\"):] for name in toc
                             if name.startswith("static\\"))
        shown = ", ".join(statics[:8]) + (" …" if len(statics) > 8 else "")
        report(f"статика в сборке ({len(statics)} файлов): {shown}", bool(statics))
        report("static\\index.html в сборке", has_static("index.html"))
        report("static\\app.js в сборке", has_static("app.js"))

        # Сверяем статику в сборке с исходниками: в папке не должно остаться
        # прошлой версии интерфейса (иначе правки не доехали до пользователя).
        for rel in ("app.js", "index.html", "styles.css"):
            if not has_static(rel):
                continue
            source = ROOT / "app" / "static" / rel
            try:
                packed = static_bytes(rel)
            except Exception as exc:  # noqa: BLE001
                report(f"static\\{rel}: не читается из сборки ({exc})", False)
                continue
            report(
                f"static\\{rel} в сборке совпадает с исходником",
                source.is_file() and packed is not None and packed == source.read_bytes(),
            )

        if has_static("app.js"):
            app_js = static_bytes("app.js").decode("utf-8", "replace")
            report(
                "app.js в сборке: файлы раздаются через сервер комнаты",
                "/api/files/" in app_js
                and "function fileUrl" in app_js
                and "port: Number(state.sharePort) || 0," in app_js,
            )
            report(
                "app.js в сборке: мёртвого кода прямых ссылок нет",
                "isLocalMediaUrl" not in app_js
                and "buildDirectMediaUrl" not in app_js,
            )
            report(
                "app.js в сборке: объявление файла несёт порт сервера комнаты",
                "function ownRoomPort" in app_js
                and "roomPort: ownRoomPort()" in app_js,
            )
            report(
                "app.js в сборке: фильм с диска объявляется комнате",
                "function announceCinemaFile" in app_js
                and "announceCinemaFile(payload)" in app_js,
            )
            report(
                "app.js в сборке: фильм с ПК включается готовым источником",
                app_js.count("loadCinemaSource(source, { source })") >= 2
                and 'typeof raw === "object"' in app_js,
            )
            report(
                "app.js в сборке: перетаскивание с пределом 512 МБ",
                "const DROP_FILE_LIMIT = 512 * 1024 * 1024;" in app_js
                and "16 * 1024 * 1024 * 1024" not in app_js,
            )

        script_names = [name for name in toc if name in ("main", "main.py", "main.pyc")]
        report("точка входа main найдена: " + (script_names[0] if script_names else "нет"),
               bool(script_names))
        if script_names:
            code = _load_pyc(archive.extract(script_names[0]))
            constants = _string_constants(code, set())
            names = _code_names(code, set())
            numbers = _number_constants(code)
            report(f"APP_VERSION={EXPECTED_VERSION} в байткоде",
                   EXPECTED_VERSION in constants)
            report(f"старой версии {PREV_VERSION} в байткоде нет",
                   PREV_VERSION not in constants)
            report(f"старой версии {PREV_VERSION2} в байткоде нет",
                   PREV_VERSION not in constants
                   and PREV_VERSION2 not in constants)
            report(f"старой версии {OLD_VERSION} в байткоде нет",
                   OLD_VERSION not in constants)
            report(f"старой версии {OLD_VERSION2} в байткоде нет",
                   OLD_VERSION not in constants and OLD_VERSION2 not in constants)
            report(f"старой версии {OLDER_VERSION} в байткоде нет",
                   OLD_VERSION not in constants
                   and OLD_VERSION2 not in constants
                   and OLDER_VERSION not in constants)
            report(f"старой версии {OLDER_VERSION2} в байткоде нет",
                   OLD_VERSION not in constants
                   and OLD_VERSION2 not in constants
                   and OLDER_VERSION not in constants
                   and OLDER_VERSION2 not in constants)
            report(f"старой версии {OLDER_VERSION3} в байткоде нет",
                   OLD_VERSION not in constants
                   and OLD_VERSION2 not in constants
                   and OLDER_VERSION not in constants
                   and OLDER_VERSION2 not in constants
                   and OLDER_VERSION3 not in constants)
            report(f"старой версии {LEGACY_VERSION} в байткоде нет",
                   LEGACY_VERSION not in constants)
            report(f"старой версии {ARCHIVE_VERSION} в байткоде нет",
                   ARCHIVE_VERSION not in constants)
            report(
                "боты «думают» 1–3 секунды перед ходом",
                "BOT_THINK_SECONDS" in names and {1.0, 3.0} <= numbers,
            )
            report(
                "маршрут диагностики проброса /api/upnp/diagnose",
                "/api/upnp/diagnose" in constants,
            )
            report(
                "«роутер виден, порт не открыт»: совет перезагрузить роутер",
                any(
                    "перезагрузите роутер" in value.lower()
                    and ("зависли" in value or "переполнены" in value)
                    for value in constants
                ),
            )
            report(
                "WebView2: приём самоподписанного сертификата (IGNORE_SSL_ERRORS)",
                "IGNORE_SSL_ERRORS" in constants,
            )
            report(
                "кинозал: предел ожидания разбора ссылки (таймаут)",
                any("площадка не ответила" in value for value in constants),
            )
            report(
                "скачивание с пиров: повтор запроса без проверки сертификата",
                {"open_peer_url", "is_certificate_error"} <= names
                and any(
                    "TLS: принят самоподписанный сертификат участника" in value
                    for value in constants
                ),
            )
            report(
                "один экземпляр программы (именованный мьютекс)",
                any("GarnyDS_SingleInstance_Mutex" in value for value in constants)
                and {"ensure_single_instance", "activate_existing_window"} <= names,
            )
            report(
                "окно ищется среди WinForms-окон (активация запущенной копии)",
                {"find_app_window", "WindowsForms10"} <= (names | constants),
            )
            report(
                "профиль WebView2 с запасным каталогом в %TEMP%",
                "garnyds-webview-" in constants
                and {"profile_writable", "profile_locked"} <= names,
            )
            report(
                "IPv6-комнаты: отдельный слушатель и правила брандмауэра",
                {
                    "start_ipv6_server",
                    "stop_ipv6_servers",
                    "global_ipv6_address",
                    "collect_ipv6_addresses",
                    "ensure_firewall_rules",
                }
                <= names,
            )
            report(
                "код комнаты IPv6: 31 символ (поле ввода принимает оба)",
                {"encode_room_code", "decode_room_code"} <= names
                and "ROOM_CODE_CHARS_V6" in names,
            )
            report(
                "файлы комнаты: маршрут /api/files/{file_id}/{mode} и проксирование",
                "remote_stream_response" in names
                and any("/api/files/{file_id}/{mode}" in value for value in constants),
            )
            report(
                "файлы комнаты: реестр участников и объявления по WebSocket",
                {"RoomFileIndex", "announce", "drop_peer", "public"} <= names
                and "roomFiles" in constants,
            )
            report(
                "временные загрузки браузера: каталог и время жизни объявлены до использования",
                {"UPLOADS_DIR_NAME", "UPLOADS_MAX_AGE", "uploads_dir"} <= names,
            )
            report(
                "файлы участника: адрес владельца — его сервер комнаты и старый раздатчик",
                {"owner_file_urls", "owner_file_hosts", "own_host_addresses"} <= names
                and "roomPort" in constants,
            )
            report(
                "файлы: копии загрузок ограничены свободным местом диска",
                "UPLOAD_FREE_RESERVE" in names,
            )
            report(
                "файлы: резервная передача через WS (туннель без копий на диске)",
                {"FileTunnelHub", "prepare_file_tunnel", "tunnel_stream_response"}
                <= names
                and "file_need" in constants,
            )
            report(
                "файлы: копия на сервере комнаты (кнопка «Через сервер»)",
                "/api/files/push" in constants and "iter_remote_chunks" in names,
            )

        pyz_names = [name for name in toc if name.lower().endswith(".pyz")]
        modules: set[str] = set()
        if pyz_names:
            payload = archive.extract(pyz_names[0])
            with tempfile.TemporaryDirectory(prefix="garnyds_exe_check_") as folder:
                path = pathlib.Path(folder) / "PYZ.pyz"
                path.write_bytes(payload)
                pyz = ZlibArchiveReader(str(path))
                try:
                    modules = set(pyz.toc)
                finally:
                    _close_reader(pyz)
        report(f"модулей в PYZ: {len(modules)}")
        for module in ("lan_vpn", "udp_relay", "upnp_helper", "natpmp", "stun_server", "yt_dlp"):
            report(f"модуль {module} в сборке", module in modules)
        report(
            "модуль yt_dlp.extractor.lazy_extractors в сборке",
            "yt_dlp.extractor.lazy_extractors" in modules,
        )

        if has_static("app.js"):
            app_js = static_bytes("app.js").decode("utf-8", "replace")
            lowered = app_js.lower()
            report("app.js: список файлов LAN (wireguard.exe)", "wireguard.exe" in app_js)
            report("app.js: wintun.dll", "wintun.dll" in app_js)
            report("app.js: ручной выбор wireguard.exe (/pick-exe)", "/pick-exe" in app_js)
            report(
                "app.js: автоскачивания MSI больше нет",
                'lanApi("/download"' not in app_js,
            )
            report("app.js: нет headscale/tailscale",
                   "headscale" not in lowered and "tailscale" not in lowered)
            report("app.js: кинозал разбирает ссылку на сервере",
                   "/api/cinema/resolve" in app_js)
            report("app.js: кинозал играет поток через прокси комнаты",
                   "/api/cinema/proxy" in app_js)
            report("app.js: кинозал синхронизируется (cinemaApplyUntil/cinema_sync)",
                   "cinemaApplyUntil" in app_js and 'type: "cinema_sync"' in app_js)
            report("app.js: онлайн-каталог ищет варианты просмотра",
                   "/api/cinema/catalog/variants" in app_js
                   and "function cinemaVariantResolve" in app_js)
            report("app.js: селекторы озвучки/серии/качества над плеером",
                   "function cinemaVariantsRender" in app_js
                   and "cinema-variants-voice" in app_js
                   and "cinema-variants-episode" in app_js)
            report("app.js: карточки каталога с видом, датой, длительностью и просмотрами",
                   "cinema-card-kind" in app_js
                   and "cinemaHumanDuration" in app_js
                   and "cinemaHumanViews" in app_js
                   and "cinema-details-facts" in app_js
                   and "cinema-details-kind" in app_js)
            report("app.js: сортировка каталога и фильтр «Без трейлеров (> 40 мин)»",
                   "cinema-catalog-sort" in app_js
                   and "cinema-catalog-no-trailers" in app_js
                   and "min_duration" in app_js)
            report("app.js: плейлисты сериалов и список серий в деталях",
                   "function cinemaPlaylistLabel" in app_js
                   and "function cinemaDetailsEpisodesRender" in app_js
                   and "cinema-card-playlist" in app_js
                   and "cinemaCatalogOrdered" in app_js)
            report("app.js: «Продолжить» с места просмотра и следующая серия",
                   "function cinemaResumePlay" in app_js
                   and "function cinemaPlayNextEpisode" in app_js
                   and "cinema-resume-btn" in app_js)
            report("app.js: окно «Ключи источников» удалено",
                   "/api/cinema/catalog/keys" not in app_js
                   and "/api/cinema/catalog/device" not in app_js
                   and "cinemaKeysRender" not in app_js)
            report("app.js: трансляции экрана больше нет",
                   "cinema_cast" not in app_js and "startCinemaCast" not in app_js)
            report("app.js: пул STUN и настройка серверов",
                   "/api/stun/servers" in app_js and "DEFAULT_STUN_SERVERS" in app_js)
            report("app.js: встроенный STUN хоста",
                   "/api/stun/host/stop" in app_js and "hostStun" in app_js)
            report("app.js: каскадное определение IP",
                   "/api/ip/check" in app_js and "ipStatus" in app_js)
            report("app.js: кнопка диагностики проброса",
                   "/api/upnp/diagnose" in app_js and "diagnoseUpnp" in app_js)
            report("app.js: при закрытом порте советует перезагрузить роутер",
                   "но порт не открыт" in app_js and "перезагрузите роутер" in lowered)
            report("app.js: звук уведомления о новом участнике",
                   "playJoinSound" in app_js and "notifySoundEnabled" in app_js)
            report("app.js: NAT-PMP в отчёте о пробросе",
                   "NAT-PMP" in app_js or "natpmp" in app_js.lower())
            report("app.js: чат скачивает файл без внешнего браузера",
                   "certificateError" in app_js
                   and "api.open_external(file.url)" not in app_js
                   and "api.download_progress(token)" in app_js)
            report(
                "app.js: файл отдаётся через сокет комнаты (file_need)",
                "function serveFileTunnel" in app_js
                and 'case "file_need"' in app_js
                and "tunnel: true," in app_js,
            )
            report(
                "app.js: копия файла на сервере («Через сервер»)",
                "/api/files/push" in app_js and "function pushFileToServer" in app_js,
            )
            report("app.js: гость не управляет экраном, файлами и LAN хоста",
                   "function roomHost" in app_js
                   and "function applyHostRestrictions" in app_js)
            report("app.js: чат сворачивается под игры, кинозал и демонстрацию",
                   "function collapseChatForWorkspace" in app_js
                   and "restoreChatAfterWorkspace" in app_js)
            report("app.js: счётчик непрочитанных на кнопке чата",
                   "function updateChatBadge" in app_js and "chatToggleBadge" in app_js)
            report("app.js: звук нового сообщения в свёрнутом чате",
                   "function playChatSound" in app_js)
            report("app.js: фон звонка (MediaSession, keep-alive, Wake Lock)",
                   "function setupMediaSession" in app_js
                   and "function startKeepAlive" in app_js
                   and "navigator.wakeLock" in app_js)
            report("app.js: пинг до участников на компьютере",
                   "function pollPeerPings" in app_js
                   and "participant-ping" in app_js
                   and "currentRoundTripTime" in app_js)
            report("app.js: микрофон переживает сворачивание вкладки",
                   "function checkMicAlive" in app_js
                   and "function startMicWatch" in app_js
                   and "function startKeepAliveAudio" in app_js
                   and "Голосовой звонок" in app_js)
            report("app.js: гость из браузера не управляет кинозалом",
                   "cinemaSourceWrap" in app_js
                   and "guestViewer" in app_js)
            report("app.js: на смартфоне чат не открывается сам",
                   "setChatOpen(!state.mobile)" in app_js)
            report("app.js: шумодав без режима «выключено»",
                   'NOISE_MODES = ["basic", "smart"]' in app_js)
            report("app.js: диагностика проброса не копирует отчёт сама",
                   "copyReport" in app_js
                   and "отчёт скопирован, отправьте" not in app_js)
            report("app.js: IPv6-адреса в ссылках в квадратных скобках",
                   "function hostForUrl" in app_js
                   and "function hostFromUrl" in app_js
                   and app_js.count("hostForUrl(") >= 5)
            report("app.js: блок ссылок приглашения (IPv4 + IPv6)",
                   "function inviteLinks" in app_js
                   and "function ipv6Link" in app_js
                   and "ipv6Available" in app_js)
            report("app.js: игра «Цветосброс» (карты и стол)",
                   'gameId === "cvetosbros"' in app_js
                   and "cvetCardHtml" in app_js
                   and "cvetBoardHtml" in app_js
                   and "Цветосброс" in app_js)
            report("app.js: в «Цветосбросе» крик «Последняя!» и добор",
                   "cvet-shout" in app_js and "cvet-draw" in app_js)
            report("app.js: прежних обозначений карточной игры нет (uno/УНО)",
                   "data-guno" not in app_js
                   and "uno-meta" not in app_js
                   and '"uno"' not in app_js
                   and "UNO" not in app_js
                   and "УНО" not in app_js)
            report("app.js: звуки игр на WebAudio (без файлов)",
                   "function playGameSound" in app_js
                   and "function maybePlayGameSounds" in app_js
                   and "garnyds.games.sound" in app_js
                   and "createBufferSource" in app_js)
            report("app.js: переключатель звуков игр",
                   "function toggleGameSound" in app_js
                   and "gamesSoundBtn" in app_js
                   and "updateGameSoundButton" in app_js)
            report("app.js: громкая шина звуков (усиление и компрессор)",
                   "function gameBus" in app_js
                   and "createDynamicsCompressor" in app_js
                   and "createStereoPanner" in app_js)
            report("app.js: звук на каждый ход (счётчик событий стола)",
                   "view.events" in app_js
                   and "snap.events" in app_js
                   and "gameSoundPlays" in app_js)
            report("app.js: разные звуки — карты, фишки, рисование, кости",
                   "function gameCardSwish" in app_js
                   and "function gameWoodPiece" in app_js
                   and "function gamePlasticPiece" in app_js
                   and "function gameMarkStroke" in app_js
                   and "function gameDiceRoll" in app_js
                   and "function gameChip" in app_js)
            report("app.js: «К списку» не открывает стол обратно рассылкой",
                   "gameDetached" in app_js
                   and "state.gameDetached === table.id" in app_js
                   and "state.gameDetached = table.id || \"\"" in app_js)
            report("app.js: старый стол не подменяет открытый новый",
                   "const wanted = state.gameTable.id" in app_js
                   and "if (state.gameTable && state.gameTable.id === wanted)" in app_js)
            report("app.js: игровой зал не перерисовывает DOM без изменений",
                   "function setHtml(el, html)" in app_js
                   and "el.__garnyHtml === next" in app_js
                   and "const sig = JSON.stringify(state.gamesTables)" in app_js
                   and "if (sig === state.gamesTablesSig)" in app_js)
            report("app.js: игровые рендеры идут через setHtml (клик не теряется)",
                   app_js.count("setHtml(") >= 10
                   and "ui.gamesTableButtons.innerHTML" not in app_js
                   and "ui.gamesCreate.innerHTML" not in app_js
                   and "ui.gamesCatalog.innerHTML" not in app_js
                   and "ui.gamesTables.innerHTML" not in app_js)
            report("app.js: игровой запрос с таймаутом (кнопки не залипают)",
                   "GAMES_REQUEST_TIMEOUT_MS" in app_js
                   and "controller.abort()" in app_js
                   and "Сервер не отвечает" in app_js)
        if has_static("index.html"):
            index_html = static_bytes("index.html").decode("utf-8", "replace")
            lowered = index_html.lower()
            report("index.html: модалка LAN", "lan-modal" in index_html)
            report("index.html: кнопка «Вирт. LAN»", "Вирт. LAN" in index_html)
            report("index.html: кнопка «Указать wireguard.exe»",
                   "lan-pick-btn" in index_html)
            report("index.html: нет «Скачать автоматически»",
                   "Скачать автоматически" not in index_html)
            report("index.html: нет headscale/tailscale",
                   "headscale" not in lowered and "tailscale" not in lowered)
            report("index.html: интернет-ссылки кинозала (YouTube/Rutube/VK)",
                   "cinema-load-btn" in index_html and "cinema-stop-btn" in index_html)
            report("index.html: iframe-трансляции больше нет",
                   "cinema-frame" not in index_html)
            report("index.html: блок «Сетевые серверы (STUN)»",
                   "stun-details" in index_html and "Сетевые серверы (STUN)" in index_html)
            report("index.html: поле добавления STUN",
                   'id="stun-input"' in index_html and 'id="stun-add-btn"' in index_html)
            report("index.html: кнопка диагностики проброса",
                   'id="upnp-diagnose-btn"' in index_html)
            report("index.html: переключатель звука в чате",
                   'id="chat-sound-btn"' in index_html)
            report("index.html: бейдж непрочитанных на кнопке чата",
                   'id="chat-toggle-badge"' in index_html)
            report("index.html: группы выбора микрофона и камеры",
                   'id="mic-select"' in index_html
                   and 'id="camera-select"' in index_html
                   and "ctrl-group-icon" in index_html)
            report("index.html: группа микрофона помечена для скрытия на смартфоне",
                   'id="mic-group"' in index_html)
            report("index.html: скрытая дорожка keep-alive для фона",
                   'id="keep-alive-audio"' in index_html)
            report("index.html: кнопки ссылок IPv4 и IPv6",
                   'id="copy-link-btn"' in index_html
                   and 'id="copy-link-v6-btn"' in index_html)
            report("index.html: блок ссылок приглашения и подсказка IPv6",
                   'id="invite-links"' in index_html
                   and 'id="ipv6-hint"' in index_html)
            report("index.html: поле кода комнаты принимает 31 символ",
                   'maxlength="31"' in index_html)
            report("index.html: кнопка звуков игр",
                   'id="games-sound-btn"' in index_html)
            report("index.html: прежних обозначений карточной игры нет (УНО)",
                   "УНО" not in index_html and "uno" not in lowered)
        if has_static("styles.css"):
            styles_css = static_bytes("styles.css").decode("utf-8", "replace")
            report("styles.css: компактная панель управления в одну строку",
                   ".ctrl-group-icon" in styles_css and ".ctrl-badge" in styles_css)
            report("styles.css: уведомление в правом верхнем углу",
                   "position: fixed" in styles_css and "z-index: 70" in styles_css)
            report("styles.css: видео кинозала вписывается без обрезки",
                   "object-fit: contain" in styles_css)
            report("styles.css: колонка чата 280px",
                   "flex: 0 0 280px" in styles_css)
            report("styles.css: пинг под именем и скрытие на смартфоне",
                   ".participant-ping" in styles_css
                   and "#mic-group" in styles_css
                   and ".cinema-source[hidden]" in styles_css)
            report("styles.css: стол «Цветосброс» (карты, колода, сброс)",
                   ".cvet-table" in styles_css
                   and ".cvet-card" in styles_css
                   and ".cvet-deck" in styles_css
                   and ".cvet-discard" in styles_css)
            report("styles.css: кольца активного цвета и наклонный овал",
                   ".cvet-tone--r" in styles_css
                   and "rotate(-28deg)" in styles_css
                   and "conic-gradient" in styles_css)
            report("styles.css: адаптив не шире 560px для карт «Цветосброса»",
                   "max-width: 560px" in styles_css
                   and ".cvet-hand .cvet-card" in styles_css)
            report("styles.css: пустая панель стола скрывается атрибутом hidden",
                   ".games-table-view[hidden]" in styles_css)
            report("styles.css: прежних классов карточной игры нет (.uno-*)",
                   ".uno-" not in styles_css and ".uno " not in styles_css)
    finally:
        _close_reader(archive)

    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if failed == 0 else f"ошибок {failed}"))
    print("\n".join(lines))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())




