# -*- coding: utf-8 -*-
"""Проверка полноэкранного режима кинозала: подгонка кадра и чёрная подложка.

Что проверяется в headless-Edge (окно 1280x720, 16:9):
  * в полном экране нет отступов, рамок и скруглений, фон — сплошной #000;
  * панели кинозала (шапка, источник, подвал) скрыты, новых кнопок нет;
  * кадр 1920x1078 (почти 16:9) растягивается (object-fit: cover) с лёгким
    масштабом scale(1.003) — тонких полос по краям нет;
  * 4:3 и 21:9 остаются object-fit: contain на чёрном фоне;
  * после выхода из полного экрана подгонка снимается.

Запуск: python tools/cinema_fullscreen_fit_check.py
Отчёт: tools/cinema_fullscreen_fit_report.txt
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

os.environ["GARNYDS_DATA_DIR"] = tempfile.mkdtemp(prefix="garnyds-fs-data-")

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "cinema_fullscreen_fit_report.txt"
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


PROBE_JS = """(() => {
  const api = window.GarnyDS;
  const state = api.state;
  const video = document.getElementById('cinema-video');
  const stage = document.getElementById('cinema-stage');
  const panel = document.getElementById('cinema-panel');
  const head = document.querySelector('.cinema-head');
  const css = (el, prop) => getComputedStyle(el)[prop];
  const setSize = (w, h) => {
    Object.defineProperty(video, 'videoWidth', { configurable: true, get: () => w });
    Object.defineProperty(video, 'videoHeight', { configurable: true, get: () => h });
  };
  state.inCall = true;
  state.leaving = false;
  state.cinemaSolo = false;
  // Экран звонка активен, как во время настоящего звонка: панель кинозала видна.
  const home = document.getElementById('home-screen');
  const call = document.getElementById('call-screen');
  if (home) { home.classList.remove('is-active'); }
  if (call) { call.classList.add('is-active'); }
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
  state.cinemaFullscreen = true;
  api.updateCinemaFullscreenButton();
  const probe = (w, h) => {
    setSize(w, h);
    const cover = Boolean(api.cinemaFitFullscreenFrame());
    return {
      cover: cover,
      cls: video.classList.contains('is-fit-cover'),
      fit: css(video, 'objectFit'),
      transform: css(video, 'transform'),
    };
  };
  const box = stage.getBoundingClientRect();
  const result = {
    screen: [Math.round(box.width), Math.round(box.height)],
    close: probe(1920, 1078),
    exact: probe(1920, 1080),
    classic: probe(1440, 1080),
    wide: probe(2560, 1080),
    panelBg: css(panel, 'backgroundColor'),
    panelPadTop: css(panel, 'paddingTop'),
    panelPadLeft: css(panel, 'paddingLeft'),
    panelBorder: css(panel, 'borderTopWidth'),
    panelRadius: css(panel, 'borderTopLeftRadius'),
    stageBg: css(stage, 'backgroundColor'),
    stageRadius: css(stage, 'borderTopLeftRadius'),
    headDisplay: head ? css(head, 'display') : 'нет',
    bodyClass: document.body.classList.contains('cinema-is-fullscreen'),
    stageClass: stage.classList.contains('cinema-is-fullscreen'),
    videoOutline: css(video, 'outlineStyle'),
    videoRadius: css(video, 'borderTopLeftRadius'),
    hasFullscreenBtn: Boolean(document.getElementById('cinema-fullscreen-btn')),
  };
  state.cinemaFullscreen = false;
  api.updateCinemaFullscreenButton();
  result.afterExitClass = video.classList.contains('is-fit-cover');
  api.closeCinema();
  return result;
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
        await page.send(
            "Emulation.setDeviceMetricsOverride",
            width=1280,
            height=720,
            deviceScaleFactor=1,
            mobile=False,
        )
        await asyncio.sleep(0.5)
        deadline = time.time() + 20.0
        while time.time() < deadline:
            if await page.eval("!!(window.GarnyDS && window.GarnyDS.cinemaFitFullscreenFrame)"):
                break
            await asyncio.sleep(0.2)
        data = await page.eval(PROBE_JS) or {}
        screen = data.get("screen") or [0, 0]
        report(
            "экран стенда 1280x720: %sx%s" % (screen[0], screen[1]),
            int(screen[0]) == 1280 and int(screen[1]) == 720,
        )
        report("фон панели — сплошной чёрный: %s" % data.get("panelBg"), data.get("panelBg") == "rgb(0, 0, 0)")
        report(
            "у панели нет отступов, рамок и скруглений: %s / %s / %s / %s"
            % (
                data.get("panelPadTop"),
                data.get("panelPadLeft"),
                data.get("panelBorder"),
                data.get("panelRadius"),
            ),
            data.get("panelPadTop") == "0px"
            and data.get("panelPadLeft") == "0px"
            and data.get("panelBorder") == "0px"
            and data.get("panelRadius") == "0px",
        )
        report("подложка контейнера плеера чёрная: %s" % data.get("stageBg"), data.get("stageBg") == "rgb(0, 0, 0)")
        report(
            "контейнер плеера без скруглений: %s" % data.get("stageRadius"),
            data.get("stageRadius") == "0px",
        )
        report("шапка кинозала в полном экране скрыта: %s" % data.get("headDisplay"), data.get("headDisplay") == "none")
        report(
            "класс cinema-is-fullscreen на странице и контейнере плеера",
            bool(data.get("bodyClass")) and bool(data.get("stageClass")),
        )
        report(
            "новых кнопок в интерфейсе нет (cinema-fullscreen-btn отсутствует)",
            data.get("hasFullscreenBtn") is False,
        )
        report(
            "обводка и скругление видео убраны: %s / %s"
            % (data.get("videoOutline"), data.get("videoRadius")),
            data.get("videoOutline") == "none" and data.get("videoRadius") == "0px",
        )
        for key, title in (
            ("close", "1920x1078 (почти 16:9)"),
            ("exact", "1920x1080 (16:9)"),
            ("classic", "1440x1080 (4:3)"),
            ("wide", "2560x1080 (21:9)"),
        ):
            item = data.get(key) or {}
            report(
                "%s → cover=%s, object-fit=%s, transform=%s"
                % (title, item.get("cover"), item.get("fit"), item.get("transform")),
                item.get("cls") is item.get("cover"),
            )
        close_item = data.get("close") or {}
        exact_item = data.get("exact") or {}
        classic_item = data.get("classic") or {}
        wide_item = data.get("wide") or {}
        report(
            "1920x1078 растянут (cover + масштаб)",
            bool(close_item.get("cover"))
            and close_item.get("fit") == "cover"
            and str(close_item.get("transform")) != "none",
        )
        report(
            "1920x1080 растянут (cover)",
            bool(exact_item.get("cover")) and exact_item.get("fit") == "cover",
        )
        report(
            "4:3 остаётся contain на чёрном фоне",
            not classic_item.get("cover")
            and classic_item.get("fit") == "contain",
        )
        report(
            "21:9 остаётся contain на чёрном фоне",
            not wide_item.get("cover") and wide_item.get("fit") == "contain",
        )
        report(
            "после выхода из полного экрана подгонка снята",
            data.get("afterExitClass") is False,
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_cinema_fs_"))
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
