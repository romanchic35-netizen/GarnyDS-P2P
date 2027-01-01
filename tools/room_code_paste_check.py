# -*- coding: utf-8 -*-
"""Проверка поля «Код комнаты»: вставка заменяет прежний код сама.

Что проверяется в headless-Edge:
  * старый код в поле не нужно удалять руками: вставка из буфера заменяет его
    целиком (раньше текст дописывался и обрезался по maxlength);
  * из вставленного текста берутся только буквы/цифры кода (ссылка, пробелы и
    кавычки отбрасываются);
  * код на 31 символ (IPv6) вставляется поверх 15-символьного без остатка;
  * фокус в поле выделяет текущий код — ввод и вставка сразу заменяют его.

Запуск: python tools/room_code_paste_check.py
Отчёт: tools/room_code_paste_report.txt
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

# Настройки пользователя из %APPDATA%\GarnyDS не трогаем.
os.environ["GARNYDS_DATA_DIR"] = tempfile.mkdtemp(prefix="garnyds-code-data-")

import main as app_main  # noqa: E402
from e2e_call import (  # noqa: E402
    Page,
    find_edge,
    free_port,
    launch_edge,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "room_code_paste_report.txt"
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


PASTE_JS = """(() => {
  const input = document.getElementById('room-code-input');
  if (!input) { return { error: 'нет поля кода комнаты' }; }
  const paste = (text, current) => {
    input.value = current;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
    const selected = [input.selectionStart, input.selectionEnd];
    const data = new DataTransfer();
    data.setData('text/plain', text);
    let event;
    try {
      event = new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true });
    } catch (error) {
      event = new Event('paste', { bubbles: true, cancelable: true });
    }
    if (!event.clipboardData) {
      Object.defineProperty(event, 'clipboardData', { value: data });
    }
    input.dispatchEvent(event);
    return {
      value: input.value,
      prevented: Boolean(event.defaultPrevented),
      selected: selected,
    };
  };
  const oldCode = 'A'.repeat(31);
  const shortCode = 'B'.repeat(15);
  const longCode = 'C'.repeat(31);
  const first = paste('Код комнаты: "' + shortCode + '"', oldCode);
  const second = paste(oldCode, shortCode);
  const third = paste(' https://example.com/?code=' + longCode + ' ', shortCode);
  return {
    first: first,
    second: second,
    third: third,
    maxLength: input.maxLength,
  };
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
            if await page.eval(
                "!!(window.GarnyDS && document.getElementById('room-code-input'))"
            ):
                break
            await asyncio.sleep(0.2)
        data = await page.eval(PASTE_JS) or {}
        if data.get("error"):
            report("поле кода комнаты: %s" % data["error"], False)
            return False
        first = data.get("first") or {}
        second = data.get("second") or {}
        third = data.get("third") or {}
        report(
            "вставка 15-символьного кода затёрла старый: %r" % first.get("value"),
            first.get("value") == "B" * 15,
        )
        report(
            "вставка перехвачена (страница сама подставила код)",
            bool(first.get("prevented")) and bool(second.get("prevented")),
        )
        report(
            "вставка 31-символьного кода поверх короткого: %r" % second.get("value"),
            second.get("value") == "A" * 31,
        )
        report(
            "из ссылки взят только код (мусор отброшен): %r" % third.get("value"),
            third.get("value") == "C" * 31,
        )
        report(
            "фокус выделяет весь прежний код",
            list(first.get("selected") or []) == [0, 31],
        )
        report("maxlength поля остался 31", int(data.get("maxLength") or 0) == 31)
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
    profile = Path(tempfile.mkdtemp(prefix="garnyds_code_paste_"))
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
