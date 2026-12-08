"""Проверка «Козла»: правила, отдельные сценарии и полные прогоны ботов.

Запуск: python tools/kozel_smoke.py
"""
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402


def seats(count, level="medium"):
    return [
        {"id": "bot%d" % index, "name": "Бот %d" % index, "bot": True, "level": level}
        for index in range(count)
    ]


def new_game(players=2, options=None, level="medium", seed=1):
    random.seed(seed)
    return games.create_game("kozel", dict(options or {"target": "12"}), seats(players, level))


def setup(game, hands, deck=None, trump="S", attack=None, attacker=0, defender=1):
    """Ручная раскладка: руки, колода и заданный козырь."""
    game.hands = [list(hand) for hand in hands]
    game.deck = list(deck or [])
    game.trump = trump
    game.trump_card = ""
    game.trump_pos = -1
    game.trump_changed = False
    game.piles = [[] for _ in range(game.players)]
    game.round_points = [0] * game.players
    game.attack = list(attack or [])
    game.defense = []
    game.attacker = attacker
    game.defender = defender
    game.turn = attacker if not attack else defender
    game.phase = "attack" if not attack else "defend"
    game.trick_number = 1


# ------------------------------------------------------------------ карты
assert len(games.kozel_deck()) == 54
assert len(set(games.kozel_deck())) == 54
assert sum(games.kozel_points(card) for card in games.kozel_deck()) == 142
assert games.kozel_points("RJ") == 11 and games.kozel_points("AS") == 11
assert games.kozel_points("10H") == 10 and games.kozel_points("KC") == 4
assert games.kozel_points("9D") == 0 and games.kozel_points("2S") == 0
assert games.kozel_is_trump("AH", "H") and not games.kozel_is_trump("AH", "S")
assert games.kozel_is_trump("RJ", "D") and not games.kozel_is_trump("RJ", "S")
assert games.kozel_is_trump("2H", "R") and not games.kozel_is_trump("2H", "B")

# --------------------------------------------------------------- старшинство
assert games.kozel_beats("9S", "8S", "H")          # та же масть, старше значением
assert not games.kozel_beats("8S", "9S", "H")
assert games.kozel_beats("2H", "AS", "H")          # козырь бьёт любой некозырь
assert not games.kozel_beats("AS", "2H", "H")      # некозырь козырь не бьёт
assert not games.kozel_beats("9H", "9H", "S")      # равная карта не бьёт
assert games.kozel_beats("RJ", "AH", "S")          # некозырный джокер бьёт свой цвет
assert not games.kozel_beats("RJ", "AS", "S")      # чужой цвет не бьёт
assert games.kozel_beats("BJ", "2S", "S")          # козырный джокер — абсолютная карта
assert games.kozel_beats("RJ", "BJ", "H")          # козырный джокер бьёт даже джокера
assert not games.kozel_beats("RJ", "BJ", "B")      # некозырный джокер козырного не бьёт
assert games.kozel_beats("RJ", "2H", "R")          # козырный джокер при козыре-цвете


# ---------------------------------------------------------------- сценарии
# 1. Заход одной картой и полный отбой: карты стола уходят защитнику.
game = new_game(2)
setup(game, [["9H", "10H"], ["AS", "2C"]])
game.act(0, {"action": "play", "cards": ["9H"]})
assert game.phase == "defend" and game.turn == 1
assert game._covers(1) == {"AS": ["9H"]}
game.act(1, {"card": "AS"})
assert game.piles[1] == ["9H", "AS"], game.piles[1]
assert game.round_points[1] == 11, game.round_points
assert game.phase == "attack" and game.turn == 1
game.act(1, {"action": "play", "cards": ["2C"]})
assert game.phase == "defend" and game.turn == 0
game.act(0, {"action": "take"})
assert game.history, "раунд должен завершиться"
assert game.history[-1]["points"] == [10, 11], game.history[-1]
assert game.history[-1]["penalties"] == [4, 0], game.history[-1]
assert game.eyes == [4, 0], game.eyes

# 2. Заход двумя картами одного номинала и забор стола защитником.
game = new_game(2)
setup(game, [["9H", "9S", "4D"], ["2C", "3C", "5D", "6D"]])
game.act(0, {"action": "play", "cards": ["9H", "9S"]})
assert len(game.attack) == 2 and game.phase == "defend"
try:
    game.act(0, {"action": "play", "cards": ["4D"]})
except games.GameError:
    pass
else:
    raise AssertionError("повторный заход должен быть запрещён")
game.act(1, {"action": "take"})
assert len(game.piles[1]) == 4, game.piles[1]  # 2 карты стола + 2 карты доклада

# 3. Заход картами разных номиналов запрещён.
game = new_game(2)
setup(game, [["9H", "10S"], ["2C", "3C"]])
try:
    game.act(0, {"action": "play", "cards": ["9H", "10S"]})
