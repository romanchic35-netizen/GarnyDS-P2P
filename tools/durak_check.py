"""Проверка логики «Дурака»: раздача, козырь внизу колоды, лимиты отбоя и боты.

Запуск: python tools/durak_check.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "durak_check.txt"
lines: list[str] = []
problems: list[str] = []


def log(text: str) -> None:
    lines.append(text)
    print(text, flush=True)


def fail(text: str) -> None:
    problems.append(text)
    log("ОШИБКА: " + text)


def seats_for(players: int) -> list:
    return [
        {"id": "p%d" % index, "name": "Игрок %d" % (index + 1), "bot": True}
        for index in range(players)
    ]


def all_cards(game: games.Durak) -> list:
    cards: list = []
    for hand in game.hands:
        cards.extend(hand)
    cards.extend(game.deck)
    for pair in game.table:
        cards.append(pair["attack"])
        if pair.get("defend"):
            cards.append(pair["defend"])
    return cards


def check_deal(game: games.Durak, tag: str) -> None:
    total_cards = 52 if game.players > 4 else 36
    expected_deck = total_cards - 6 * game.players
    if len(game.deck) != expected_deck:
        fail("%s: в колоде %d карт вместо %d" % (tag, len(game.deck), expected_deck))
    if game.trump_card != game.deck[-1]:
        fail("%s: козырь %s не лежит внизу колоды (%s)" % (tag, game.trump_card, game.deck[-1:]))
    for seat, hand in enumerate(game.hands):
        if len(hand) != 6:
            fail("%s: у места %d %d карт вместо 6" % (tag, seat, len(hand)))
        if game.trump_card in hand:
            fail("%s: козырная карта %s попала в руку места %d" % (tag, game.trump_card, seat))
    cards = all_cards(game)
    if len(cards) != total_cards or len(set(cards)) != total_cards:
        fail(
            "%s: набор карт повреждён (%d карт, %d уникальных, ожидалось %d)"
            % (tag, len(cards), len(set(cards)), total_cards)
        )
    if len(game.ranks) != total_cards // 4:
        fail("%s: в колоде %d достоинств вместо %d" % (tag, len(game.ranks), total_cards // 4))
    trumps = [
        (game.ranks.index(games.split_card(card)[0]), seat)
        for seat, hand in enumerate(game.hands)
        for card in hand
        if games.split_card(card)[1] == game.trump
    ]
    if trumps and min(trumps)[1] != game.attacker:
        fail("%s: первым ходит место %d, а младший козырь у места %d" % (tag, game.attacker, min(trumps)[1]))
    if game.attacker == game.defender:
        fail("%s: атакующий и защищающийся совпали" % tag)
    order = game._draw_order()
    if order[-1] != game.defender:
        fail("%s: защищающийся добирает не последним (%s)" % (tag, order))
    if sorted(order) != list(range(game.players)):
        fail("%s: порядок добора неполный (%s)" % (tag, order))


def play_one(players: int, mode: str, index: int) -> None:
    tag = "%s/%d игроков/партия %d" % (mode, players, index)
    game = games.create_game("durak", {"mode": mode}, seats_for(players))
    check_deal(game, tag)
    steps = 0
    while not game.finished and steps < 8000:
        seat = game.turn
        if seat is None:
            fail("%s: ход не принадлежит никому" % tag)
            return
        expected = game.BOUT_FIRST if game.rounds_done == 0 else game.BOUT_NEXT
        limit = min(expected, game.defender_cards)
        if len(game.table) > max(1, limit):
            fail("%s: на столе %d карт при лимите %d" % (tag, len(game.table), limit))
            return
        if game.deck and len(game.deck) == 1 and game.deck[0] != game.trump_card:
            fail("%s: последняя карта колоды %s, а козырь %s" % (tag, game.deck[0], game.trump_card))
        action = game.bot_action(seat)
        if not action:
            fail(
                "%s: бот места %d не нашёл хода (рука %s, стол %s, атака %s, защита %s)"
                % (tag, seat, game.hands[seat], game.table, game.attacker, game.defender)
            )
            log("лог: " + " | ".join(game.log[-4:]))
            return
        try:
            game.act(seat, action)
        except games.GameError as exc:
            fail(
                "%s: отказ на действии %s — %s (стол %s, места: ход %s, атака %s, защита %s, руки %s)"
                % (tag, action, exc, game.table, game.turn, game.attacker, game.defender, game.hands)
            )
            log("лог: " + " | ".join(game.log[-4:]))
            return
        steps += 1
        if not game.finished and game.attacker == game.defender:
            fail("%s: атакующий и защищающийся совпали (%d)" % (tag, game.attacker))
            log("лог: " + " | ".join(game.log[-4:]))
            return
    if not game.finished:
        fail(
            "%s: партия не завершилась за %d шагов (коны %d, колода %d, ушли %s, руки %s)"
            % (tag, steps, game.rounds_done, len(game.deck), game.out, [len(h) for h in game.hands])
        )
        log("лог: " + " | ".join(game.log[-6:]))
        return
    if not game.result:
        fail("%s: пустой итог партии" % tag)
    if game.trump_card in game.deck:
        fail("%s: козырь так и остался в колоде" % tag)


def main() -> int:
    total = 0
    for players in (2, 3, 4, 5, 6):
        party_count = 60 if players <= 4 else 40
        for mode in ("podkidnoy", "transfer"):
            for index in range(1, party_count + 1):
                play_one(players, mode, index)
                total += 1
    log("сыграно партий: %d" % total)
    log("ИТОГ: %s" % ("ошибок нет" if not problems else "найдено проблем: %d" % len(problems)))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
