"""Проверка автообновления GarnyDS (очистка папки скачанных обновлений).

Что проверяется:

* статика: в ``app/updater.py`` есть ``cleanup_downloads`` и ``_keeps_installer``,
  в ``app/main.py`` — ``UPDATES_DIR_NAME``, ``cleanup_update_leftovers`` и его
  запуск из ``lifespan`` при старте программы;
* ``cleanup_downloads`` удаляет старые установщики, ``*.part`` и подпапки,
  оставляет только установщик новее установленной версии, не падает на занятом
  файле (его держит установщик) и не создаёт несуществующую папку;
* ``cleanup_update_leftovers`` в ``main.py``: папка ``updates`` очищается при
  старте, занятый файл даёт повтор попытки, отсутствующая папка не создаётся;
* ``_download`` удаляет недокачанный ``*.part`` при обрыве загрузки;
* статика интерфейса: окно «Доступно новое обновление» всплывает само
  (``maybeAutoShowUpdate``), «Отложить» помнит версию в ``localStorage``
  (``garnyds.update.deferred``), автопоказ ждёт звонка и закрытых окон,
  гость его не получает, а в ``index.html`` есть заголовок и кнопки
  «Скачать» / «Отложить». Живой сценарий — ``tools/update_prompt_ui_check.py``.

Запуск: python tools/updater_check.py
Отчёт: tools/updater_report.txt
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402
import updater  # noqa: E402

OUT = ROOT / "tools" / "updater_report.txt"
REPORT: List[str] = []
FAILED = 0
CURRENT = str(app_main.APP_VERSION)


def _next_version(value: str) -> str:
    """Версия «новее текущей»: тест не должен устаревать при выпуске релиза."""
    parts = list(updater.version_tuple(value)[:3])
    parts[2] += 1
    return "%d.%d.%d" % (parts[0], parts[1], parts[2])


FUTURE_SETUP = "GarnyDS-%s-setup.exe" % _next_version(CURRENT)


def report(text: str, ok: Optional[bool] = None) -> bool:
    global FAILED
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + text
    REPORT.append(line)
    print(line, flush=True)
    if ok is False:
        FAILED += 1
    return bool(ok)


# ------------------------------- статика ---------------------------------- #
def static_checks() -> None:
    updater_src = (ROOT / "app" / "updater.py").read_text(encoding="utf-8")
    main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    report(
        "updater.py: очистка папки загрузок объявлена",
        "def cleanup_downloads(" in updater_src
        and "def _keeps_installer(" in updater_src
        and "import shutil" in updater_src,
    )
    report(
        "updater.py: установщик новее текущей версии сохраняется",
        "is_newer(version, current)" in updater_src
        and "if not name.lower().endswith(SETUP_SUFFIX):" in updater_src,
    )
    report(
        "updater.py: перед новой загрузкой старые установщики удаляются",
        "cleanup_downloads(Path(target_dir), current)" in updater_src,
    )
    report(
        "updater.py: недокачанный .part удаляется при обрыве",
        'temp = target.with_name(target.name + ".part")' in updater_src
        and "except BaseException:" in updater_src
        and "temp.unlink(missing_ok=True)" in updater_src,
    )
    report(
        "main.py: папка загрузок объявлена константой",
        'UPDATES_DIR_NAME = "updates"' in main_src
        and "return data_dir() / UPDATES_DIR_NAME" in main_src,
    )
    report(
        "main.py: очистка папки загрузок вызывается при старте",
        "def cleanup_update_leftovers(" in main_src
        and "updater.cleanup_downloads(folder, APP_VERSION)" in main_src
        and 'name="GarnyDS-Updates"' in main_src,
    )
    report(
        "main.py: очистка запускается в lifespan рядом с временными загрузками",
        main_src.find("target=cleanup_uploads") != -1
        and main_src.find("target=cleanup_update_leftovers")
        > main_src.find("target=cleanup_uploads"),
    )
    report(
        "мьютекс отдаётся до запуска установщика (before_launch)",
        "before_launch: Optional[Callable[[], None]] = None" in updater_src
        and "before_launch()" in updater_src
        and "def release_single_instance(" in main_src
        and main_src.count("release_single_instance") >= 2,
    )
    js_src = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    html_src = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    report(
        "app.js: окно «Доступно новое обновление» всплывает само при запуске",
        "function maybeAutoShowUpdate(" in js_src
        and "maybeAutoShowUpdate(info);" in js_src
        and "state.updateAutoShown = true;" in js_src
        and "showUpdateModal();" in js_src,
    )
    report(
        "app.js: «Отложить» помнит версию до следующей (localStorage)",
        'const UPDATE_DEFER_KEY = "garnyds.update.deferred"' in js_src
        and "function deferUpdate(" in js_src
        and "deferUpdate(info.latest);" in js_src
        and "latest === updateDeferredVersion()" in js_src,
    )
    report(
        "app.js: автопоказ не мешает звонку, кинозалу и открытым окнам",
        "function updatePromptBlocked(" in js_src
        and "if (state.inCall) {" in js_src
        and '.querySelectorAll(".guide-modal.is-visible")' in js_src
        and "state.cinemaOpen || state.cinemaSolo" in js_src,
    )
    report(
        "app.js: браузерный гость автопоказ не получает",
        "state.guestView || state.updateAutoShown" in js_src,
    )
    report(
        "index.html: заголовок и кнопки «Скачать» / «Отложить»",
        '<h3 id="update-title">Доступно новое обновление</h3>' in html_src
        and 'id="update-close-btn" class="btn ghost" type="button">Отложить<' in html_src
        and 'id="update-install-btn" class="btn primary" type="button">Скачать<' in html_src,
    )


# ------------------------------ динамика ---------------------------------- #
def make_files(folder: Path) -> None:
    """Раскладка «после установки»: старые установщики, .part и подпапка."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "GarnyDS-4.2.0-setup.exe").write_bytes(b"old")
    (folder / "GarnyDS-4.3.3-setup.exe").write_bytes(b"older")
    (folder / (FUTURE_SETUP + ".part")).write_bytes(b"part")
    (folder / FUTURE_SETUP).write_bytes(b"future")
    sub = folder / "tmp"
    sub.mkdir()
    (sub / "chunk.bin").write_bytes(b"x")