except games.GameError:
    pass
else:
    raise AssertionError("разные номиналы в заходе запрещены")

# 4. Перевод на следующего игрока (3 места).
game = new_game(3)
setup(game, [["9H", "KC"], ["9S", "2D", "3D"], ["4S", "5S", "6S", "7S"]])
game.act(0, {"action": "play", "cards": ["9H"]})
assert game._transfer_cards(1) == ["9S"], game._transfer_cards(1)
game.act(1, {"action": "transfer", "card": "9S"})
assert game.defender == 2 and game.turn == 2 and len(game.attack) == 2

# 5. Джокером переводить нельзя.
game = new_game(3)
setup(game, [["RJ", "KC"], ["BJ", "2D", "3D"], ["4S", "5S", "6S", "7S"]], trump="H")
game.attack = [{"card": "RJ", "seat": 0}]
game.attacker = 0
game.defender = 1
game.turn = 1
game.phase = "defend"
assert "BJ" not in game._transfer_cards(1)
try:
    game.act(1, {"action": "transfer", "card": "BJ"})
except games.GameError:
    pass
else:
    raise AssertionError("перевод джокером запрещён")

# 6. Смена козыря: открытая карта уходит в руку ровно один раз за партию.
game = new_game(2)
game.deck = ["AH", "KS", "2C"]
game.trump = "H"
game.trump_card = "AH"
game.trump_pos = 0
game.trump_changed = False
assert game._draw_card() == "AH"
assert game.trump_changed and game.trump == "S" and game.trump_card == "KS"
assert game._draw_card() == "KS"
assert game.trump == "S" and game.trump_card == ""
assert game.trump_changed, "флаг смены козыря остаётся включённым"

# 7. Джокер в козыре: «цвет» даёт козырь-цвет, «next» пропускает джокера.
game = new_game(2, {"target": "12", "jokerTrump": "color"})
game.deck = ["RJ", "2C"]
game.joker_trump = "color"
game.trump_card = ""
game.trump_pos = -1
assert game._open_trump_card() == "RJ"
assert game.trump == "R", game.trump
game = new_game(2, {"target": "12", "jokerTrump": "next"})
game.deck = ["RJ", "9C", "2S"]
game.joker_trump = "next"
game.trump_card = ""
game.trump_pos = -1
assert game._open_trump_card() == "9C"
assert game.trump == "C", game.trump

# 8. Штрафы за раунд и удвоение ставки при ничьей лидеров.
assert games.Kozel._penalty_for(45) == 2
assert games.Kozel._penalty_for(30) == 4
assert games.Kozel._penalty_for(1) == 4
assert games.Kozel._penalty_for(0) == 6
game = new_game(2)
game.piles = [["AS", "10H"], ["AH", "10S"]]
game.stake = 1
game.eyes = [0, 0]
game.round_number = 1
game.history = []
game._finish_round()
assert game.history[-1]["tie"] is True
assert game.history[-1]["penalties"] == [0, 0]
assert game.stake == 2, game.stake

# 9. Обзор состояния отдаёт все поля, которые читает интерфейс.
game = new_game(2)
view = game.public(0)
for key in (
    "phase",
    "round",
    "trickNumber",
    "trump",
    "trumpTitle",
    "trumpCard",
    "trumpChanged",
    "lastTrumpChange",
    "jokerTrump",
    "deckLeft",
    "hand",
    "handLimit",
    "playable",
    "covers",
    "transferCards",
    "canTake",
    "attack",
    "defense",
    "freeTargets",
    "points",
    "piles",
    "eyes",
    "target",
    "stake",
    "history",
    "restriction",
):
    assert key in view, "в обзоре нет поля %s" % key
assert isinstance(view["covers"], dict)
assert isinstance(view["attack"], list)
assert isinstance(view["restriction"], dict) and view["restriction"].get("text")
assert view["handLimit"] == 6 and view["target"] == 12

# 10. Полные партии ботов на 2–4 местах и всех уровнях.
for players in (2, 3, 4):
    for level in ("easy", "medium", "hard"):
        random.seed(100 + players)
        game = games.create_game("kozel", {"target": "12"}, seats(players, level))
        steps = 0
        while not game.finished and steps < 6000:
            steps += 1
            seat = game.turn
            if seat is None:
                raise AssertionError("нет хода при незавершённой партии")
            action = game.bot_action(seat)
            if not action:
                raise AssertionError("бот не нашёл ход: %s, место %s" % (game.phase, seat))
            game.act(seat, action)
        assert game.finished, "партия не завершилась за %d шагов" % steps
        assert game.phase == "match_end"
        assert max(game.eyes) >= game.target
        print(
            "игроков=%d уровень=%s шагов=%d раундов=%d глазки=%s"
            % (players, level, steps, game.round_number, game.eyes)
        )

print("все проверки «Козла» пройдены")

