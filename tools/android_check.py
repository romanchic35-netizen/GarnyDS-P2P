"""Статическая проверка смартфонной сборки GarnyDS (APK + мобильная оболочка).

Проверяет без запуска телефона и Gradle:
  * единую версию 4.5.4 / versionCode 4504 в main.py и android/app/build.gradle.kts;
  * обязательные элементы интерфейса гайда и кнопки «Игры без комнаты»;
  * что текст гайда понятен без техножаргона (нет IPv4/IPv6/STUN/UPnP/портов);
  * что мобильные ограничения включаются только классом body.shell-android;
  * что Android-проект содержит WebView-оболочку, Chaquopy и Python-мост;
  * что готовый APK в dist действительно содержит исходники Python и статику.

Запуск: python tools/android_check.py
"""

from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
ANDROID = ROOT / "android"
OUT = ROOT / "tools" / "android_check.txt"

MAIN_PY = APP / "main.py"
INDEX = APP / "static" / "index.html"
STYLES = APP / "static" / "styles.css"
APP_JS = APP / "static" / "app.js"

GRADLE_APP = ANDROID / "app" / "build.gradle.kts"
GRADLE_ROOT = ANDROID / "build.gradle.kts"
MANIFEST = ANDROID / "app" / "src" / "main" / "AndroidManifest.xml"
MAIN_ACTIVITY = ANDROID / "app" / "src" / "main" / "java" / "com" / "garnyds" / "app" / "MainActivity.kt"
GARNY_APP = ANDROID / "app" / "src" / "main" / "java" / "com" / "garnyds" / "app" / "GarnyApp.kt"
PY_BRIDGE = ANDROID / "app" / "src" / "main" / "python_shell" / "garnyds_android.py"
STRINGS = ANDROID / "app" / "src" / "main" / "res" / "values" / "strings.xml"
BUILD_SCRIPT = ROOT / "tools" / "build_android.ps1"
SETUP_SCRIPT = ROOT / "tools" / "android_setup.ps1"

EXPECTED_VERSION = "4.5.5"
EXPECTED_CODE = 4505
DIST_APK = ROOT / "dist" / f"GarnyDS-{EXPECTED_VERSION}-android.apk"

# Слова, которых не должно быть в объяснении для обычного пользователя.
GUIDE_FORBIDDEN = (
    "IPv4",
    "IPv6",
    "STUN",
    "UPnP",
    "роутер",
    "брандмауэр",
    "WireGuard",
    "WebRTC",
    "VPN",
    "порт",
    "прокси",
)

lines: list[str] = []
failed = 0


def report(message: str, ok: bool = True) -> None:
    global failed
    mark = "OK  " if ok else "FAIL"
    lines.append(f"{mark} {message}")
    print(f"{mark} {message}")
    if not ok:
        failed += 1


