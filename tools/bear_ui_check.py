# -*- coding: utf-8 -*-
"""Проверка интеграции ассетов медвежонка в интерфейс GarnyDS.

Что проверяется:
  * все ссылки ``/static/...`` из index.html существуют на диске;
  * все id из ``$("...")`` в app.js есть в index.html;
  * парность тегов div/section/header/aside/footer в index.html;
  * в styles.css есть классы .brand-logo-img, .room-bear, .chat-bear;
  * app/static/bear_*.png имеют размер 256x256, icon.ico — валидный ICO.

Запуск из корня проекта: python tools/bear_ui_check.py
"""

from __future__ import annotations

import re
import struct
import sys
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "app" / "static"
INDEX = STATIC_DIR / "index.html"
STYLES = STATIC_DIR / "styles.css"
APP_JS = STATIC_DIR / "app.js"
OUT = ROOT / "tools" / "bear_ui_check.txt"

BEARS = ("bear_icon", "bear_sleep", "bear_awake", "bear_chat")
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr", "use", "path",
    "circle", "rect",
}
PAIRED_TAGS = {"div", "section", "header", "aside", "footer"}

lines: list[str] = []
ok = True


def report(text: str) -> None:
    lines.append(text)
    print(text)


class BalanceParser(HTMLParser):
    """Считает открытые/закрытые парные теги."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in PAIRED_TAGS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:  # noqa: ANN001
        if tag in VOID_TAGS or tag not in PAIRED_TAGS:
            return
        if not self.stack:
            self.problems.append(f"лишний </{tag}>")
            return
        if self.stack[-1] == tag:
            self.stack.pop()
            return
        self.problems.append(f"</{tag}> вместо </{self.stack[-1]}>")
        if tag in self.stack:
            while self.stack and self.stack[-1] != tag:
                self.stack.pop()
            if self.stack:
                self.stack.pop()


def check_static_refs(html: str) -> None:
    global ok
    refs = sorted(set(re.findall(r'["\'](/static/[^"\']+)["\']', html)))
    missing = [ref for ref in refs if not (STATIC_DIR / ref.replace("/static/", "")).is_file()]
    report(f"ссылок на /static: {len(refs)}")
    if missing:
        report("  ОТСУТСТВУЮТ: " + ", ".join(missing))
        ok = False
    else:
        report("  все файлы на диске есть")


def check_ids(html: str, js: str) -> None:
    global ok
    used = set(re.findall(r'\$\("([^"]+)"\)', js))
    present = set(re.findall(r'id="([^"]+)"', html))
    missing = sorted(used - present)
    report(f"id, запрошенных из app.js: {len(used)}; нет в index.html: {len(missing)}")
    if missing:
        report("  ОТСУТСТВУЮТ: " + ", ".join(missing))
        ok = False
    for needed in ("brand-logo", "brand-logo-img"):
        state = "есть" if needed in present else "НЕТ"
        report(f"  {needed}: {state}")


def check_styles(css: str) -> None:
    global ok
    for selector in (".brand-logo-img", ".room-bear", ".chat-bear", ".room-bar-lead"):
        report(f"  {selector}: {'есть' if selector in css else 'НЕТ в styles.css'}")
        if selector not in css:
            ok = False
    transition = "transition: opacity 0.25s ease" in css
    report(f"  transition opacity 0.25s: {'есть' if transition else 'НЕТ'}")
    if not transition:
        ok = False


def check_assets() -> None:
    global ok
    for name in BEARS:
        path = STATIC_DIR / f"{name}.png"
        if not path.is_file():
            report(f"  {name}.png: ОТСУТСТВУЕТ")
            ok = False
            continue
        with Image.open(path) as image:
            size_ok = image.size == (256, 256) and image.mode == "RGBA"
            report(f"  {name}.png: {image.size[0]}x{image.size[1]} {image.mode}, {path.stat().st_size} байт")
            if not size_ok:
                report("    ожидалось 256x256 RGBA")
                ok = False

    ico = STATIC_DIR / "icon.ico"
    if not ico.is_file():
        report("  icon.ico: ОТСУТСТВУЕТ")
        ok = False
        return
    head = ico.read_bytes()[:4]
    signature_ok = head == struct.pack("<HH", 0, 1)
    with Image.open(ico) as image:
        sizes = sorted(image.info.get("sizes", []))
    report(f"  icon.ico: {ico.stat().st_size} байт, размеры {sizes}, заголовок {'верный' if signature_ok else 'НЕВЕРНЫЙ'}")
    if not signature_ok or (256, 256) not in sizes:
        ok = False


def main() -> int:
    global ok
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    css = STYLES.read_text(encoding="utf-8")

    parser = BalanceParser()
    parser.feed(html)
    parser.close()
    report("--- HTML ---")
    if parser.problems or parser.stack:
        report("  проблемы: " + "; ".join(parser.problems + [f"не закрыто: {parser.stack}"]))
        ok = False
    else:
        report("  парность div/section/header/aside/footer в порядке")

    report("--- ссылки статики ---")
    check_static_refs(html)

    report("--- id из app.js ---")
    check_ids(html, js)

    report("--- styles.css ---")
    check_styles(css)

    report("--- ассеты ---")
    check_assets()

    report("ИТОГ: " + ("ОК" if ok else "ЕСТЬ ПРОБЛЕМЫ"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
