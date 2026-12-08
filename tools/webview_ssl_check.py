"""Проверка окна WebView2: самоподписанный сертификат не блокирует интерфейс и wss.

Запускает приложение из исходников (python app/main.py --debug), подключается к
WebView2 по CDP и проверяет:
  * страница окна — https://127.0.0.1:<port>/, а не chrome-error:// (ошибка TLS);
  * интерфейс загрузился (window.GarnyDS.state доступен);
  * wss-подключение к сигналингу открывается — именно оно обрывалось у гостя
    с ERR_CERT_AUTHORITY_INVALID (сертификат хоста самоподписанный).

Запуск: python tools/webview_ssl_check.py
Отчёт: tools/webview_ssl_report.txt
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import e2e_call as e2e  # noqa: E402

REPORT = ROOT / "tools" / "webview_ssl_report.txt"
DEBUG_PORT = int(os.environ.get("GARNYDS_CHECK_DEBUG_PORT", "9333"))
lines: list[str] = []

CHECK_JS = """(async () => {
  const info = {
    url: location.href,
    title: document.title,
    errorPage: location.href.startsWith('chrome-error://'),
    app: Boolean(window.GarnyDS && window.GarnyDS.state),
    secure: Boolean(window.isSecureContext),
    ws: 'skip',
  };
  const port = location.port;
  if (!info.errorPage && info.app && port) {
    info.ws = await new Promise((resolve) => {
      let done = false;
      let socket = null;
      const finish = (value) => {
        if (done) {
          return;
        }
        done = true;
        try {
          if (socket) {
            socket.close();
          }
        } catch (error) {
          /* сокет уже закрыт */
        }
        resolve(value);
      };
      try {
        socket = new WebSocket('wss://127.0.0.1:' + port + '/ws?name=ssl-check');
      } catch (error) {
        finish('throw');
        return;
      }
      socket.onopen = () => finish('open');
      socket.onerror = () => finish('error');
      socket.onclose = (event) => finish('close:' + event.code);
      setTimeout(() => finish('timeout'), 8000);
    });
  }
  return JSON.stringify(info);
})()"""


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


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
    # WM_CLOSE: pywebview закрывает окно, обработчик останавливает UPnP и сервер.
    _taskkill(["/PID", str(process.pid)], flags)
    deadline = time.time() + 20
    while time.time() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.5)
    _taskkill(["/F", "/T", "/PID", str(process.pid)], flags)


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
    ok = False
    try:
        target = wait_page()
        if target is None:
            report("FAIL окно не появилось в CDP за 45 с")
        else:
            report("страница окна: %s" % target.get("url"))
            page = await e2e.open_page_url(str(target["webSocketDebuggerUrl"]))
            try:
                ready = await page.wait_ready(timeout=40)
                report("интерфейс загрузился (window.GarnyDS): %s" % ready)
                info = json.loads(await page.eval(CHECK_JS))
            finally:
                await page.close()
            report("url: %s" % info.get("url"))
            report("title: %s" % info.get("title"))
            report("secure context: %s" % info.get("secure"))
            report("страница ошибки TLS: %s" % info.get("errorPage"))
            report("wss-сигналинг: %s" % info.get("ws"))
            ok = (
                ready
                and bool(info.get("app"))
                and not info.get("errorPage")
                and str(info.get("ws")) not in ("error", "timeout", "throw", "skip")
            )
    except Exception as exc:  # noqa: BLE001
        report("FAIL сбой: %s: %s" % (type(exc).__name__, exc))
    finally:
        kill_tree(process)
        time.sleep(0.5)

    report("ИТОГ: " + ("тест пройден" if ok else "тест не пройден"))
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))