def read(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def nested_comment_problem(text: str) -> str | None:
    """Ищет открытие вложенного блочного комментария.

    В Kotlin (в том числе в .kts) комментарии ``/* */`` вкладываются друг в
    друга. Если внутри комментария встретить последовательность "слэш-звёздочка",
    она откроет вложенный комментарий, а единственное закрытие оставит внешний
    открытым: остаток скрипта молча перестаёт выполняться. Именно так задачи
    syncPythonSources/syncStaticAssets однажды исчезли из сборки.
    """
    i = 0
    size = len(text)
    depth = 0
    while i < size:
        pair = text[i : i + 2]
        if depth == 0:
            if pair == "//":
                newline = text.find("\n", i)
                i = size if newline < 0 else newline + 1
                continue
            if text[i] == '"':
                # Внутри строкового литерала слэши ничего не открывают:
                # "META-INF/*.kotlin_module" не должен считаться комментарием.
                i += 1
                while i < size and text[i] != '"':
                    i += 2 if text[i] == "\\" else 1
                i += 1
                continue
            if pair == "/*":
                depth = 1
                i += 2
                continue
            i += 1
            continue
        if pair == "/*":
            return text[max(0, i - 40) : i + 20].replace("\n", " ")
        if pair == "*/":
            depth = 0
            i += 2
            continue
        i += 1
    return None


def guide_text(html: str) -> str:
    """Текст модального окна гайда без разметки (для проверки формулировок)."""
    start = html.find('id="guide-modal"')
    if start < 0:
        return ""
    end = html.find("guide-actions", start)
    if end < 0:
        end = len(html)
    chunk = html[start:end]
    chunk = re.sub(r"<script.*?</script>", " ", chunk, flags=re.S)
    chunk = re.sub(r"<[^>]+>", " ", chunk)
    chunk = re.sub(r"&[a-z]+;", " ", chunk)
    return re.sub(r"\s+", " ", chunk).strip()


def mobile_guide_text(js: str) -> str:
    """Текст мобильного гайда (MOBILE_GUIDE_HTML в app.js) без разметки."""
    start = js.find("const MOBILE_GUIDE_HTML = [")
    if start < 0:
        return ""
    end = js.find("].join(", start)
    if end < 0:
        end = len(js)
    chunk = js[start:end]
    chunk = re.sub(r"<[^>]+>", " ", chunk)
    chunk = chunk.replace("'", " ").replace(",", " ")
    return re.sub(r"\s+", " ", chunk).strip()

# ------------------------------- версия ----------------------------------- #
def check_versions() -> None:
    src = read(MAIN_PY)
    report(
        f"main.py: APP_VERSION = {EXPECTED_VERSION}",
        f'APP_VERSION = "{EXPECTED_VERSION}"' in src,
    )
    gradle = read(GRADLE_APP)
    report(
        f"build.gradle.kts: versionName {EXPECTED_VERSION}",
        f'versionName = "{EXPECTED_VERSION}"' in gradle,
    )
    report(
        f"build.gradle.kts: versionCode {EXPECTED_CODE}",
        f"versionCode = {EXPECTED_CODE}" in gradle,
    )
    script = read(BUILD_SCRIPT)
    report(
        "build_android.ps1: имя APK из APP_VERSION",
        "APP_VERSION" in script
        and "GarnyDS-{0}-android.apk" in script
        and "app\\main.py" in script,
    )


# ------------------------------ интерфейс ---------------------------------- #
def check_ui() -> None:
    html = read(INDEX)
    for element_id in (
        "guide-btn",
        "guide-modal",
        "guide-close-x",
        "guide-close-btn",
        "guide-start-btn",
    ):
        report(f'index.html: id="{element_id}"', f'id="{element_id}"' in html)
    report(
        "index.html: блок «Игры без комнаты»",
        "home-quick" in html and "Игры без комнаты" in html,
    )
    report(
        "index.html: кнопка и окно обновления",
        'id="update-btn"' in html
        and 'id="update-modal"' in html
        and 'id="update-install-btn"' in html,
    )

    js = read(APP_JS)
    text = mobile_guide_text(js)
    report("гайд: текст найден", len(text) > 200)
    found = [word for word in GUIDE_FORBIDDEN if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text)]
    report(f"гайд: без техножаргона (найдено: {', '.join(found) or 'нет'})", not found)
    report(
        "гайд: шаги объяснены простыми словами",
        "Создайте комнату" in text and "код" in text.lower(),
    )

    report("app.js: состояние androidShell", "androidShell: false" in js)
    report("app.js: распознаёт оболочку APK", "function isAndroidShell" in js)
    report(
        "app.js: мобильные ограничения",
        "function applyMobileShellRestrictions" in js
        and 'classList.toggle("shell-android", state.androidShell)' in js,
    )
    report("app.js: гайд скрыт у гостя по ссылке", "ui.guideBtn.hidden = state.guestView" in js)
    report(
        "app.js: кнопка звука различает динамик, «у уха» и наушники",
        'classList.toggle("is-speaker", value === "speaker")' in js
        and 'classList.toggle("is-earpiece", value === "earpiece")' in js
        and 'classList.toggle("is-headset", value === "headset")' in js
        and 'const shown = state.audioRoute === "headset" ? "headset" : state.audioRouteWanted;' in js,
    )
    report(
        "index.html: у кнопки звука есть значок наушников",
        'symbol id="i-headset"' in html and 'class="icon icon-headset"' in html,
    )
    report(
        "app.js: смена камеры удержанием кнопки",
        "async function switchCameraFacing" in js
        and "function bindCameraHold" in js
        and 'video.facingMode = { ideal: state.cameraFacing }' in js
        and "    switchCameraFacing," in js,
    )
    report(
        "app.js: короткий тап камеры не конфликтует с удержанием",
        "const HOLD_MS = 570;" in js and "suppressClick" in js,
    )
    report(
        "app.js: каталог игр раскрыт на телефоне",
        'picker.setAttribute("open", "")' in js,
    )

    css = read(STYLES)
    report("styles.css: правила body.shell-android", "body.shell-android {" in css)
    report("styles.css: на телефоне скрыт LAN", "body.shell-android #lan-modal" in css)
    # Кнопки «Игры без комнаты» и «Кинозал» на главном экране видны всегда:
    # раньше весь блок .home-quick был display:none и показывался только в
    # смартфонной оболочке, поэтому в приложении для Windows кнопок не было.
    quick_rule = re.search(r"\.home-quick\s*\{([^}]*)\}", css)
    quick_body = quick_rule.group(1) if quick_rule else ""
    report(
        "styles.css: блок .home-quick виден без смартфонной оболочки",
        bool(quick_rule)
        and "display: grid" in quick_body
        and "display: none" not in quick_body,
    )
    report(
        "styles.css: .home-quick скрыт только гостю по ссылке",
        "body.is-guest-view .home-quick" in css,
    )
    report(
        "index.html: подпись «(Esc)» в обёртке games-esc",
        '<span class="games-esc">(Esc)</span>' in html,
    )
    report(
        "styles.css: «(Esc)» скрыт на телефоне",
        re.search(r"\.games-esc\s*\{[^}]*display:\s*none", css) is not None,
    )
    report(
        "styles.css: отступы игрового зала под safe-area",
        "max(env(safe-area-inset-top, 0px), 34px)" in css
        and "calc(100dvh - 42px)" in css,
    )
    report(
        "styles.css: каталог игр — горизонтальная лента",
        "scroll-snap-type: x proximity" in css
        and "scroll-snap-align: start" in css
        and "width: 124px" in css,
    )
    report(
        "styles.css: в шапке зала скрыт заголовок выбора игры",
        re.search(r"\.games-picker > \.games-picker-summary\s*\{[^}]*display:\s*none", css)
        is not None,
    )


    report(
        "app.js: схема wss выбирается по адресу комнаты",
        "function wsSecureFor" in js
        and 'const scheme = useTls ? "wss" : "ws";' in js
        and "error.wsFallback = Boolean(fallback);" in js,
    )
    report(
        "app.js: запасная попытка ws, если у хоста нет TLS",
        "return attemptSignaling(target, password, false);" in js,
    )
    activity = read(MAIN_ACTIVITY)
    report(
        "MainActivity.kt: сертификат комнаты принимается (wss к ПК)",
        "override fun onReceivedSslError(" in activity
        and "handler?.proceed()" in activity,
    )
    report(
        "app.js: схема файлов своего сервера (в APK — http)",
        "function ownFileScheme" in js
        and 'return state.androidShell ? "http" : "https";' in js,
    )
    report(
        "app.js: порт комнаты в APK берётся из адреса страницы",
        "function ownRoomPort" in js
        and "if (!state.androidShell) {" in js
        and "Number(window.location && window.location.port) || 0" in js,
    )
    report(
        "app.js: объявление файла несёт схему владельца",
        js.count("scheme: ownFileScheme(),") >= 2,
    )
    report(
        "app.js: файл уходит в комнату и без отдельного раздатчика",
        "if (!Number(state.sharePort) && !ownRoomPort()) {" in js,
    )
    report(
        "app.js: сохранение файла через мост приложения",
        "function androidShellBridge" in js
        and "window.GarnyShell" in js
        and "bridge.saveFile(" in js
        and "function localFileContentUrl" in js,
    )


