"""Временная проверка логики нард (длинные и короткие).

Запуск: python tools/bg_logic_check.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

results: list[str] = []
failures = 0


def check(name: str, condition: bool, extra: str = "") -> None:
    global failures
    if condition:
        results.append("ok   %s" % name)
    else:
        failures += 1
        results.append("FAIL %s %s" % (name, extra))


def make(variant: str):
    seats = [
        {"id": "p0", "name": "Игрок 1", "bot": False},
        {"id": "p1", "name": "Игрок 2", "bot": False},
    ]
    game = games.create_game("backgammon", {"variant": variant}, seats)
    game.rng.seed(7)
    return game


def clean(game, points, bar=(0, 0), off=(0, 0), dice=(1,), first=False) -> None:
    game.points = list(points)
    game.bar = [int(bar[0]), int(bar[1])]
    game.off = [int(off[0]), int(off[1])]
    game.dice = list(dice)
    game.rolled = list(dice)
    game.doubles = len(set(dice)) == 1 and len(dice) > 1
    game.head_used = [0, 0]
    game.first_roll = first
    game.turn = 0
    game.finished = False


def empty() -> list:
    return [0] * 24


def main() -> int:
    long_game = make("long")
    check("длинные: 15 на голове у места 0", long_game.points[0] == 15)
    check("длинные: 15 на голове у места 1", long_game.points[12] == -15)
    check("длинные: дом 0 = пункты 19-24", sorted(long_game._home_points(0)) == list(range(18, 24)))
    check("длинные: дом 1 = пункты 7-12", sorted(long_game._home_points(1)) == list(range(6, 12)))

    short_game = make("short")
    layout = {23: 2, 12: 5, 7: 3, 5: 5, 0: -2, 11: -5, 16: -3, 18: -5}
    check(
        "короткие: классическая расстановка 2-5-3-5",
        all(short_game.points[index] == value for index, value in layout.items())
        and sum(abs(value) for value in short_game.points) == 30,
    )
    check("короткие: дом 0 = пункты 1-6", sorted(short_game._home_points(0)) == list(range(0, 6)))
    check("короткие: дом 1 = пункты 19-24", sorted(short_game._home_points(1)) == list(range(18, 24)))

    points = empty()
    points[0] = 4
    points[4] = 2
    clean(long_game, points, dice=(4,))
    moves = long_game._moves(0)
    check(
        "длинные: своя шашка накрывает свои шашки",
        any(m["from"] == 0 and m["to"] == 4 for m in moves),
        str(moves),
    )

    points = empty()
    points[23] = 1
    points[20] = -1
    points[10] = -5
    clean(short_game, points, dice=(3,))
    moves = short_game._moves(0)
    check("короткие: блот соперника доступен для удара", any(m["to"] == 20 for m in moves), str(moves))
    short_game.act(0, {"from": 23, "to": 20})
    check("короткие: шашка соперника ушла на бар", short_game.bar[1] == 1)
    check("короткие: своя шашка встала на пункт", short_game.points[20] == 1)

    points = empty()
    points[12] = 5
    points[23] = 1
    clean(short_game, points, bar=(2, 0), dice=(2,))
    moves = short_game._moves(0)
    check("короткие: с бара только ввод", bool(moves) and all(m["from"] == -1 for m in moves), str(moves))
    check("короткие: ввод на пункт 23 при кубике 2", bool(moves) and moves[0]["to"] == 22, str(moves))
    clean(short_game, points, bar=(2, 0), dice=(2,))
    short_game.act(0, {"from": -1, "to": 22})
    check("короткие: бар уменьшился", short_game.bar[0] == 1)

    points = empty()
    points[0] = 1
    points[5] = 1
    clean(long_game, points, dice=(2, 2, 2, 2))
    best = long_game._best_usage(0, (long_game.points, long_game.bar, long_game.off), [2, 2, 2, 2], 0, {})
    check("дубли: используются все четыре хода", best == 4, "best=%d" % best)

    points = empty()
    points[0] = 1
    clean(short_game, points, off=(14, 15), dice=(2, 3))
    moves = short_game._moves(0)
    check(
        "правило максимума: играется больший кубик",
        bool(moves) and all(m["die"] == 3 for m in moves),
        str(moves),
    )

    points = empty()
    points[5] = 1
    points[4] = 1
    clean(short_game, points, off=(13, 15), dice=(6,))
    moves = short_game._moves(0)
    check("сброс: точное число разрешено", any(m["from"] == 5 and m["to"] == 24 for m in moves), str(moves))
    check(
        "сброс: дальняя шашка не даёт снять ближнюю",
        not any(m["from"] == 4 and m["to"] == 24 for m in moves),
        str(moves),
    )
    points = empty()
    points[5] = 1
    points[10] = 1
    clean(short_game, points, off=(13, 15), dice=(6,))
    moves = short_game._moves(0)
    check("сброс: нельзя, пока шашки не все в доме", not any(m["to"] == 24 for m in moves), str(moves))

    points = empty()
    points[0] = 3
    clean(long_game, points, off=(12, 15), dice=(1, 2))
    long_game.act(0, {"from": 0, "to": 1})
    check("длинные: с головы снята одна шашка", long_game.head_used[0] == 1)
    if long_game.turn == 0:
        moves = long_game._moves(0)
        check("длинные: вторую шашку с головы брать нельзя", all(m["from"] != 0 for m in moves), str(moves))
    else:
        check("длинные: вторую шашку с головы брать нельзя", True)

    points = empty()
    points[0] = 4
    clean(long_game, points, off=(11, 15), dice=(3, 3, 3, 3), first=True)
    long_game.doubles = True
    check("длинные: первый дубль 3-3 даёт две шашки с головы", long_game._head_limit(0) == 2)
    clean(long_game, points, off=(11, 15), dice=(5, 5, 5, 5), first=True)
    long_game.doubles = True
    check("длинные: первый дубль 5-5 даёт одну шашку с головы", long_game._head_limit(0) == 1)

    points = empty()
    for index in range(1, 7):
        points[index] = 1
    points[0] = 1
    points[20] = -15
    check("длинные: забор из 6 подряд запрещён", long_game._wall_forbidden(0, points) is True)
    points[20] = 0
    points[9] = -15
    check("длинные: забор допустим, если соперник уже впереди", long_game._wall_forbidden(0, points) is False)

    for variant in ("long", "short"):
        seats = [
            {"id": "b0", "name": "Бот 1", "bot": True},
            {"id": "b1", "name": "Бот 2", "bot": True},
        ]
        game = games.create_game("backgammon", {"variant": variant}, seats)
        game.rng.seed(11)
        steps = 0
        ok = True
        while not game.finished and steps < 4000:
            seat = game.turn
            action = game.bot_action(seat)
            if not action:
                ok = False
                break
            try:
                game.act(seat, action)
            except games.GameError:
                ok = False
                break
            steps += 1
        check(
            "автомат (%s): партия доиграна" % variant,
            ok and game.finished and steps < 4000,
            "шагов=%d итог=%s" % (steps, game.result or "—"),
        )
        check(
            "автомат (%s): выведены все 15 шашек" % variant,
            game.finished and game.off[int(game.winner)] == 15,
            str(game.off),
        )

    text = "\n".join(results)
    print(text)
    (ROOT / "tools" / "bg_logic_report.txt").write_text(text + "\n", encoding="utf-8")
    print("ИТОГ: %s (%d проверок)" % ("ок" if not failures else "ошибки: %d" % failures, len(results)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
