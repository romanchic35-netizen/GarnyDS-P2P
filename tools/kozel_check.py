"""Проверка логики «Козла»: три стиля, постоянные козыри и штрафы.

Скрипт не запускает сервер и браузер — работает напрямую с app/games.py:
  * каталог игр: у «Козла» есть выбор стиля (по умолчанию «Народный»);
  * старшинство карт: постоянные козыри, текущий козырь, вес некозырных;
  * штрафы за кон: 61+ → 0, 31–60 → 2, 1–30 → 4, 0 → 6, «яйца» 60:60;
  * команды на четверых и завершение партии («козёл»);
  * народный стиль: козырь из середины колоды и его смена;
  * требования масти захода и козыря при отбое;
  * автопрогон трёх стилей на 2–4 игроках и трёх уровнях ботов.

Запуск: python tools/kozel_check.py
Отчёт: tools/kozel_report.txt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

try:  # консоль Windows иначе падает на символах мастей
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):  # pragma: no cover
    pass

OUT = ROOT / "tools" / "kozel_report.txt"
STYLES = ("narodny", "classic", "full")
LEVELS = ("easy", "medium", "hard")

lines: list[str] = []
failed = 0


def check(text: str, ok: bool) -> bool:
    global failed
    lines.append(("ОК   " if ok else "FAIL ") + text)
    if not ok:
        failed += 1
    return bool(ok)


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


def make(players: int = 2, style: str = "narodny", target: int = 12, level: str = "medium"):
    options = {"style": style, "target": str(target)}
    return games.create_game("kozel", options, seats_for(players, level))


def check_catalog() -> bool:
    catalog = games.catalog()
    entry = next((item for item in catalog if item["id"] == "kozel"), None)
    ok = check("каталог: игра «Козёл» есть", entry is not None)
    if not entry:
        return ok
    ok = check("каталог: 2–4 игрока", entry["min"] == 2 and entry["max"] == 4) and ok
    options = {item["key"]: item for item in entry.get("options") or []}
    style = options.get("style") or {}
    values = [item["value"] for item in style.get("choices") or []]
    ok = check(
        "каталог: стиль по умолчанию «Народный»",
        style.get("default") == "narodny" and values[:1] == ["narodny"],
    ) and ok
    ok = check("каталог: три стиля правил", values == list(STYLES)) and ok
    target = options.get("target") or {}
    ok = check(
        "каталог: порог штрафов 8/12/16, по умолчанию 12",
        target.get("default") == "12"
        and [item["value"] for item in target.get("choices") or []] == ["8", "12", "16"],
    ) and ok
    return ok


def check_strength() -> bool:
    strength = games.kozel_strength
    ok = True
    base_order = ["QC", "QS", "QH", "QD", "JC", "JS", "JH", "JD"]
    base_values = [strength(card, "narodny", "H") for card in base_order]
    ok = check(
        "народный: дамы и валеты — постоянные козыри по старшинству",
        all(base_values[index] > base_values[index + 1] for index in range(len(base_values) - 1)),
    ) and ok
    ok = check(
        "постоянный козырь бьёт текущий козырь и туза",
        strength("JC", "narodny", "H") > strength("AH", "narodny", "H")
        and strength("QC", "narodny", "H") > strength("JC", "narodny", "H"),
    ) and ok
    ok = check(
        "текущий козырь бьёт некозырного туза",
        strength("6H", "narodny", "H") > strength("AS", "narodny", "H"),
    ) and ok
    plain = ["AS", "10S", "KS", "9S", "8S", "7S", "6S"]
    plain_values = [strength(card, "narodny", "H") for card in plain]
    ok = check(
        "вес некозырных: A > 10 > K > 9 > 8 > 7 > 6",
        all(plain_values[index] > plain_values[index + 1] for index in range(len(plain_values) - 1)),
    ) and ok
    ok = check(
        "классический: 7♣ — старший постоянный козырь",
        strength("7C", "classic", "C")[0] == 2
        and strength("7C", "classic", "C") > strength("QC", "classic", "C"),
    ) and ok
    ok = check(
        "полный: 6♣ старше 7♣, а 6♥ — обычный козырь",
        strength("6C", "full", "C") > strength("QC", "full", "C")
        and strength("7C", "full", "C")[0] == 2
        and strength("7C", "full", "C") < strength("8C", "full", "C")
        and strength("6H", "narodny", "H")[0] == 1,
    ) and ok
    ok = check(
        "неизвестный стиль приводится к народному",
        games.kozel_style_key("что-то") == "narodny"
        and games.kozel_style_key("") == "narodny"
        and games.kozel_style_key(None) == "narodny",
    ) and ok
    ok = check(
        "у стилей своё число постоянных козырей",
        len(games.kozel_permanent("narodny")) == 8
        and len(games.kozel_permanent("classic")) == 14
        and len(games.kozel_permanent("full")) == 15,
    ) and ok
    return ok


def check_penalties() -> bool:
    penalty = games.Kozel._penalty_for
    ok = check(
        "штраф за кон: 61+ → 0, 31–60 → 2, 1–30 → 4, 0 → 6",
        penalty(120) == 0
        and penalty(61) == 0
        and penalty(60) == 2
        and penalty(31) == 2
        and penalty(30) == 4
        and penalty(1) == 4
        and penalty(0) == 6,
    )

    game = make(2, "narodny", 12)
    game.round_points = [60, 60]
    game.penalties = [0, 0]
    game._finish_round()
    ok = check(
        "«яйца» 60:60: штрафов нет и кон переигрывается",
        bool(game.history)
        and game.history[-1].get("eggs") is True
        and game.penalties == [0, 0]
        and game.round_number == 2
        and not game.finished,
    ) and ok

    game = make(4, "full", 12)
    game.round_points = [40, 10, 40, 10]
    game.penalties = [0, 0, 0, 0]
    game._finish_round()
    ok = check(
        "четверо: штраф начисляется всей команде (места 1 и 3)",
        game.penalties == [0, 4, 0, 4] and game._side_scores() == {0: 0, 1: 4},
    ) and ok

    game = make(2, "narodny", 4)
    game.round_points = [10, 110]
    game.penalties = [2, 0]
    game._finish_round()
    ok = check(
        "партия завершается при пороге штрафов",
        game.finished
        and game.penalties[0] >= 4
        and "козёл" in (game.result or "")
        and game._loser_side() == 0,
    ) and ok
    return ok


def check_narodny_trump() -> bool:
    game = make(2, "narodny", 12)
    ok = check(
        "народный: открытая карта лежит в середине колоды",
        bool(game.trump_card)
        and 0 <= game.trump_pos < len(game.deck)
        and game.deck[game.trump_pos] == game.trump_card,
    )
    ok = check(
        "народный: козырь совпадает с мастью открытой карты",
        games.split_card(game.trump_card)[1] == game.trump or game.trump == "",
    ) and ok

    game.deck = ["6H", "9S", "10H"]
    game.trump_card = "6H"
    game.trump_pos = 0
    game.trump = "H"
    game.last_trump_change = ""
    drawn = game._draw_card()
    ok = check(
        "народный: уход открытой карты меняет козырь",
        drawn == "6H"
        and game.trump == "S"
        and game.trump_card == "9S"
        and game.last_trump_change == "S",
    ) and ok

    game.deck = ["6H"]
    game.trump_card = "6H"
    game.trump_pos = 0
    game.trump = "H"
    game._draw_card()
    ok = check(
        "народный: последняя открытая карта не ломает колоду",
        game.trump_card == "" and game.trump_pos == -1,
    ) and ok

    for style in STYLES:
        game = make(2, style, 12)
        table = games.KOZEL_STYLES[style]
        expected = table["deal"]
        deck_size = len(games.build_deck(table["ranks"]))
        total = sum(len(hand) for hand in game.hands) + len(game.deck)
        ok = check(
            "%s: раздача по %d карт из %d" % (table["title"], expected, deck_size),
            game.hand_limit == expected
            and all(len(hand) == expected for hand in game.hands)
            and total == deck_size,
        ) and ok
    return ok


def check_follow_suit() -> bool:
    game = make(2, "narodny", 12)
    game.trump = "S"
    game.trump_card = ""
    game.trump_pos = -1
    game.trick = [{"seat": 0, "card": "7H"}]
    game.hands = [["7H", "8H"], ["8H", "KH", "AS"]]
    allowed = sorted(game._allowed_cards(1))
    restriction = game._restriction(1)
    ok = check(
        "масть захода: нужно отвечать в масть",
        allowed == ["8H", "KH"]
        and restriction["kind"] == "suit"
        and "масть" in restriction["text"],
    )

    game.hands = [["7H", "8H"], ["AS", "6S"]]
    allowed = sorted(game._allowed_cards(1))
    restriction = game._restriction(1)
    ok = check(
        "нет масти захода: можно любую карту",
        allowed == ["6S", "AS"] and "Масти" in restriction["text"],
    ) and ok

    game.trick = [{"seat": 0, "card": "6S"}]
    game.hands = [["6S", "7S"], ["AS", "KH"]]
    allowed = game._allowed_cards(1)
    restriction = game._restriction(1)
    ok = check(
        "заход козырем: нужно положить козырь",
        allowed == ["AS"] and restriction["kind"] == "trump",
    ) and ok

    game.hands = [["6S", "7S"], ["QH", "KH"]]
    allowed = game._allowed_cards(1)
    ok = check("постоянный козырь считается козырем при отбое", allowed == ["QH"]) and ok

    game.hands = [["6S", "7S"], ["KH", "9D"]]
    allowed = game._allowed_cards(1)
    ok = check("нет козыря: можно любую карту", sorted(allowed) == ["9D", "KH"]) and ok

    game.trick = []
    game.hands = [["7H", "8S"], ["QH", "KH"]]
    allowed = game._allowed_cards(1)
    restriction = game._restriction(1)
    ok = check(
        "первый ход: любая карта",
        sorted(allowed) == ["KH", "QH"] and restriction["kind"] == "any",
    ) and ok

    game.hands = [["7H", "8H"], ["8H", "KS"]]
    game.trick = [{"seat": 0, "card": "7H"}]
    game.turn = 1
    refused = ""
    try:
        game.act(1, {"card": "KS"})
    except games.GameError as exc:
        refused = str(exc)
    ok = check("ход вне масти отклоняется с подсказкой", "масть" in refused) and ok
    return ok


def check_public_view() -> bool:
    game = make(3, "classic", 12, "hard")
    view = game.public(0)
    required = [
        "style",
        "styleTitle",
        "styleSub",
        "round",
        "trump",
        "trumpCard",
        "lastTrumpChange",
        "deckLeft",
        "handLimit",
        "hand",
        "counts",
        "playable",
        "restriction",
        "lead",
        "trick",
        "trickNumber",
        "taken",
        "penalties",
        "target",
        "limit",
        "leader",
        "order",
        "team",
        "teams",
        "sides",
        "permanent",
        "canTrump",
    ]
    missing = [key for key in required if key not in view]
    ok = check(
        "public(): все поля на месте (%s)" % (", ".join(missing) or "пропусков нет"),
        not missing,
    )
    ok = check(
        "public(): стиль и параметры кона",
        view["style"] == "classic"
        and view["styleTitle"] == "Классический"
        and view["limit"] == 120
        and view["target"] == 12,
    ) and ok
    ok = check("public(): рука не больше лимита", len(view["hand"]) <= view["handLimit"]) and ok
    ok = check("public(): козырь вручную не объявляется", view["canTrump"] is False) and ok
    ok = check("public(): постоянные козыри перечислены", len(view["permanent"]) == 14) and ok
    ok = check(
        "public(): на троих каждый играет за себя",
        view["teams"] == [0, 1, 2] and view["team"] == 0 and len(view["sides"]) == 3,
    ) and ok
    try:
        json.dumps(view, ensure_ascii=False)
        serialized = True
    except (TypeError, ValueError):
        serialized = False
    ok = check("public(): состояние сериализуется в JSON", serialized) and ok

    other = game.public(2)
    spectator = game.public(None)
    ok = check(
        "public(): каждый видит только свою руку",
        sorted(other["hand"]) == sorted(game.hands[2]) and spectator["hand"] == [],
    ) and ok

    team_game = make(4, "full", 12)
    team_view = team_game.public(1)
    ok = check(
        "public(): на четверых команды 1 и 3 против 2 и 4",
        team_view["teams"] == [0, 1, 0, 1] and team_view["team"] == 1,
    ) and ok
    return ok


def run_match(style: str, players: int, level: str, target: int = 4) -> bool:
    global failed
    label = "kozel/%s[%s/%d]" % (style, level, players)
    game = make(players, style, target, level)
    steps = 0
    trumps_seen = {game.trump}
    while not game.finished and steps < 4000:
        seat = game.turn
        if seat is None:
            lines.append("FAIL %s: ход никому не принадлежит" % label)
            failed += 1
            return False
        view = game.public(seat)
        for index, count in enumerate(view["counts"]):
            if count < 0 or count > view["handLimit"]:
                lines.append("FAIL %s: у места %d %d карт" % (label, index, count))
                failed += 1
                return False
        if len(view["trick"]) > players:
            lines.append("FAIL %s: во взятке %d карт" % (label, len(view["trick"])))
            failed += 1
            return False
        action = game.bot_action(seat)
        if not action:
            lines.append("FAIL %s: бот места %d не вернул действие" % (label, seat))
            failed += 1
            return False
        if action["card"] not in view["playable"]:
            lines.append("FAIL %s: бот места %d выбрал %s вне списка" % (label, seat, action["card"]))
            failed += 1
            return False
        try:
            game.act(seat, action)
        except games.GameError as exc:
            lines.append("FAIL %s: отказ на %s — %s" % (label, action, exc))
            failed += 1
            return False
        steps += 1
        trumps_seen.add(game.trump)
    if not game.finished:
        lines.append("FAIL %s: партия не доиграна за %d шагов" % (label, steps))
        failed += 1
        return False
    ok = all(value >= 0 for value in game.penalties) and max(game.penalties) >= target
    if not ok:
        lines.append("FAIL %s: штрафы %s при пороге %d" % (label, game.penalties, target))
        failed += 1
        return False
    lines.append(
        "%s %s: %d шагов, козырей в партии %d — %s"
        % ("ОК  " if ok else "FAIL", label, steps, len(trumps_seen), game.result or "без итога")
    )
    return True


def main() -> int:
    ok = True
    lines.append("--- статические проверки ----------------------------------")
    for step in (
        check_catalog,
        check_strength,
        check_penalties,
        check_narodny_trump,
        check_follow_suit,
        check_public_view,
    ):
        ok = step() and ok

    lines.append("--- автопрогон: 3 стиля × 2/3/4 игрока × 3 уровня --------")
    matches = 0
    for style in STYLES:
        for players in (2, 3, 4):
            for level in LEVELS:
                matches += 1
                ok = run_match(style, players, level) and ok
    lines.append("сыграно партий: %d" % matches)
    lines.append("ИТОГ: %s" % ("ок" if ok and not failed else "есть проблемы (%d)" % failed))
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