# ---------------------------- android-проект -------------------------------- #
def check_project() -> None:
    for path in (
        ANDROID / "settings.gradle.kts",
        GRADLE_ROOT,
        GRADLE_APP,
        MANIFEST,
        MAIN_ACTIVITY,
        GARNY_APP,
        PY_BRIDGE,
        STRINGS,
        BUILD_SCRIPT,
        SETUP_SCRIPT,
    ):
        report(f"есть {path.relative_to(ROOT).as_posix()}", path.is_file())

    root_gradle = read(GRADLE_ROOT)
    report(
        "root build.gradle.kts: Chaquopy 17.2.0",
        'id("com.chaquo.python") version "17.2.0"' in root_gradle,
    )
    gradle = read(GRADLE_APP)
    report("build.gradle.kts: minSdk 24", "minSdk = 24" in gradle)
    report(
        "build.gradle.kts: ABI arm64-v8a и x86_64",
        '"arm64-v8a"' in gradle and '"x86_64"' in gradle,
    )
    report(
        "build.gradle.kts: python srcDirs",
        "srcDirs(" in gradle and "generated/python" in gradle,
    )
    report(
        "build.gradle.kts: pip-зависимости сервера",
        all(name in gradle for name in ("fastapi==", "pydantic==", "uvicorn==", "wsproto==")),
    )
    report(
        "build.gradle.kts: копирование app/*.py, пакета cinema_aggregator и статики",
        "syncPythonSources" in gradle
        and "syncStaticAssets" in gradle
        and 'include("*.py")' in gradle
        and 'include("cinema_aggregator/**/*.py")' in gradle,
    )
    report(
        "пакет cinema_aggregator: есть __init__.py",
        (APP / "cinema_aggregator" / "__init__.py").is_file(),
    )
    report(
        "пакет cinema_aggregator.providers: есть __init__.py",
        (APP / "cinema_aggregator" / "providers" / "__init__.py").is_file(),
    )
    report(
        "build.gradle.kts: копирование подключено к задачам упаковки",
        "syncConsumers" in gradle and "tasks.configureEach" in gradle,
    )
    nested = nested_comment_problem(gradle)
    report(
        "build.gradle.kts: нет вложенных комментариев"
        + (f" (найдено: {nested})" if nested else ""),
        nested is None,
    )

    manifest = read(MANIFEST)
    report(
        "AndroidManifest: INTERNET, камера, микрофон",
        all(
            permission in manifest
            for permission in (
                "android.permission.INTERNET",
                "android.permission.CAMERA",
                "android.permission.RECORD_AUDIO",
            )
        ),
    )
    report(
        "AndroidManifest: MainActivity — launcher",
        "com.garnyds.app.MainActivity" in manifest
        and "android.intent.category.LAUNCHER" in manifest,
    )

    activity = read(MAIN_ACTIVITY)
    report(
        "MainActivity: WebView открывает shell=android",
        "?shell=android" in activity and "loadUrl" in activity,
    )
    report(
        "MainActivity: камера и микрофон для страницы",
        "onPermissionRequest" in activity and "request.grant" in activity,
    )
    report(
        "MainActivity: выбор файла из памяти телефона",
        "onShowFileChooser" in activity and "ACTION_GET_CONTENT" in activity,
    )
    report(
        "MainActivity: кнопка «назад» листает историю",
        "onBackPressed" in activity and "canGoBack" in activity,
    )
    report("MainActivity: разрешения запрашиваются", "requestPermissions" in activity)
    report(
        "MainActivity: мост GarnyShell для сохранения файлов",
        'addJavascriptInterface(ShellBridge(), "GarnyShell")' in activity
        and "@JavascriptInterface" in activity
        and "fun saveFile(" in activity,
    )
    report(
        "MainActivity: файл из комнаты сохраняется в «Загрузки»",
        "DownloadManager.Request(" in activity
        and "Environment.DIRECTORY_DOWNLOADS" in activity
        and "VISIBILITY_VISIBLE_NOTIFY_COMPLETED" in activity,
    )
    report(
        "MainActivity: мост принимает только локальные /api/files/ и /api/chat/images/",
        'startsWith("/api/files/")' in activity
        and 'startsWith("/api/chat/images/")' in activity
        and '"127.0.0.1"' in activity
        and "private fun isLocalFileUrl" in activity,
    )
    report(
        "MainActivity: гарнитура для звонка без медиа-профиля Bluetooth",
        "TYPE_BLUETOOTH_A2DP" not in activity
        and "availableCommunicationDevices" in activity
        and "private fun callOutputDevices(" in activity
        and "private fun isHeadsetType(" in activity,
    )
    report(
        "MainActivity: гарнитура важнее кнопки, иначе — выбранный динамик",
        "private fun plannedRoute(" in activity
        and "return if (preferMainSpeaker) ROUTE_SPEAKER else ROUTE_EARPIECE" in activity,
    )
    report(
        "MainActivity: кнопка звука пишет маршрут в журнал",
        "кнопка звука: основной динамик=" in activity,
    )
    report(
        "AndroidManifest: запись в «Загрузки» только до Android 10",
        'android:name="android.permission.WRITE_EXTERNAL_STORAGE"' in manifest
        and 'android:maxSdkVersion="28"' in manifest,
    )

    app_class = read(GARNY_APP)
    report(
        "GarnyApp: запуск Python через Chaquopy",
        "Python.start(AndroidPlatform(this))" in app_class,
    )
    report(
        "GarnyApp: распаковка статики во внутреннюю память",
        "extractStatic" in app_class and 'File(filesDir, "static")' in app_class,
    )

    bridge = read(PY_BRIDGE)
    report(
        "garnyds_android.py: флаг Android и каталоги",
        all(
            marker in bridge
            for marker in ("GARNYDS_ANDROID", "GARNYDS_DATA_DIR", "GARNYDS_STATIC_DIR")
        ),
    )
    report(
        "garnyds_android.py: поднимает run_server_only",
        "run_server_only" in bridge and "wait_for_server" in bridge,
    )


