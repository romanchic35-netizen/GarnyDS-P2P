# -*- coding: utf-8 -*-
"""Проверка сворачивания кинозала: в комнате фильм продолжает идти.

Что проверяется в headless-Edge (без настоящей комнаты — state.inCall
выставляется напрямую):
  * в комнате «Свернуть» скрывает панель, но фильм остаётся включённым:
    state.cinemaOpen = false, state.cinemaMini = true, источник не сброшен,
    кнопка «Кинозал» остаётся активной;
  * повторное открытие возвращает панель и снимает отметку свёрнутого окна;
  * в автономном кинозале (соло) сворачивание по-прежнему останавливает
    просмотр: state.cinemaMini = false.

Запуск: python tools/cinema_mini_check.py
Отчёт: tools/cinema_mini_report.txt
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

os.environ["GARNYDS_DATA_DIR"] = tempfile.mkdtemp(prefix="garnyds-mini-data-")

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "cinema_mini_report.txt"
lines: list[str] = []
failed = 0

try:  # консоль и пайп Windows любят cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def report(message: str, ok: bool | None = None) -> None:
    global failed
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + message
    lines.append(line)
    print(line, flush=True)
    if ok is False:
        failed += 1


SCENARIO_JS = """(async () => {
  const api = window.GarnyDS;
  const state = api.state;
  const panel = document.getElementById('cinema-panel');
  const toggle = document.getElementById('cinema-toggle-btn');
  const snapshot = () => ({
    open: Boolean(state.cinemaOpen),
    mini: Boolean(state.cinemaMini),
    url: String((state.cinemaSource && state.cinemaSource.url) || ''),
    panelOpen: Boolean(panel && panel.classList.contains('is-open')),
    toggleActive: Boolean(toggle && toggle.classList.contains('is-active')),
  });
  // Комната: совместный просмотр.
  state.inCall = true;
  state.leaving = false;
  state.cinemaSolo = false;
  state.cinemaSource = {
    kind: 'video',
    provider: 'room',
    fileId: '',
    url: 'https://127.0.0.1/video.mp4',
    link: '',
    title: 'Тест',
    transcode: false,
    duration: 0,
    audio: 0,
    audioTracks: [],
    subtitleTracks: [],
  };
  api.openCinema();
  const opened = snapshot();
  api.closeCinema();
  const closed = snapshot();
  api.openCinema();
  const reopened = snapshot();
  api.closeCinema();
  // Автономный кинозал: сворачивание останавливает просмотр.
  state.inCall = false;
  state.cinemaSolo = true;
  api.openCinema();
  api.closeCinema();
  const soloClosed = snapshot();
  state.cinemaSolo = false;
  return { opened: opened, closed: closed, reopened: reopened, soloClosed: soloClosed };
})()"""


def page_socket(debug_port: int, app_port: int, timeout: float = 30.0) -> str:
    deadline = time.time() + timeout
    marker = "127.0.0.1:%s" % app_port
    list_url = "http://127.0.0.1:%s/json/list" % debug_port
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(list_url, timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") != "page":
                continue
            if marker not in str(target.get("url") or ""):
                continue
            if target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        time.sleep(0.3)
    raise RuntimeError("вкладка приложения не найдена в CDP")


async def main_async(debug_port: int, port: int) -> bool:
    from websockets.asyncio.client import connect

    ws = await connect(page_socket(debug_port, port), max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        ready = await page.wait_ready()
        report("страница приложения загрузилась", ready)
        if not ready:
            return False
        deadline = time.time() + 20.0
        while time.time() < deadline:
            if await page.eval("!!(window.GarnyDS && window.GarnyDS.openCinema)"):
                break
            await asyncio.sleep(0.2)
        data = await page.eval(SCENARIO_JS) or {}
        opened = data.get("opened") or {}
        closed = data.get("closed") or {}
        reopened = data.get("reopened") or {}
        solo_closed = data.get("soloClosed") or {}
        report(
            "в комнате кинозал открылся",
            bool(opened.get("open")) and bool(opened.get("panelOpen")),
        )
        report(
            "«Свернуть» в комнате скрывает панель, но фильм идёт",
            bool(closed.get("mini"))
            and not bool(closed.get("open"))
            and not bool(closed.get("panelOpen"))
            and bool(closed.get("url")),
        )
        report(
            "кнопка «Кинозал» остаётся активной при свёрнутом окне",
            bool(closed.get("toggleActive")),
        )
        report(
            "повторное открытие возвращает панель",
            bool(reopened.get("open"))
            and bool(reopened.get("panelOpen"))
            and not bool(reopened.get("mini")),
        )
        report(
            "в автономном кинозале сворачивание по-прежнему останавливает просмотр",
            not bool(solo_closed.get("mini")) and not bool(solo_closed.get("open")),
        )
        return failed == 0
    finally:
        await page.close()


def main() -> int:
    try:
        REPORT.unlink()
    except OSError:
        pass
    edge = find_edge()
    if edge is None:
        report("Edge не найден", False)
        return 1
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("сервер не поднялся", False)
        return 1
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cinema_mini_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    ok = False
    try:
        ok = asyncio.run(main_async(debug_port, port))
    except Exception as exc:  # noqa: BLE001
        report("ошибка: %s: %s" % (type(exc).__name__, exc), False)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.3)
    report("ИТОГ: " + ("ок" if ok else "ошибка"), ok)
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
