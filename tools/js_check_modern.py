"""Строгая проверка синтаксиса app.js современным парсером (esprima).

esprima 4 не знает optional chaining (`?.`) и nullish (`??`) из ES2020,
поэтому перед разбором они заменяются на эквиваленты без потери структуры
скобок: `?.` -> `.` (или `[` для `?.[`), `??` -> `||`. Проверяется именно
синтаксис и парность конструкций.

Запуск: python tools\\js_check_modern.py
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET = ROOT / "app" / "static" / "app.js"
OUT = ROOT / "tools" / "js_check_modern.txt"


def normalize(src: str) -> str:
    text = src.replace("?.[", "[")
    text = text.replace("?.(", "(")
    text = text.replace("?.", ".")
    text = text.replace("??=", "=")
    text = text.replace("??", "||")
    return text


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    lines = ["opt-chain=%d nullish=%d" % (src.count("?."), src.count("??"))]
    ok = True
    try:
        import esprima
    except Exception as exc:  # noqa: BLE001
        lines.append("esprima missing: %r" % (exc,))
        OUT.write_text("\n".join(lines), encoding="utf-8")
        print("\n".join(lines))
        return 1
    try:
        esprima.parseScript(normalize(src))
        lines.append("PARSE OK (%d bytes)" % len(src))
    except Exception as exc:  # noqa: BLE001
        ok = False
        lines.append("PARSE FAIL: %r" % (exc,))
    # Дополнительно: нет пустых заголовков функций и висящих блоков.
    orphans = [
        (index + 1, line.strip())
        for index, line in enumerate(src.splitlines())
        if re.match(r"^\s*function\s*\(", line)
    ]
    lines.append("orphan function headers: %s" % (orphans or "нет"))
    if orphans:
        ok = False
    # Сцены кинозала: место просмотра в истории и автопереход серий сериала.
    # Проверяем, что куски кода на месте: без них «Продолжить» и следующая
    # серия молча перестанут работать.
    required = (
        ('addEventListener("timeupdate"', "место просмотра по ходу фильма"),
        ("function cinemaWatchProgressStore", "запись секунды в историю"),
        ("function cinemaResumeRender", "кнопка «Продолжить» в шапке"),
        ("function cinemaResumePlay", "запуск с сохранённого места"),
        ("function cinemaNextEpisodeChoice", "выбор следующей серии"),
        ("function cinemaPlayNextEpisode", "автопереход на серию"),
        ('cinemaResumeBtn: $("cinema-resume-btn")', "кнопка привязана к разметке"),
        ("cinemaWatchHistoryRemember(item, choice, {", "история хранит место"),
        ("CINEMA_RESUME_MIN", "порог «Продолжить» (15 секунд)"),
        ("Number(video.currentTime)", "секунда берётся из плеера"),
        ("function cinemaPlaylistLabel", "подпись «Плейлист · N серий»"),
        ("function cinemaDetailsEpisodesRender", "список серий в деталях"),
        (
            'cinemaDetailsEpisodes: $("cinema-details-episodes")',
            "панель серий привязана к разметке",
        ),
        ("cinema-card-playlist", "бейдж плейлиста в карточке"),
    )
    missing = [label for needle, label in required if needle not in src]
    lines.append(
        "resume/episodes: %s" % (", ".join(missing) if missing else "все сцены на месте")
    )
    if missing:
        ok = False
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