# ------------------------------- main.py ----------------------------------- #
def check_backend() -> None:
    src = read(MAIN_PY)
    report("main.py: флаг IS_ANDROID", 'IS_ANDROID = os.environ.get("GARNYDS_ANDROID"' in src)
    report(
        "main.py: статика через GARNYDS_STATIC_DIR",
        'os.environ.get("GARNYDS_STATIC_DIR"' in src,
    )
    report(
        "main.py: единственный экземпляр отключён на Android",
        re.search(r"if IS_ANDROID:\s*\n\s*#[^\n]*\n\s*#[^\n]*\n\s*return True", src) is not None,
    )
    report(
        "main.py: без TLS на Android",
        "if IS_ANDROID:" in src and "return None" in src.split("def ensure_certificates")[1][:1500],
    )
    report(
        "main.py: wsproto на Android, sansio на компьютере",
        src.count('"ws": "wsproto" if IS_ANDROID else "websockets-sansio"') >= 3,
    )
    report(
        "main.py: /api/network отдаёт платформу и мобильную оболочку",
        '"mobileShell"' in src and '"platform"' in src,
    )


# --------------------------------- APK ------------------------------------- #
def check_apk() -> None:
    """Проверяет готовый APK: если Python-исходники не попали в сборку, игра
    на телефоне запустится с пустым app.imy и сразу упадёт."""
    if not DIST_APK.is_file():
        report(f"APK: {DIST_APK.relative_to(ROOT).as_posix()} ещё не собран (пропущено)")
        return
    size_mb = round(DIST_APK.stat().st_size / (1024 * 1024), 1)
    report(f"APK: {DIST_APK.relative_to(ROOT).as_posix()} ({size_mb} МБ)")
    try:
        with zipfile.ZipFile(DIST_APK) as apk:
            names = set(apk.namelist())
            report(
                "APK: python-интерпретатор arm64-v8a",
                "lib/arm64-v8a/libpython3.12.so" in names,
            )
            report("APK: статика в assets/static", "assets/static/index.html" in names)
            # CSS и JS правят чаще всего: сверяем байты, иначе в APK уедет
            # устаревший интерфейс (gradle копирует снимок на момент сборки).
            for asset, source in (
                ("assets/static/styles.css", STYLES),
                ("assets/static/app.js", APP_JS),
                ("assets/static/index.html", INDEX),
            ):
                if asset not in names:
                    report(f"APK: {asset} в сборке", False)
                    continue
                report(
                    f"APK: {asset} совпадает с исходником",
                    apk.read(asset) == source.read_bytes(),
                )
            report(
                "APK: архив новее правок интерфейса",
                DIST_APK.stat().st_mtime >= max(
                    STYLES.stat().st_mtime,
                    APP_JS.stat().st_mtime,
                    INDEX.stat().st_mtime,
                ),
            )
            if "assets/chaquopy/app.imy" not in names:
                report("APK: исходники Python (assets/chaquopy/app.imy)", False)
                return
            packed = apk.read("assets/chaquopy/app.imy")
            report(
                f"APK: app.imy не пустой ({len(packed)} байт)",
                len(packed) > 10_000,
            )
            try:
                with zipfile.ZipFile(io.BytesIO(packed)) as imy:
                    paths = {name.replace("\\", "/") for name in imy.namelist()}
                    modules = {Path(name).name for name in imy.namelist()}
            except zipfile.BadZipFile:
                report("APK: app.imy — корректный архив Python", False)
                return
            report(
                "APK: в app.imy есть main и games",
                {"main.pyc", "games.pyc"} <= modules,
            )
            report(
                "APK: в app.imy есть оболочка APK",
                "garnyds_android.pyc" in modules,
            )
            # Пакет каталога лежит подкаталогами: без него на смартфоне
            # «Кинозал» отвечал «No module named 'cinema_aggregator'».
            catalog_packed = {
                name
                for name in (
                    "cinema_aggregator/__init__.pyc",
                    "cinema_aggregator/net.pyc",
                    "cinema_aggregator/service.pyc",
                    "cinema_aggregator/providers/__init__.pyc",
                )
            }
            report(
                "APK: в app.imy есть пакет cinema_aggregator",
                catalog_packed <= paths,
            )
    except OSError as exc:  # noqa: BLE001
        report(f"APK: не читается ({exc})", False)


# --------------------------------- итог ------------------------------------ #
def main() -> int:
    # Консоль Windows часто работает в кодовой странице 866: без этого русский
    # текст в выводе превращается в мусор (в файл android_check.txt всё пишется
    # в UTF-8 независимо от консоли).
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    report(f"=== Проверка смартфонной сборки GarnyDS {EXPECTED_VERSION} ===")
    check_versions()
    check_ui()
    check_project()
    check_backend()
    check_apk()
    lines.append("")
    lines.append("итог: OK" if failed == 0 else f"итог: ошибок {failed}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[-1])
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