def cleanup_checks() -> None:
    with tempfile.TemporaryDirectory(prefix="garnyds-upd-") as raw:
        base = Path(raw)

        missing = base / "nope"
        report(
            "отсутствующая папка: 0 и не создаётся",
            updater.cleanup_downloads(missing, CURRENT) == 0 and not missing.exists(),
        )

        folder = base / "updates"
        make_files(folder)
        left = updater.cleanup_downloads(folder, CURRENT)
        names = sorted(item.name for item in folder.iterdir())
        report(
            "старые установщики, .part и подпапка удалены",
            not (folder / "GarnyDS-4.2.0-setup.exe").exists()
            and not (folder / "GarnyDS-4.3.3-setup.exe").exists()
            and not (folder / (FUTURE_SETUP + ".part")).exists()
            and not (folder / "tmp").exists(),
        )
        report(
            "установщик новее текущей версии остался: %s" % (", ".join(names) or "-"),
            left == 1 and names == [FUTURE_SETUP],
        )

        # Занятый файл (его держит установщик) — не ошибка, а «остался».
        busy = folder / "GarnyDS-4.2.0-setup.exe"
        busy.write_bytes(b"busy")
        handle = open(busy, "rb")
        try:
            left = updater.cleanup_downloads(folder, CURRENT)
        finally:
            handle.close()
        report(
            "занятый файл не роняет очистку (осталось файлов: %d)" % left,
            left == 2 and busy.exists(),
        )
        left = updater.cleanup_downloads(folder, CURRENT)
        report(
            "после освобождения файла папка очищается полностью",
            left == 1 and not busy.exists(),
        )

        # Во время активной загрузки папку не трогаем.
        with updater._lock:  # noqa: SLF001 - проверка внутреннего состояния
            saved_stage = str(updater._state.get("stage") or "")
            updater._state["stage"] = "downloading"
        try:
            keep = folder / "GarnyDS-4.2.0-setup.exe"
            keep.write_bytes(b"downloading")
            left = updater.cleanup_downloads(folder, CURRENT)
            report(
                "во время загрузки папка не очищается",
                left == 0 and keep.exists(),
            )
        finally:
            with updater._lock:  # noqa: SLF001
                updater._state["stage"] = saved_stage
        updater.cleanup_downloads(folder, CURRENT)


