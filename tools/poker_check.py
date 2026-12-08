"""Проверка покера: комбинации, сайд-поты, приватность, обмен, выбывание, стол на 8 мест.

Запуск: python tools/poker_check.py
Отчёт: tools/poker_check.txt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "poker_check.txt"
lines: list[str] = []
problems: list[str] = []


def log(text: str) -> None:
    lines.append(text)
    print(text, flush=True)


def fail(text: str) -> None:
    problems.append(text)
    log("ОШИБКА: " + text)


def expect(condition: bool, text: str) -> None:
    if condition:
        log("ОК   " + text)
    else:
        fail(text)


def seats(players: int, level: str = "medium") -> list:
    return [
        {
            "id": "p%d" % index,
            "name": "Бот %d [%s]" % (index + 1, games.BaseGame.BOT_LEVELS[level]),
            "bot": True,
            "level": level,
        }
        for index in range(players)
    ]


def make(mode: str = "holdem", players: int = 3, level: str = "medium") -> games.Poker:
    return games.create_game("poker", {"mode": mode}, seats(players, level))  # type: ignore[return-value]


def check_combinations() -> None:
    log("--- Комбинации ---")
    royal = games.poker_score5(["AS", "KS", "QS", "JS", "10S"])
    quads = games.poker_score5(["AH", "AD", "AC", "AS", "KH"])
    full = games.poker_score5(["AH", "AD", "AC", "KH", "KD"])
    flush = games.poker_score5(["2H", "4H", "6H", "8H", "10H"])
    straight = games.poker_score5(["2H", "3D", "4C", "5S", "6H"])
    trips = games.poker_score5(["AH", "AD", "AC", "KH", "QD"])
    two = games.poker_score5(["AH", "AD", "KC", "KS", "QH"])
    pair = games.poker_score5(["AH", "AD", "KC", "QS", "JH"])
    high = games.poker_score5(["AH", "KD", "QC", "JS", "9H"])
    order = [royal, quads, full, flush, straight, trips, two, pair, high]
    expect(
        all(order[index] > order[index + 1] for index in range(len(order) - 1)),
        "категории по старшинству",
    )
    names = [games.poker_category_name(score) for score in order]
    expect(
        names
        == [
            "стрит-флеш",
            "каре",
            "фулл-хаус",
            "флеш",
            "стрит",
            "сет",
            "две пары",
            "пара",
            "старшая карта",
        ],
        "названия комбинаций",
    )
    wheel = games.poker_score5(["AC", "2D", "3S", "4H", "5C"])
    six_high = games.poker_score5(["2C", "3D", "4S", "5H", "6C"])
    expect(games.poker_category(wheel) == 4, "A-2-3-4-5 — стрит")
    expect(wheel < six_high, "колесо младше стрита до шестёрки")
    kickers = games.poker_score5(["AH", "AD", "KS", "QH", "JC"]) > games.poker_score5(
        ["AS", "AC", "KH", "QD", "10C"]
    )
    expect(kickers, "кикеры решают при равной паре")
    two_pair_kicker = games.poker_score5(["AH", "AD", "KC", "KS", "QH"]) > games.poker_score5(
        ["AS", "AC", "KH", "KD", "JH"]
    )
    expect(two_pair_kicker, "кикер решает при двух парах")
    expect(len(games.POKER_COMBO_TABLE) == 9, "таблица комбинаций для правил заполнена")


def check_omaha() -> None:
    log("--- Омаха: ровно 2 карманные + 3 общие ---")
    score, cards = games.poker_best_hand(
        ["AS", "KS", "2D", "3C"], ["QS", "JS", "10S", "2H", "3H"], "omaha"
    )
    expect(games.poker_category(score) == 8, "омаха собирает стрит-флеш из 2+3")
    expect(score > 0, "омаха: карты %s" % " ".join(cards))
    score2, _cards2 = games.poker_best_hand(
        ["AH", "AD", "AC", "2S"], ["AS", "KD", "KH", "7C", "8D"], "omaha"
    )
    expect(
        games.poker_category_name(score2) == "фулл-хаус",
        "омаха не берёт три карты из руки (фулл-хаус вместо каре)",
    )
    hole_only = games.poker_best_score(
        ["AS", "KS", "QS", "JS"], ["2H", "3D", "4C", "5H", "6D"], "omaha"
    )
    expect(games.poker_category(hole_only) <= 5, "омаха не собирает флеш только из руки")


def check_deal(mode: str, players: int = 4) -> None:
    log("--- Раздача: %s, %d мест ---" % (games.POKER_MODE_LABELS[mode], players))
    game = make(mode, players)
    hole = 4 if mode == "omaha" else (5 if mode == "draw" else 2)
    expect(all(len(hand) == hole for hand in game.hands), "по %d карт на руки" % hole)
    expect(len(game.board) == 0, "борд пуст на префлопе")
    expect(game.street == "preflop", "улица префлоп")
    dealt = [card for hand in game.hands for card in hand] + list(game.deck)
    expect(len(dealt) == len(set(dealt)), "карты в раздаче не повторяются")
    if mode == "draw":
        expect(game.pot == game.ANTE * players, "анте собрано в банк")
        expect(all(bet == 0 for bet in game.bets), "в 5-card draw нет блайндов")
    else:
        expect(game.sb is not None and game.bb is not None, "назначены блайнды")
        expect(
            game.sb != game.bb and game.dealer not in (game.sb, game.bb),
            "дилер и блайнды на разных местах",
        )
        expect(game.bets[game.sb] == game.SMALL_BLIND, "малый блайнд 10")
        expect(game.bets[game.bb] == game.BIG_BLIND, "большой блайнд 20")
        expect(game.pot == game.SMALL_BLIND + game.BIG_BLIND, "банк префлопа = блайнды")
    expect(game.turn is not None and game.turn != game.dealer, "первым говорит не дилер")
    expect(len(game.deck) >= 8, "в колоде остались карты (%d)" % len(game.deck))


def check_heads_up() -> None:
    log("--- Хедз-ап ---")
    game = make("holdem", 2)
    expect(game.sb == game.dealer, "в хедз-апе дилер — малый блайнд")
    expect(game.bb == (game.dealer + 1) % 2, "большой блайнд у соперника")
    expect(game.turn == game.dealer, "первым на префлопе говорит дилер (SB)")


def check_privacy() -> None:
    log("--- Приватность ---")
    game = make("holdem", 3)
    view = game.public(0)
    expect(isinstance(view.get("hand"), list) and len(view["hand"]) == 2, "свои карты видны")
    rivals = view.get("rivals") or []
    expect(len(rivals) == 2, "у соперников есть описания мест")
    expect(all("hole" not in rival for rival in rivals), "чужих карт в данных соперников нет")
    text = json.dumps(view, ensure_ascii=False)
    leaked = [card for seat in (1, 2) for card in game.hands[seat] if card in text]
    expect(not leaked, "карты соперников не попадают в состояние (%s)" % (" ".join(leaked) or "нет"))
    guest = game.public(None)
    expect(guest.get("hand") == [], "наблюдатель не видит карманных карт")
    expect(
        all(not rival.get("revealed") for rival in guest.get("rivals") or []),
        "наблюдатель не видит вскрытых карт до showdown",
    )


def check_bust() -> None:
    log("--- Выбывание вместо докупки ---")
    game = make("holdem", 3)
    game.hand_active = False
    game.street = "river"
    game.folded = [False, False, False]
    game.committed = [100, 100, 100]
    game.stacks = [0, 200, 200]
    game.pot = 300
    game.hands = [["2C", "3D"], ["AS", "AH"], ["KS", "KH"]]
    game.board = ["AC", "7D", "8C", "9H", "JC"]
    game._showdown()
    expect(game.out[0] is True, "нулевой стек помечен выбывшим")
    expect(
        any(item["seat"] == 0 and item["status"] == "defeat" for item in game.busts),
        "выбывание записано со статусом defeat",
    )
    expect(game.finished is False, "при двух живых местах партия продолжается")
    view = game.public(0)
    expect(view.get("youOut") is True, "выбывший видит свой статус")
    expect(view.get("canBuyin") is False, "докупки нет")
    try:
        game.act(0, {"buyin": True})
        fail("докупка должна отклоняться")
    except games.GameError:
        log("ОК   докупка отклонена")
    try:
        game.act(0, {"next-hand": True})
        fail("выбывший не должен начинать раздачу")
    except games.GameError:
        log("ОК   выбывший не начинает новую раздачу")
    game.act(1, {"next-hand": True})
    expect(game.hand_no == 2, "живой игрок начал новую раздачу")
    expect(game.hands[0] == [], "выбывшее место не получает карт")
    expect(len(game.hands[1]) == 2, "живое место получило карманные карты")
    expect(game.turn in (1, 2), "ход у одного из живых мест (%s)" % game.turn)


def check_bust_finish() -> None:
    log("--- Хедз-ап: партия завершается выбыванием ---")
    game = make("holdem", 2)
    game.hand_active = False
    game.street = "river"
    game.folded = [False, False]
    game.committed = [100, 100]
    game.stacks = [0, 100]
    game.pot = 200
    game.hands = [["2C", "3D"], ["AS", "AH"]]
    game.board = ["AC", "7D", "8C", "9H", "JC"]
    game._showdown()
    expect(game.out[0] is True, "проигравший раздачу выбыл")
    expect(game.finished is True, "партия завершена: осталось одно место")
    expect(game.winner == 1, "победитель — второй игрок")
    loser = game.public(0)
    expect(loser.get("canNext") is False, "выбывший не начинает раздачу")
    expect(loser.get("finished") is True, "выбывший видит завершение партии")
    try:
        game.act(1, {"next-hand": True})
        fail("после завершения партии раздача не начинается")
    except games.GameError:
        log("ОК   новая раздача после победы отклонена")
    expect(game.public(None).get("youOut") is False, "наблюдатель не считается выбывшим")


def check_bust_uncontested() -> None:
    log("--- Выбывание без вскрытия ---")
    game = make("holdem", 3)
    game.hand_active = True
    game.street = "preflop"
    game.folded = [False, True, True]
    game.stacks = [0, 500, 500]
    game.pot = 0
    game._award_uncontested(0)
    expect(game.out[0] is True, "нулевой стек после паса соперников — выбывание")
    expect(game.finished is False, "при двух живых местах игра продолжается")
    expect(all(not item for item in game.out[1:]), "живые места не помечены выбывшими")


def check_errors() -> None:
    log("--- Проверка ошибок ---")
    game = make("holdem", 3)
    seat = int(game.turn)
    other = (seat + 1) % 3
    try:
        game.act(other, {"call": True})
        fail("ход не в очередь должен отклоняться")
    except games.GameError:
        log("ОК   ход не в очередь отклонён")
    try:
        game.act(seat, {"check": True})
        fail("чек при ставке должен отклоняться")
    except games.GameError:
        log("ОК   чек при ставке отклонён")
    try:
        game.act(seat, {"raise": 5})
        fail("слишком маленький рейз должен отклоняться")
    except games.GameError:
        log("ОК   маленький рейз отклонён")


def check_side_pots() -> None:
    log("--- Сайд-поты ---")
    game = make("holdem", 3)
    game.hand_active = False
    game.folded = [False, False, False]
    game.committed = [100, 300, 300]
    game.stacks = [0, 0, 0]
    game.pot = 700
    game.hands = [["AS", "AH"], ["KS", "KH"], ["2S", "2H"]]
    game.board = ["AC", "KD", "7C", "8D", "9S"]
    game.street = "river"
    game._showdown()
    expect(game.stacks[0] == 300, "короткий стек забирает основной банк (300)")
    expect(game.stacks[1] == 400, "второй по ставке забирает сайд-пот (400)")
    expect(game.stacks[2] == 0, "проигравший сайд-пот ничего не получает")
    expect(game.pot == 0, "банк обнулён после вскрытия")


def check_split() -> None:
    log("--- Сплит-пот ---")
    game = make("holdem", 2)
    game.hand_active = False
    game.folded = [False, False]
    game.committed = [200, 200]
    game.stacks = [0, 0]
    game.pot = 400
    game.hands = [["2C", "3D"], ["4C", "5D"]]
    game.board = ["AS", "KS", "QS", "JS", "10S"]
    game.street = "river"
    game._showdown()
    expect(game.stacks == [200, 200], "одинаковые комбинации делят банк поровну")
    expect(len(game.results) == 2, "оба игрока показаны на вскрытии")
    expect(
        all(result["category"] == "стрит-флеш" for result in game.results),
        "у обоих стрит-флеш",
    )


def check_streets(mode: str, level: str, players: int = 5) -> None:
    log("--- Улицы и боты: %s / %s / %d мест ---" % (mode, level, players))
    game = make(mode, players, level)
    steps = 0
    while game.street not in ("showdown", "hand-over") and steps < 600:
        acted = False
        for seat in range(players):
            action = game.bot_action(seat)
            if action:
                game.act(seat, action)
                acted = True
                steps += 1
                break
        if not acted:
            fail("%s/%s: боты не нашли действие на улице %s" % (mode, level, game.street))
            return
    if game.street not in ("showdown", "hand-over"):
        fail("%s/%s: раздача не завершилась за %d шагов" % (mode, level, steps))
        return
    expect(True, "%s/%s: раздача завершилась (%s)" % (mode, level, game.street))
    if mode == "draw":
        expect(len(game.hands[0]) == 5 or game.folded[0], "5-card draw: в руке снова пять карт")
    elif game.street == "showdown":
        expect(len(game.board) == 5, "на вскрытии борд из пяти карт")
    expect(all(value >= 0 for value in game.stacks), "стеки не отрицательные")


def check_draw_exchange() -> None:
    log("--- Обмен в 5-card draw ---")
    game = make("draw", 2)
    steps = 0
    while game.street != "draw" and steps < 300:
        acted = False
        for seat in range(2):
            action = game.bot_action(seat)
            if action:
                game.act(seat, action)
                acted = True
                steps += 1
                break
        if not acted:
            fail("5-card draw: торговля не дошла до обмена")
            return
    if game.street != "draw" or game.turn is None:
        fail("5-card draw: фаза обмена не наступила (улица %s)" % game.street)
        return
    seat = int(game.turn)
    before = list(game.hands[seat])
    view = game.public(seat)
    expect(view.get("canDraw") is True, "в фазе обмена canDraw=True")
    expect(int(view.get("drawMax") or 0) == 5, "можно менять до пяти карт")
    game.act(seat, {"draw": [0, 1]})
    expect(game.discard_count == 2, "учтены две заменённые карты")
    expect(len(game.hands[seat]) == 5, "после обмена в руке пять карт")
    expect(
        set(game.hands[seat][:3]) == set(before[2:]),
        "нетронутые карты остались в руке",
    )
    try:
        game.act(seat, {"draw": [0]})
        fail("повторный обмен в той же раздаче должен отклоняться")
    except games.GameError:
        log("ОК   повторный обмен отклонён")


def check_draw_recycle() -> None:
    """Восемь мест: колода почти пуста, обмен добирает карты из отбоя."""

    log("--- Обмен на восемь мест: карты из отбоя ---")
    game = make("draw", 8)
    expect(len(game.deck) == 12, "после раздачи в колоде 12 карт (%d)" % len(game.deck))
    game.street = "draw"
    game.hand_active = True
    game.draw_queue = [0, 1, 2]
    game.turn = 0
    expect(game.muck == [], "отбой пуст в начале раздачи")
    for seat in (0, 1, 2):
        before = len(game.deck)
        game._draw_action(seat, {"draw": [0, 1, 2, 3, 4]})
        expect(
            len(game.hands[seat]) == 5,
            "место %d при %d картах в колоде снова с пятью картами" % (seat, before),
        )
    expect(len(game.muck) > 0, "сброшенные карты остаются в отбое (%d)" % len(game.muck))
    every = [card for hand in game.hands for card in hand] + list(game.deck) + list(game.muck)
    expect(len(every) == 52, "на месте все 52 карты (%d)" % len(every))
    expect(len(set(every)) == 52, "после обмена из отбоя карты не дублируются")


def main() -> int:
    check_combinations()
    check_omaha()
    for mode in ("holdem", "omaha", "draw"):
        check_deal(mode)
        check_deal(mode, 8)
    check_heads_up()
    check_privacy()
    check_bust()
    check_bust_finish()
    check_bust_uncontested()
    check_errors()
    check_side_pots()
    check_split()
    check_draw_exchange()
    check_draw_recycle()
    for mode in ("holdem", "omaha", "draw"):
        for level in ("easy", "medium", "hard"):
            check_streets(mode, level)
    # Самый широкий стол: восемь мест на среднем уровне.
    for mode in ("holdem", "omaha", "draw"):
        check_streets(mode, "medium", 8)
    log("")
    if problems:
        log("ИТОГ: проблем %d" % len(problems))
    else:
        log("ИТОГ: покер работает")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())


