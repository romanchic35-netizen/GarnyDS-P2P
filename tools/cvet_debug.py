"""Отладка «Цветосброса»: печатает действия ботов и размеры рук."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

seats = [{"id": "p%d" % i, "name": "Бот %d" % (i + 1), "bot": True} for i in range(4)]
game = games.create_game("cvetosbros", {}, seats)
lines = []
for step in range(120):
    if game.finished:
        break
    seat = game.turn
    action = game.bot_action(seat)
    lines.append(
        "шаг %d: место %s, действие %s, руки %s, верх %s/%s, колода %d, ход %s"
        % (
            step,
            seat,
            action,
            game.counts_of_hands() if hasattr(game, "counts_of_hands") else [len(h) for h in game.hands],
            game.discard[-1]["color"],
            game.discard[-1]["value"],
            len(game.draw_pile),
            game.turn,
        )
    )
    try:
        game.act(seat, action)
    except games.GameError as exc:
        lines.append("  отказ: %s" % exc)
        break
print("\n".join(lines))
