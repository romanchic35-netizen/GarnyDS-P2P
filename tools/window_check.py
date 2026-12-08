"""Проверка окна GarnyDS: минимальный размер, адаптив главного меню, один экземпляр.

Запускает приложение из исходников (python app/main.py --debug), подключается к
WebView2 по CDP и проверяет:
  * окно уменьшается (resizable) и не сжимается ниже 540x620;
  * на узкой ширине карточки «Создать комнату» и «Подключиться к комнате»
    выстраиваются в одну колонку, поля ввода и кнопки не вылезают за границы
    карточек, главный экран прокручивается по вертикали;
  * второй запуск программы завершается сразу и не открывает второе окно
    (защита именованным мьютексом), первый экземпляр продолжает работать.

Запуск: python tools/window_check.py
Отчёт: tools/window_check_report.txt
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import e2e_call as e2e  # noqa: E402

REPORT = ROOT / "tools" / "window_check_report.txt"
DEBUG_PORT = int(os.environ.get("GARNYDS_CHECK_DEBUG_PORT", "9333"))
MIN_WIDTH = 540
MIN_HEIGHT = 620
# Ширина уже 820px: должен включиться одноколоночный режим главного меню.
NARROW_WIDTH = 520
NARROW_HEIGHT = 700

lines: list[str] = []
failures: list[str] = []

LAYOUT_JS = """(() => {
  const cards = document.querySelector('.cards');
  const grid = cards ? getComputedStyle(cards).gridTemplateColumns : '';
  const items = Array.from(document.querySelectorAll('.cards > .card'));
  const rects = items.map((el) => el.getBoundingClientRect());
  const stacked = rects.length >= 2
    && rects[1].top >= rects[0].bottom - 2
    && Math.abs(rects[0].left - rects[1].left) < 2;
  const home = document.querySelector('.home-wrap');
  const homeStyle = home ? getComputedStyle(home) : null;
  const overflowFields = [];
  for (const card of items) {
    const box = card.getBoundingClientRect();
    for (const el of card.querySelectorAll('input, select, button')) {
      if (el.type === 'hidden') {
        continue;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) {
        continue;
      }
      if (rect.right > box.right + 1 || rect.left < box.left - 1) {
        overflowFields.push(
          (el.id || el.tagName.toLowerCase()) + ': ' + Math.round(rect.left) + '-' + Math.round(rect.right)
            + ' вне ' + Math.round(box.left) + '-' + Math.round(box.right)
        );
      }
    }
  }
  return JSON.stringify({
    grid: grid,
    stacked: stacked,
    cards: items.length,
    overflowX: document.documentElement.scrollWidth - window.innerWidth,
    overflowFields: overflowFields,
    overflowY: homeStyle ? homeStyle.overflowY : '',
    scrollable: home ? home.scrollHeight > home.clientHeight : false,
    viewport: [window.innerWidth, window.innerHeight],
    dpr: window.devicePixelRatio || 1,
  });
})()"""


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = f" — {detail}" if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(f"{name}{suffix}")
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else f"провалов {len(failures)}"))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def targets() -> list:
    """Список CDP-таргетов WebView2."""
    url = "http://127.0.0.1:%s/json/list" % DEBUG_PORT
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return [item for item in data if isinstance(item, dict)]


def wait_page(timeout: float = 45.0):
    """Ждёт появления страницы окна приложения в CDP."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in targets():
            url = str(item.get("url") or "")
            if "127.0.0.1:" in url and item.get("webSocketDebuggerUrl"):
                return item
        time.sleep(0.5)
    return None


def _taskkill(arguments: list, creationflags: int) -> None:
    subprocess.run(
        ["taskkill"] + arguments,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def kill_tree(process: subprocess.Popen) -> None:
    """Закрывает окно приложения штатно (снимает UPnP), затем гасит процесс."""
    flags = e2e.app_main.CREATE_NO_WINDOW
    _taskkill(["/PID", str(process.pid)], flags)
    deadline = time.time() + 20
    while time.time() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.5)
    _taskkill(["/F", "/T", "/PID", str(process.pid)], flags)


async def window_bounds(page, target_id: str) -> dict:
    """Текущие границы окна и идентификатор окна из CDP."""
    info = await page.send("Browser.getWindowForTarget", targetId=target_id)
    return info or {}


class MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ("ptReserved", wintypes.POINT),
        ("ptMaxSize", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("ptMinTrackSize", wintypes.POINT),
        ("ptMaxTrackSize", wintypes.POINT),
    ]


def find_app_window_hwnd(pid: int = 0, title_part: str = "GarnyDS", timeout: float = 10.0) -> int:
    """Главное окно приложения: WinForms-окно pywebview, а не окно Edge."""
    user32 = ctypes.windll.user32
    user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    deadline = time.time() + timeout
    while True:
        found: list = []

        def _visit(hwnd, _lparam):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
            if pid and owner.value != pid:
                return True
            if not user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                return True
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(ctypes.c_void_p(hwnd), cls, 256)
            if not cls.value.startswith("WindowsForms10"):
                return True
            length = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, length + 1)
            if title_part.lower() in buf.value.lower():
                found.append(int(hwnd))
                return False
            return True

        callback = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(_visit)
        user32.EnumWindows(callback, None)
        if found:
            return found[0]
        if time.time() >= deadline:
            return 0
        time.sleep(0.25)