def part_cleanup_check() -> None:
    """Обрыв загрузки: недокачанный .part не остаётся на диске."""
    with tempfile.TemporaryDirectory(prefix="garnyds-part-") as raw:
        folder = Path(raw)
        target = folder / FUTURE_SETUP

        class _BrokenResponse:
            headers: Dict[str, str] = {"Content-Length": "1000"}

            def __enter__(self) -> "_BrokenResponse":
                return self

            def __exit__(self, *_exc: Any) -> bool:
                return False

            def read(self, _size: int = -1) -> bytes:
                raise OSError("обрыв сети")

        original = updater.urllib.request.urlopen
        updater.urllib.request.urlopen = (  # type: ignore[assignment]
            lambda *a, **k: _BrokenResponse()
        )
        raised = False
        try:
            try:
                updater._download(  # noqa: SLF001 - проверка внутренней функции
                    "http://example.invalid/setup.exe", target
                )
            except OSError:
                raised = True
        finally:
            updater.urllib.request.urlopen = original  # type: ignore[assignment]
        part = target.with_name(target.name + ".part")
        report(
            "обрыв загрузки: .part удалён, файл не создан",
            raised and not part.exists() and not target.exists(),
        )


def main_leftovers_check() -> None:
    """Очистка при старте: папка updates чистится вызовом из main.py."""
    saved_env = os.environ.get("GARNYDS_DATA_DIR")
    with tempfile.TemporaryDirectory(prefix="garnyds-upd-main-") as raw:
        base = Path(raw)
        os.environ["GARNYDS_DATA_DIR"] = str(base)
        try:
            folder = base / app_main.UPDATES_DIR_NAME
            report(
                "main.py: несуществующая папка updates не создаётся",
                app_main.cleanup_update_leftovers(attempts=1, delay=0) == 0
                and not folder.exists(),
            )
            make_files(folder)
            left = app_main.cleanup_update_leftovers(attempts=1, delay=0)
            report(
                "main.py: старт очищает обновления (осталось: %d)" % left,
                left == 1 and (folder / FUTURE_SETUP).exists(),
            )
            busy = folder / "GarnyDS-4.2.0-setup.exe"
            busy.write_bytes(b"busy")
            handle = open(busy, "rb")
            try:
                left = app_main.cleanup_update_leftovers(attempts=2, delay=0.05)
            finally:
                handle.close()
            report(
                "main.py: занятый установщик — повтор попытки, без падения",
                left == 2 and busy.exists(),
            )
            left = app_main.cleanup_update_leftovers(attempts=1, delay=0)
            report(
                "main.py: следующая попытка убирает освободившийся файл",
                left == 1 and not busy.exists(),
            )
        finally:
            if saved_env is None:
                os.environ.pop("GARNYDS_DATA_DIR", None)
            else:
                os.environ["GARNYDS_DATA_DIR"] = saved_env


def before_launch_check() -> None:
    """Порядок обновления: отдать мьютекс → запустить установщик → закрыться."""
    calls: List[str] = []
    with tempfile.TemporaryDirectory(prefix="garnyds-launch-") as raw:
        folder = Path(raw)
        original_download = updater._download  # noqa: SLF001
        original_launch = updater._launch  # noqa: SLF001

        def fake_download(url: str, target: Path) -> None:
            target.write_bytes(b"setup")

        def fake_launch(path: Path) -> None:
            calls.append("launch")

        updater._download = fake_download  # type: ignore[assignment]
        updater._launch = fake_launch  # type: ignore[assignment]
        try:
            with updater._lock:  # noqa: SLF001
                saved_stage = str(updater._state.get("stage") or "")
                updater._state["stage"] = "downloading"
            try:
                updater._download_and_launch(  # noqa: SLF001
                    "http://example.invalid/setup.exe",
                    "GarnyDS-9.9.9-setup.exe",
                    "9.9.9",
                    folder,
                    "",
                    lambda: calls.append("exit"),
                    lambda: calls.append("prepare"),
                )
            finally:
                with updater._lock:  # noqa: SLF001
                    updater._state["stage"] = saved_stage
        finally:
            updater._download = original_download  # type: ignore[assignment]
            updater._launch = original_launch  # type: ignore[assignment]
    report(
        "мьютекс отдаётся до запуска установщика: %s" % " -> ".join(calls),
        calls == ["prepare", "launch", "exit"],
    )
    report(
        "main.py: release_single_instance без мьютекса возвращает False",
        app_main.release_single_instance() is False,
    )


# ---------------------------------- итог ---------------------------------- #
def main() -> int:
    report("=== Проверка обновлений GarnyDS (версия %s) ===" % CURRENT)
    try:
        static_checks()
        cleanup_checks()
        part_cleanup_check()
        main_leftovers_check()
        before_launch_check()
    except Exception as exc:  # noqa: BLE001
        report("проверка прервана ошибкой: %s" % exc, False)
        traceback.print_exc()
    finally:
        summary = "все проверки пройдены" if not FAILED else "ошибок: %d" % FAILED
        report("=== ИТОГ: %s ===" % summary, FAILED == 0)
        try:
            OUT.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
        except OSError:
            pass
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
