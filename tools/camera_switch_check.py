"""Проверка смены камеры удержанием кнопки в GarnyDS (headless-Edge через CDP).

Сценарий в комнате ведущего:
  * короткий тап по кнопке камеры только выключает и включает её;
  * удержание дольше 570 мс переключает фронтальную камеру на заднюю и обратно,
    видеотрек при этом заменяется новым (id меняется), камера остаётся включённой;
  * уведомление сообщает «Камера: задняя» / «Камера: фронтальная»;
  * сдвиг пальца отменяет удержание, а следующий click после него не выключает
    камеру; подсказка кнопки упоминает удержание.

Запуск: python tools/camera_switch_check.py
Отчёт: tools/camera_switch_report.txt
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "camera_switch_report.txt"

lines: list[str] = []
failures: list[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return ok


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


CAMERA_JS = """(() => {
  const state = window.GarnyDS.state;
  const tracks = state.localStream ? state.localStream.getVideoTracks() : [];
  const track = tracks[0] || null;
  const toast = document.getElementById('toast');
  const btn = document.getElementById('cam-btn');
  return {
    inCall: !!state.inCall,
    camOn: !!state.camOn,
    facing: state.cameraFacing,
    facingMode: track && typeof track.getSettings === 'function' ? (track.getSettings().facingMode || '') : '',
    mirrored: (() => { const el = document.getElementById('local-video'); return !!el && el.classList.contains('mirrored'); })(),
    stageMirrored: (() => { const el = document.getElementById('stage'); return !!el && el.classList.contains('is-mirrored'); })(),
    trackId: track ? track.id : null,
    trackEnabled: track ? !!track.enabled : null,
    toast: toast ? (toast.textContent || '') : '',
    btnTitle: btn ? btn.title || '' : '',
  };
})()"""

TAP_JS = """(() => {
  const btn = document.getElementById('cam-btn');
  if (!btn) { return false; }
  btn.click();
  return true;
})()"""

DOWN_JS = """(() => {
  const btn = document.getElementById('cam-btn');
  if (!btn) { return false; }
  btn.dispatchEvent(new PointerEvent('pointerdown', {
    pointerType: 'mouse', button: 0, buttons: 1,
    clientX: %(x)s, clientY: %(y)s, bubbles: true,
  }));
  return true;
})()"""

MOVE_JS = """(() => {
  const btn = document.getElementById('cam-btn');
  if (!btn) { return false; }
  btn.dispatchEvent(new PointerEvent('pointermove', {
    pointerType: 'mouse', button: 0, buttons: 1,
    clientX: %(x)s, clientY: %(y)s, bubbles: true,
  }));
  return true;
})()"""

UP_JS = """(() => {
  const btn = document.getElementById('cam-btn');
  if (!btn) { return false; }
  btn.dispatchEvent(new PointerEvent('pointerup', {
    pointerType: 'mouse', button: 0, buttons: 0,
    clientX: 30, clientY: 30, bubbles: true,
  }));
  return true;
})()"""


async def probe(page: Page) -> dict:
    return await page.eval(CAMERA_JS) or {}


async def wait_state(page: Page, expression: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval(expression):
                return True
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(0.25)
    return False


async def enter_room(page: Page) -> bool:
    """Ведущий в комнате: нужен localStream с видеотреком."""
    ok = await page.eval(
        "(() => { const el = document.getElementById('name-input');"
        " if (el) { el.value = 'Хост'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
        " return window.GarnyDS.startCall({ mode: 'host' })"
        "  .then(() => 'ok').catch((e) => 'err: ' + (e && e.message)); })()"
    )
    if not str(ok).startswith("ok"):
        report("вход в комнату: %s" % ok)
        return False
    return await wait_state(
        page,
        "!!(window.GarnyDS.state.inCall && window.GarnyDS.state.localStream"
        " && window.GarnyDS.state.localStream.getVideoTracks().length)",
        timeout=25.0,
    )


async def hold(page: Page, ms: float = 750.0, x: int = 30, y: int = 30) -> None:
    await page.eval(DOWN_JS % {"x": x, "y": y})
    await asyncio.sleep(ms / 1000.0)
    await page.eval(UP_JS)


async def drive(page: Page) -> None:
    if not check("вход в комнату с камерой", await enter_room(page)):
        return
    start = await probe(page)
    check(
        "камера при входе выключена (приватность)",
        start.get("camOn") is False and bool(start.get("trackId")),
        "camOn=%s, track=%s" % (start.get("camOn"), start.get("trackId")),
    )

    check("кнопка камеры найдена", await page.eval(TAP_JS) is True)
    await wait_state(page, "window.GarnyDS.state.camOn === true", timeout=8.0)
    on = await probe(page)
    check(
        "короткий тап включает камеру",
        on.get("camOn") is True,
        "camOn=%s" % on.get("camOn"),
    )
    first_id = on.get("trackId")
    check(
        "фронтальная камера в своём окне зеркалится",
        on.get("mirrored") is True,
        "mirrored=%s, facingMode=%s" % (on.get("mirrored"), on.get("facingMode")),
    )

    await page.eval(TAP_JS)
    await wait_state(page, "window.GarnyDS.state.camOn === false", timeout=8.0)
    off = await probe(page)
    check(
        "короткий тап выключает камеру",
        off.get("camOn") is False,
        "camOn=%s, facing=%s" % (off.get("camOn"), off.get("facing")),
    )

    await page.eval(TAP_JS)
    await wait_state(page, "window.GarnyDS.state.camOn === true", timeout=8.0)

    await hold(page)
    switched = await wait_state(
        page,
        "window.GarnyDS.state.cameraFacing === 'environment'"
        " && window.GarnyDS.state.camOn === true"
        " && (window.GarnyDS.state.localStream.getVideoTracks()[0] || {}).id !== %s"
        % json.dumps(first_id),
        timeout=20.0,
    )
    back = await probe(page)
    check(
        "удержание переключает на заднюю камеру",
        switched and back.get("facing") == "environment" and back.get("camOn") is True,
        "facing=%s, camOn=%s" % (back.get("facing"), back.get("camOn")),
    )
    check(
        "видеотрек заменён новым",
        bool(back.get("trackId")) and back.get("trackId") != first_id,
        "было %s, стало %s" % (first_id, back.get("trackId")),
    )
    check(
        "уведомление о задней камере",
        "задняя" in str(back.get("toast") or ""),
        str(back.get("toast")),
    )
    check(
        "задняя камера не зеркалится",
        back.get("mirrored") is False,
        "mirrored=%s, facingMode=%s" % (back.get("mirrored"), back.get("facingMode")),
    )
    second_id = back.get("trackId")

    await hold(page)
    restored = await wait_state(
        page,
        "window.GarnyDS.state.cameraFacing === 'user'"
        " && (window.GarnyDS.state.localStream.getVideoTracks()[0] || {}).id !== %s"
        % json.dumps(second_id),
        timeout=20.0,
    )
    front = await probe(page)
    check(
        "повторное удержание возвращает фронтальную камеру",
        restored and front.get("facing") == "user" and front.get("camOn") is True,
        "facing=%s, camOn=%s" % (front.get("facing"), front.get("camOn")),
    )
    check(
        "уведомление о фронтальной камере",
        "фронтальная" in str(front.get("toast") or ""),
        str(front.get("toast")),
    )
    check(
        "подсказка кнопки про удержание",
        "удержива" in str(front.get("btnTitle") or ""),
        str(front.get("btnTitle")),
    )
    check(
        "возврат на фронтальную камеру снова зеркалит",
        front.get("mirrored") is True,
        "mirrored=%s, facingMode=%s" % (front.get("mirrored"), front.get("facingMode")),
    )

    # Сдвиг пальца отменяет удержание: камера и направление не меняются.
    before_drag = await probe(page)
    await page.eval(DOWN_JS % {"x": 30, "y": 30})
    await page.eval(MOVE_JS % {"x": 90, "y": 90})
    await asyncio.sleep(0.8)
    await page.eval(UP_JS)
    await asyncio.sleep(0.3)
    after_drag = await probe(page)
    check(
        "сдвиг пальца отменяет удержание",
        after_drag.get("facing") == before_drag.get("facing")
        and after_drag.get("camOn") is True
        and after_drag.get("trackId") == before_drag.get("trackId"),
        "facing=%s, track=%s" % (after_drag.get("facing"), after_drag.get("trackId")),
    )

    await page.eval(TAP_JS)
    await asyncio.sleep(0.6)
    after_click = await probe(page)
    check(
        "click после сдвига не выключает камеру",
        after_click.get("camOn") is True,
        "camOn=%s" % after_click.get("camOn"),
    )


async def run_page(ws_url: str) -> None:
    from websockets.asyncio.client import connect

    ws = await connect(ws_url, max_size=None, open_timeout=20)
    page = Page(ws)
    await page.send("Runtime.enable")
    try:
        if not await page.wait_ready():
            check("страница загрузилась", False)
            return
        await asyncio.sleep(0.6)
        await drive(page)
    finally:
        await page.close()


def main() -> int:
    edge = find_edge()
    if edge is None:
        report("Microsoft Edge не найден — проверка смены камеры пропущена")
        save_report()
        return 1
    report("браузер: %s" % edge)
    port = free_port()
    server = start_server(port)
    if not wait_port(port):
        report("локальный сервер не поднялся")
        save_report()
        return 1
    report("сервер приложения: https://127.0.0.1:%s" % port)
    debug_port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="garnyds_camera_"))
    proc = launch_edge(edge, profile, debug_port, "https://127.0.0.1:%s/" % port)
    ws_url = ""
    deadline = time.time() + 25
    while time.time() < deadline and not ws_url:
        try:
            with urllib.request.urlopen(
                "http://127.0.0.1:%s/json/list" % debug_port, timeout=2
            ) as response:
                targets = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            targets = []
        for target in targets:
            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                ws_url = str(target["webSocketDebuggerUrl"])
                break
        if not ws_url:
            time.sleep(0.4)
    ok = False
    try:
        if not ws_url:
            raise RuntimeError("DevTools не отвечает")
        asyncio.run(asyncio.wait_for(run_page(ws_url), timeout=300))
        ok = not failures
    except Exception as exc:  # noqa: BLE001
        report("сбой: %s: %s" % (type(exc).__name__, exc))
        failures.append("%s: %s" % (type(exc).__name__, exc))
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=app_main.CREATE_NO_WINDOW,
        )
        server.should_exit = True
        time.sleep(0.4)
        save_report()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
