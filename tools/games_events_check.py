"""Проверка счётчика событий стола: по нему клиент играет звук каждого хода.

Журнал партии наружу приходит окном из 6 строк и сам обрезается, поэтому его
длина не может служить счётчиком ходов. Сервер обязан отдавать в public()
поле `events`, которое растёт на каждое событие (ход, добор, взятие, итог).
Скрипт прогоняет ботов во всех играх и проверяет:

* поле `events` есть в состоянии для игрока и наблюдателя;
* значение одинаково для всех зрителей (не зависит от места);
* после каждого действия бота счётчик строго увеличивается — значит звук
  хода не потеряется;
* счётчик не уменьшается и не сбрасывается на новой раздаче.

Запуск: python tools/games_events_check.py
Отчёт: tools/games_events_check.txt
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "games_events_check.txt"
PLANS = [
    ("tictactoe", {"size": "3"}, 2),
    ("chess", {}, 2),
    ("checkers", {}, 2),
    ("backgammon", {"variant": "long"}, 2),
    ("backgammon", {"variant": "short"}, 2),
    ("battleship", {}, 2),
    ("durak", {"mode": "podkidnoy"}, 3),
    ("durak", {"mode": "transfer"}, 2),
    ("cvetosbros", {}, 4),
    ("kozel", {"style": "narodny", "target": "6"}, 3),
    ("poker", {"mode": "holdem"}, 2),
]
MAX_STEPS = 60

lines: list[str] = []
failed = 0


def report(text: str, ok: bool = True) -> None:
    global failed
    if not ok:
        failed += 1
    lines.append(("ОК   " if ok else "FAIL ") + text)
    print(lines[-1], flush=True)


def seats_for(players: int, level: str = "medium") -> list:
    labels = {"easy": "Лёгкий", "medium": "Средний", "hard": "Сложный"}
    label = labels.get(level, "Средний")
    return [
        {
            "id": "p%d" % index,
            "name": "Бот %d [%s]" % (index + 1, label),
            "bot": True,
            "level": level,
        }
        for index in range(players)
    ]


def next_action(game, players: int):
    """Действие бота: между раздачами очередь хода может быть не задана."""

    seat = game.turn
    candidates = [int(seat)] if seat is not None else list(range(players))
    for candidate in candidates:
        action = game.bot_action(candidate)
        if action:
            return candidate, action
    return None, None


def run_plan(game_id: str, options: dict, players: int) -> bool:
    tag = "%s%s/%d" % (game_id, "" if not options else " " + str(options), players)
    game = games.create_game(game_id, options, seats_for(players))
    view = game.public(0)
    if "events" not in view:
        report("%s: в public() нет поля events" % tag, False)
        return False
    first = int(view.get("events") or 0)
    if first < 1:
        report("%s: счётчик событий стартует с %d (ожидали >= 1)" % (tag, first), False)
    events = first
    silent = 0
    steps = 0
    while not game.finished and steps < MAX_STEPS:
        seat, action = next_action(game, players)
        if not action:
            report("%s: бот не нашёл действие на шаге %d" % (tag, steps), False)
            return False
        game.act(seat, action)
        steps += 1
        after = game.public(0)
        spectator = game.public(None)
        if "events" not in after or "events" not in spectator:
            report("%s: поле events пропало после хода %d" % (tag, steps), False)
            return False
        if int(after["events"]) != int(spectator["events"]):
            report(
                "%s: events зависит от зрителя (%s и %s)"
                % (tag, after["events"], spectator["events"]),
                False,
            )
            return False
        now = int(after["events"])
        if now < events:
            report("%s: events уменьшился (%d -> %d)" % (tag, events, now), False)
            return False
        if now == events:
            silent += 1
        events = now
    report(
        "%s: %d шагов, events %d -> %d, шагов без события: %d%s"
        % (tag, steps, first, events, silent, "" if game.finished else " (партия не закончена)"),
        steps > 0 and silent == 0,
    )
    return steps > 0 and silent == 0


def main() -> int:
    report("=== Счётчик событий стола (звук на каждый ход) ===")
    for game_id, options, players in PLANS:
        try:
            run_plan(game_id, options, players)
        except Exception as exc:  # noqa: BLE001
            report("%s: исключение %s: %s" % (game_id, type(exc).__name__, exc), False)
    report("ИТОГ: %s" % ("всё ок" if not failed else "ошибок %d" % failed), not failed)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())

