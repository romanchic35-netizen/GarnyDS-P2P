"""Дамп состояния каждой игры для места 0 (для написания UI)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "states_out.json"


def build(game_id: str, options: dict, players: int) -> dict:
    seats = [{"id": "me", "name": "Вы", "bot": False}]
    seats += [
        {"id": "b%d" % index, "name": "Бот %d" % index, "bot": True}
        for index in range(1, players)
    ]
    game = games.create_game(game_id, options, seats)
    steps = 0
    while not game.finished and game.turn not in (0, None) and steps < 200:
        seat = game.turn
        action = game.bot_action(seat)
        if not action:
            break
        game.act(seat, action)
        steps += 1
    return games.serialize(game, 0)


def main() -> int:
    plans = [
        ("tictactoe", {"size": "3"}, 2),
        ("chess", {}, 2),
        ("checkers", {}, 2),
        ("backgammon", {"variant": "long"}, 2),
        ("battleship", {}, 2),
        ("durak", {"mode": "podkidnoy"}, 2),
        ("cvetosbros", {}, 3),
        ("kozel", {"target": "8"}, 2),
    ]
    data = {}
    for plan in plans:
        try:
            data[plan[0]] = build(*plan)
        except Exception as exc:  # noqa: BLE001
            data[plan[0]] = {"error": "%s: %s" % (type(exc).__name__, exc)}
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for key, value in data.items():
        print(key, "->", sorted(value.keys()) if isinstance(value, dict) else value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
