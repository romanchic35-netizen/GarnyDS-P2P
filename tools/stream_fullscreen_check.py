"""Статическая проверка доработок v1.4.1: звук демонстрации, полный экран, правила, фейерверк."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "stream_fullscreen_report.txt"

CHECKS = [
    ("app/static/app.js", "systemAudio: \"include\""),
    ("app/static/app.js", "frameRate: { ideal: 30, max: 60 }"),
    ("app/static/app.js", "width: { ideal: 1920 }"),
    ("app/static/app.js", "height: { ideal: 1080 }"),
    ("app/static/app.js", "SCREEN_MAX_BITRATE = 2500000"),
    ("app/static/app.js", "screenAudioReport"),
    ("app/static/app.js", "measureScreenAudioLevel"),
    ("app/static/app.js", "contentHint = isScreen ? \"detail\" : \"motion\""),
    ("app/static/app.js", "sender.setParameters"),
    ("app/static/app.js", "applyScreenEncodingAll();"),
    ("app/static/app.js", "toggle_fullscreen"),
    ("app/static/app.js", "enterAppFullscreen"),
    ("app/static/app.js", "exitAppFullscreen"),
    ("app/static/app.js", "toggleAppFullscreen"),
    ("app/static/app.js", "requestFullscreen"),
    ("app/static/app.js", "GAME_RULES = {"),
    ("app/static/app.js", "showGameRules"),
    ("app/static/app.js", "hideGameRules"),
    ("app/static/app.js", "data-act=\"rules\""),
    ("app/static/app.js", "function celebrate()"),
    ("app/static/app.js", "maybeCelebrate(table, view)"),
    ("app/static/index.html", "id=\"stage-fullscreen\""),
    ("app/static/index.html", "id=\"games-rules\""),
    ("app/static/index.html", "id=\"fx-canvas\""),
    ("app/static/styles.css", ".rules-modal"),
    ("app/static/styles.css", ".fx-canvas"),
    ("app/main.py", "def toggle_fullscreen"),
    ("app/main.py", "window.toggle_fullscreen()"),
    ("app/main.py", "--enable-usermedia-screen-capturing"),
    ("app/main.py", "attach_webview2_media"),
    ("app/main.py", "PermissionRequested"),
    ("app/main.py", "ScreenCaptureStarting"),
    ("app/main.py", "--autoplay-policy=no-user-gesture-required"),
]

RULES = [
    "tictactoe",
    "chess",
    "checkers",
    "backgammon",
    "battleship",
    "durak",
    "cvetosbros",
    "kozel",
]


def main() -> int:
    lines: list[str] = []
    ok = True
    text = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    for name in RULES:
        marker = name + ": {"
        present = marker in text
        lines.append("правила %s: %s" % (name, "есть" if present else "НЕТ"))
        ok = ok and present

    for rel, needle in CHECKS:
        target = ROOT / rel
        if not target.exists():
            lines.append("НЕТ ФАЙЛА %s" % rel)
            ok = False
            continue
        body = target.read_text(encoding="utf-8")
        found = needle in body
        lines.append("%s: %s -> %s" % (rel, needle, "ок" if found else "НЕТ"))
        ok = ok and found

    lines.append("ИТОГ: " + ("ок" if ok else "ошибка"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
