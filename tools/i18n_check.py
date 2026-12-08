"""Проверка двуязычного интерфейса GarnyDS (RU/EN) в headless-Edge через CDP.

Что проверяется:
  * по умолчанию язык берётся из системы — при браузере ru-RU интерфейс русский;
  * переключение на английский переводит разметку: кнопки, подписи, placeholder,
    подсказки (title) кнопок темы, языка и аватарок;
  * правила всех девяти игр открываются по-английски;
  * выбор языка сохраняется в localStorage и применяется после перезагрузки;
  * возврат к «Авто» (цикл кнопки языка) снова даёт русский интерфейс.

Запуск: python tools/i18n_check.py
Отчёт: tools/i18n_report.txt
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    open_page_url,
    start_server,
    wait_port,
)

REPORT = ROOT / "tools" / "i18n_report.txt"

CYRILLIC = re.compile(r"[\u0400-\u04FF]")

lines: list[str] = []
failures: list[str] = []

try:  # консоль Windows любит cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

# Видимые подписи, по которым проверяем перевод (id и ожидаемый текст).
EN_HINTS = [
    ("guide-btn", "How to use"),
    ("copy-code-btn", "Copy room code"),
    ("join-btn", "Join"),
    ("name-input", "call you"),
]

RU_HINTS = [
    ("guide-btn", "Как пользоваться"),
    ("copy-code-btn", "Скопировать код комнаты"),
    ("join-btn", "Подключиться"),
]


def report(message: str) -> None:
    lines.append(message)
    print(message, flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return bool(ok)


def save_report() -> None:
    lines.append("")
    lines.append("ИТОГ: " + ("всё ок" if not failures else "провалов %s" % len(failures)))
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


RULES_JS = """(() => {
  const out = {};
  const ids = ['tictactoe', 'chess', 'checkers', 'backgammon', 'battleship', 'durak',
    'cvetosbros', 'kozel', 'poker'];
  ids.forEach((id) => {
    window.GarnyDS.state.gameTable = { gameId: id };
    window.GarnyDS.showGameRules();
    const parts = ['games-rules-title', 'games-rules-sub', 'games-rules-body'].map((key) => {
      const el = document.getElementById(key);
      return el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
    });
    out[id] = parts.join(' | ');
  });
  window.GarnyDS.hideGameRules();
  window.GarnyDS.state.gameTable = null;
  return out;
})()"""

PROBE_JS = """(() => {
  const text = (id) => {
    const el = document.getElementById(id);
    return el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
  };
  const attr = (id, name) => {
    const el = document.getElementById(id);
    return el ? String(el.getAttribute(name) || '') : '';
  };
  const pick = document.querySelector('.avatar-pick');
  const netTitle = document.querySelector('.net-acc-title');
  const info = window.GarnyDS && window.GarnyDS.langInfo ? window.GarnyDS.langInfo() : null;
  const stored = (() => {
    try { return window.localStorage.getItem('garnyds.lang'); } catch (error) { return null; }
  })();
  return {
    lang: document.documentElement.getAttribute('lang'),
    dataLang: document.documentElement.getAttribute('data-lang'),
    info: info,
    stored: stored,
    samples: {
      'guide-btn': text('guide-btn'),
      'copy-code-btn': text('copy-code-btn'),
      'copy-link-btn': text('copy-link-btn'),
      'copy-link-label': text('copy-link-label'),
      'net-acc-title': netTitle ? netTitle.textContent.replace(/\\s+/g, ' ').trim() : '',
      'net-acc-note': text('net-acc-note'),
      'join-btn': text('join-btn'),
      'name-input': attr('name-input', 'placeholder'),
      'room-code-input': attr('room-code-input', 'placeholder'),
      'net-acc': text('net-acc'),
      'theme-btn': attr('theme-btn', 'title'),
      'lang-btn': attr('lang-btn', 'title'),
      'avatar-pick': pick ? String(pick.getAttribute('title') || '') : '',
    },
  };
})()"""

CYR_SAMPLE_JS = """(() => {
  const samples = %s;
  const re = /[\\u0400-\\u04FF]/;
  return Object.keys(samples).filter((key) => re.test(String(samples[key] || '')));
})()"""


async def probe(page: Page) -> dict:
    return await page.eval(PROBE_JS) or {}


async def cyrillic_samples(page: Page, samples: dict) -> list:
    return await page.eval(CYR_SAMPLE_JS % json.dumps(samples, ensure_ascii=False)) or []


async def reload(page: Page) -> bool:
    try:
        await page.send("Page.reload", ignoreCache=True)
    except Exception:  # noqa: BLE001
        return False
    await asyncio.sleep(0.6)
    return await page.wait_ready(timeout=45)


def check_ru(data: dict, tag: str) -> None:
    samples = data.get("samples") or {}
    info = data.get("info") or {}
    check("%s: html lang = ru" % tag, str(data.get("lang")) == "ru", str(data.get("lang")))
    check("%s: data-lang = auto" % tag, str(data.get("dataLang")) == "auto", str(data.get("dataLang")))
    check("%s: язык определён как русский" % tag, info.get("resolved") == "ru", str(info))
    for element_id, expected in RU_HINTS:
        value = str(samples.get(element_id) or "")
        check("%s: «%s» по-русски" % (tag, element_id), expected in value, value[:70])


def check_en(data: dict, tag: str) -> None:
    samples = data.get("samples") or {}
    info = data.get("info") or {}
    check("%s: html lang = en" % tag, str(data.get("lang")) == "en", str(data.get("lang")))
    check("%s: data-lang = en" % tag, str(data.get("dataLang")) == "en", str(data.get("dataLang")))
    check("%s: язык определён как английский" % tag, info.get("resolved") == "en", str(info))
    for element_id, expected in EN_HINTS:
        value = str(samples.get(element_id) or "")
        check("%s: «%s» по-английски" % (tag, element_id), expected in value, value[:70])
    for element_id in ("copy-link-btn", "copy-link-label", "net-acc-note", "net-acc-title"):
        value = str(samples.get(element_id) or "")
        check("%s: «%s» переведено" % (tag, element_id), not CYRILLIC.search(value), value[:70])
    title = str(samples.get("lang-btn") or "")
    check("%s: подсказка кнопки языка переведена" % tag, "Interface language" in title, title[:70])
    theme = str(samples.get("theme-btn") or "")
    check("%s: подсказка кнопки темы переведена" % tag, theme.startswith("Theme:"), theme[:70])
    avatar = str(samples.get("avatar-pick") or "")
    check("%s: подсказка аватарки переведена" % tag, "avatar" in avatar.lower(), avatar[:70])
    check("%s: выбор языка сохранён" % tag, str(data.get("stored")) == "en", str(data.get("stored")))


async def run() -> int:
    edge = find_edge()
    if not edge:
        check("Microsoft Edge найден", False, "нет msedge.exe")
        save_report()
        return 1
    port = free_port()
    debug_port = free_port()
    origin = "https://127.0.0.1:%s" % port
    start_server(port)
    report("сервер: %s (CDP %s)" % (origin, debug_port))
    if not wait_port(port):
        check("сервер запустился", False, "порт %s не отвечает" % port)
        save_report()
        return 1
    profile = Path(tempfile.mkdtemp(prefix="garnyds-i18n-"))
    browser = launch_edge(edge, profile, debug_port, origin + "/")
    page = None
    try:
        ws_url = debugger_url(debug_port)
        page = await open_page_url(ws_url)
        ready = await page.wait_ready(timeout=45)
        check("интерфейс загрузился", ready)
        if not ready:
            save_report()
            return 1

        report("--- Русский интерфейс (язык браузера ru-RU) ---")
        check_ru(await probe(page), "RU")

        report("--- Переключение на английский ---")
        await page.eval("window.GarnyDS.applyLang('en')")
        await asyncio.sleep(0.5)
        data = await probe(page)
        check_en(data, "EN")
        leftover = await cyrillic_samples(page, data.get("samples") or {})
        check("EN: в подписях нет кириллицы", not leftover, ", ".join(leftover))

        report("--- Правила игр на английском ---")
        rules = await page.eval(RULES_JS) or {}
        for game_id, text in rules.items():
            check("EN: правила «%s» переведены" % game_id, not CYRILLIC.search(str(text)), str(text)[:70])

        report("--- Перезагрузка с сохранённым выбором ---")
        reloaded = await reload(page)
        check("страница перезагрузилась", reloaded)
        if reloaded:
            check_en(await probe(page), "EN после перезагрузки")

        report("--- Возврат к «Авто» ---")
        await page.eval("window.GarnyDS.cycleLang()")
        await asyncio.sleep(0.5)
        data = await probe(page)
        check("цикл вернул выбор «Авто»", str(data.get("dataLang")) == "auto", str(data.get("dataLang")))
        check("выбор сохранён как auto", str(data.get("stored")) == "auto", str(data.get("stored")))
        check_ru(data, "Авто")
    except Exception as exc:  # noqa: BLE001
        check("сбой проверки", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            browser.terminate()
            browser.wait(timeout=10)
        except Exception:  # noqa: BLE001
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(browser.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:  # noqa: BLE001
                pass
        save_report()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