def min_track_size(pid: int = 0, timeout: float = 10.0) -> tuple:
    """Минимальный размер окна по WM_GETMINMAXINFO (ограничение перетаскивания).

    Browser.setWindowBounds меняет размер в обход WM_GETMINMAXINFO, поэтому
    min_size из pywebview проверяется напрямую через окно Windows.
    """
    user32 = ctypes.windll.user32
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    hwnd = find_app_window_hwnd(pid=pid, timeout=timeout)
    if not hwnd:
        return (0, 0)
    info = MINMAXINFO()
    user32.SendMessageW(
        ctypes.c_void_p(hwnd), 0x0024, None, ctypes.byref(info)  # WM_GETMINMAXINFO
    )
    return (int(info.ptMinTrackSize.x), int(info.ptMinTrackSize.y))


async def run() -> int:
    env = dict(os.environ)
    env["GARNYDS_DEBUG_PORT"] = str(DEBUG_PORT)
    report("запуск: python app/main.py --debug (CDP %s)" % DEBUG_PORT)
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "app" / "main.py"), "--debug"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        target = wait_page()
        if target is None:
            check("окно появляется в CDP", False, "нет страницы за 45 с")
            return 1
        target_id = str(target.get("id") or "")
        report("страница окна: %s" % target.get("url"))
        page = await e2e.open_page_url(str(target["webSocketDebuggerUrl"]))
        try:
            ready = await page.wait_ready(timeout=40)
            check("интерфейс загрузился", ready)
            if not ready:
                return 1

            info = await window_bounds(page, target_id)
            window_id = int(info.get("windowId") or 0)
            bounds = info.get("bounds") or {}
            report(
                "окно: %sx%s (состояние %s)"
                % (bounds.get("width"), bounds.get("height"), bounds.get("windowState"))
            )

            dpr = float(await page.eval("window.devicePixelRatio || 1") or 1)
            min_width = int(round(MIN_WIDTH * dpr))
            min_height = int(round(MIN_HEIGHT * dpr))
            baseline_targets = len(targets())
            report("CDP-страниц до второго запуска: %s" % baseline_targets)

            await page.send(
                "Browser.setWindowBounds",
                windowId=window_id,
                bounds={"width": 900, "height": 760, "windowState": "normal"},
            )
            await asyncio.sleep(0.8)
            shrunk = (await window_bounds(page, target_id)).get("bounds") or {}
            check(
                "окно уменьшается (resizable)",
                int(shrunk.get("width") or 0) < int(bounds.get("width") or 0)
                and int(shrunk.get("height") or 0) < int(bounds.get("height") or 0),
                "%sx%s" % (shrunk.get("width"), shrunk.get("height")),
            )

            await page.send(
                "Browser.setWindowBounds",
                windowId=window_id,
                bounds={"width": 320, "height": 360, "windowState": "normal"},
            )
            await asyncio.sleep(1.0)
            track_width, track_height = min_track_size(pid=process.pid)
            check(
                "минимальный размер окна не ниже %sx%s" % (MIN_WIDTH, MIN_HEIGHT),
                track_width >= min_width - 2 and track_height >= min_height - 2,
                "WM_GETMINMAXINFO: %sx%s (ожидалось не меньше %sx%s)"
                % (track_width, track_height, min_width, min_height),
            )

            await page.send(
                "Browser.setWindowBounds",
                windowId=window_id,
                bounds={"width": 1200, "height": 820, "windowState": "normal"},
            )
            await asyncio.sleep(0.6)

            await page.send(
                "Emulation.setDeviceMetricsOverride",
                width=NARROW_WIDTH,
                height=NARROW_HEIGHT,
                deviceScaleFactor=0,
                mobile=False,
            )
            try:
                await asyncio.sleep(0.6)
                layout = json.loads(await page.eval(LAYOUT_JS))
            finally:
                await page.send("Emulation.clearDeviceMetricsOverride")

            report(
                "узкая ширина %sx%s: колонки %s, карточек %s, overflow-y %s"
                % (
                    NARROW_WIDTH,
                    NARROW_HEIGHT,
                    layout.get("grid"),
                    layout.get("cards"),
                    layout.get("overflowY"),
                )
            )
            check(
                "карточки главного меню в одну колонку",
                bool(layout.get("stacked")),
                "колонки: %s" % layout.get("grid"),
            )
            check(
                "нет горизонтального переполнения",
                int(layout.get("overflowX") or 0) <= 1,
                "переполнение %s px" % layout.get("overflowX"),
            )
            check(
                "поля и кнопки не выходят за границы карточек",
                not layout.get("overflowFields"),
                "; ".join(layout.get("overflowFields") or [])[:300],
            )
            check(
                "главный экран прокручивается по вертикали",
                str(layout.get("overflowY")) in ("auto", "scroll"),
                "overflow-y: %s" % layout.get("overflowY"),
            )
        finally:
            await page.close()

        # Второй экземпляр: должен активировать открытое окно и сразу выйти.
        started = time.time()
        try:
            duplicate = subprocess.run(
                [sys.executable, str(ROOT / "app" / "main.py")],
                cwd=str(ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
            )
            duplicate_code = duplicate.returncode
        except subprocess.TimeoutExpired:
            duplicate_code = -1
        elapsed = time.time() - started
        check(
            "второй экземпляр завершается сам",
            duplicate_code == 0,
            "код %s за %.1f с" % (duplicate_code, elapsed),
        )
        check("первый экземпляр продолжает работать", process.poll() is None)
        check(
            "окно открытой программы находится для активации",
            find_app_window_hwnd(pid=process.pid, timeout=2.0) != 0,
        )
        after_targets = len(targets())
        check(
            "второе окно не появилось",
            after_targets <= baseline_targets,
            "CDP-страниц: %s (было %s)" % (after_targets, baseline_targets),
        )
    except Exception as exc:  # noqa: BLE001
        check("сбой проверки", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        kill_tree(process)
        time.sleep(0.5)
        save_report()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
