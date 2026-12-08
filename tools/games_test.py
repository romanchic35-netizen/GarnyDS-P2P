"""Автопрогон всех восьми игр: боты играют сами, проверяется отсутствие сбоев.

Запуск: python tools/games_test.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "games_test.txt"
lines: list[str] = []


def log(text: str) -> None:
    lines.append(text)
    print(text, flush=True)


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


def run_game(game_id: str, options: dict, players: int, level: str = "medium") -> bool:
    try:
        game = games.create_game(game_id, options, seats_for(players, level))
    except Exception as exc:  # noqa: BLE001
        log("%s[%s]: не создалась — %s: %s" % (game_id, level, type(exc).__name__, exc))
        return False
    started = time.time()
    steps = 0
    while not game.finished and steps < 6000:
        seat = game.turn
        if seat is None:
            log("%s[%s]: ход никому не принадлежит, finished=%s" % (game_id, level, game.finished))
            return False
        try:
            action = game.bot_action(seat)
        except Exception as exc:  # noqa: BLE001
            log("%s[%s]: сбой бота (%s) — %s" % (game_id, level, seat, exc))
            return False
        if not action:
            log("%s[%s]: бот места %s не вернул действие" % (game_id, level, seat))
            return False
        try:
            game.act(seat, action)
        except games.GameError as exc:
            log("%s[%s]: отказ на действии %s — %s" % (game_id, level, action, exc))
            return False
        except Exception as exc:  # noqa: BLE001
            log(
                "%s[%s]: исключение на действии %s — %s: %s"
                % (game_id, level, action, type(exc).__name__, exc)
            )
            return False
        steps += 1
        for viewer in list(range(players)) + [-1]:
            try:
                json.dumps(game.public(viewer), ensure_ascii=False)
            except Exception as exc:  # noqa: BLE001
                log("%s[%s]: состояние для места %s не сериализуется — %s" % (game_id, level, viewer, exc))
                return False
    spent = time.time() - started
    if not game.finished:
        log("%s[%s]: не доиграна за %d шагов (ход %s)" % (game_id, level, steps, game.turn))
        return False
    log(
        "%s[%s]: завершена за %d шагов, %.1f с — %s"
        % (game_id, level, steps, spent, game.result or "без результата")
    )
    return True


def run_poker(mode: str, players: int, level: str, hands: int = 5) -> bool:
    """Кэш-игра: проверяем несколько раздач, фишки и приватность карт."""

    try:
        game = games.create_game("poker", {"mode": mode}, seats_for(players, level))
    except Exception as exc:  # noqa: BLE001
        log("poker/%s[%s/%d]: не создалась — %s: %s" % (mode, level, players, type(exc).__name__, exc))
        return False
    started = time.time()
    base_total = sum(game.stacks) + game.pot
    steps = 0
    played = 0
    while played < hands and steps < 4000:
        if game.finished:
            # Партия закончилась: за столом остался один игрок (остальные
            # выбыли с нулевым стеком) — дальше раздач не будет.
            log(
                "poker/%s[%s/%d]: партия завершена после %d раздач — %s"
                % (mode, level, players, played, game.result or "без результата")
            )
            break
        acted = False
        for seat in range(players):
            try:
                action = game.bot_action(seat)
            except Exception as exc:  # noqa: BLE001
                log("poker/%s[%s/%d]: сбой бота (%s) — %s" % (mode, level, players, seat, exc))
                return False
            if not action:
                continue
            try:
                game.act(seat, action)
            except Exception as exc:  # noqa: BLE001
                log(
                    "poker/%s[%s/%d]: отказ на действии %s — %s"
                    % (mode, level, players, action, exc)
                )
                return False
            acted = True
            steps += 1
            break
        if not acted:
            log("poker/%s[%s/%d]: нет действий (улица %s)" % (mode, level, players, game.street))
            return False
        total = sum(game.stacks) + game.pot
        diff = total - base_total
        if diff < 0 or diff % game.START_STACK != 0:
            log("poker/%s[%s/%d]: фишки не сходятся (%d против %d)" % (mode, level, players, total, base_total))
            return False
        for viewer in list(range(players)) + [-1]:
            try:
                json.dumps(game.public(viewer), ensure_ascii=False)
            except Exception as exc:  # noqa: BLE001
                log("poker/%s[%s/%d]: состояние %s не сериализуется — %s" % (mode, level, players, viewer, exc))
                return False
        if game.street in ("showdown", "hand-over"):
            played += 1
    spent = time.time() - started
    if played < hands and not game.finished:
        log("poker/%s[%s/%d]: не сыграно %d раздач (улица %s)" % (mode, level, players, hands, game.street))
        return False
    log(
        "poker/%s[%s/%d]: %d раздач за %d шагов, %.1f с"
        % (mode, level, players, played, steps, spent)
    )
    return True


def main() -> int:
    plans = [
        ("tictactoe", {"size": "3"}, 2),
        ("tictactoe", {"size": "10"}, 2),
        ("chess", {}, 2),
        ("checkers", {}, 2),
        ("backgammon", {"variant": "long"}, 2),
        ("backgammon", {"variant": "short"}, 2),
        ("battleship", {}, 2),
        ("durak", {"mode": "podkidnoy"}, 3),
        ("durak", {"mode": "transfer"}, 2),
        ("durak", {"mode": "podkidnoy"}, 5),
        ("durak", {"mode": "transfer"}, 6),
        ("cvetosbros", {}, 2),
        ("cvetosbros", {}, 4),
        ("cvetosbros", {}, 8),
        ("kozel", {"style": "narodny", "target": "6"}, 2),
        ("kozel", {"style": "narodny", "target": "6"}, 3),
        ("kozel", {"style": "narodny", "target": "6"}, 4),
        ("kozel", {"style": "classic", "target": "6"}, 2),
        ("kozel", {"style": "classic", "target": "6"}, 3),
        ("kozel", {"style": "classic", "target": "6"}, 4),
        ("kozel", {"style": "full", "target": "6"}, 2),
        ("kozel", {"style": "full", "target": "6"}, 3),
        ("kozel", {"style": "full", "target": "6"}, 4),
    ]
    results = [run_game(*plan) for plan in plans]
    # Три уровня сложности: лёгкий и сложный прогоняем на каждой игре
    # (шахматы на сложном уровне считают долго — для них достаточно лёгкого).
    level_plans = [
        ("tictactoe", {"size": "3"}, 2, "easy"),
        ("tictactoe", {"size": "10"}, 2, "hard"),
        ("chess", {}, 2, "easy"),
        ("checkers", {}, 2, "easy"),
        ("checkers", {}, 2, "hard"),
        ("backgammon", {"variant": "short"}, 2, "easy"),
        ("backgammon", {"variant": "long"}, 2, "hard"),
        ("battleship", {}, 2, "easy"),
        ("battleship", {}, 2, "hard"),
        ("durak", {"mode": "transfer"}, 3, "easy"),
        ("durak", {"mode": "podkidnoy"}, 3, "hard"),
        ("cvetosbros", {}, 4, "easy"),
        ("cvetosbros", {}, 4, "hard"),
        ("kozel", {"style": "narodny", "target": "6"}, 4, "easy"),
        ("kozel", {"style": "classic", "target": "6"}, 3, "medium"),
        ("kozel", {"style": "full", "target": "6"}, 4, "hard"),
    ]
    results += [run_game(*plan) for plan in level_plans]
    poker_results = [
        run_poker(mode, players, level)
        for mode in ("holdem", "omaha", "draw")
        for level in ("easy", "medium", "hard")
        for players in (2, 5)
    ]
    # Восемь мест — самый широкий стол (в 5-card draw колода почти исчерпана).
    poker_results += [
        run_poker(mode, 8, "medium", hands=3) for mode in ("holdem", "omaha", "draw")
    ]
    catalog = games.catalog()
    log("каталог: %d игр (%s)" % (len(catalog), ", ".join(item["id"] for item in catalog)))
    ok = all(results) and all(poker_results) and len(catalog) == 9
    log("ИТОГ: %s" % ("все игры работают" if ok else "есть проблемы"))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
