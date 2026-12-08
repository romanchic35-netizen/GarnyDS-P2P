"""Проверка правил перевода в «Дураке»: движок и контракт для кнопки «Перевод».

Запуск: python tools/durak_transfer_test.py

Проверяется:
  * запрет перевода на первом ходу партии;
  * перевод только защищающимся и только до отбоя карты;
  * лимит отбоя и правило «карт на столе не больше, чем в руке следующего»;
  * перевод один на один с возвратом атаки (роли меняются);
  * поле transfer в public(): allowed / cards / target / targetName / reason;
  * случайные партии ботов 2–6 мест в переводном режиме без сбоев.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import games  # noqa: E402

OUT = ROOT / "tools" / "durak_transfer_report.txt"
lines: list[str] = []
problems: list[str] = []


def log(text: str) -> None:
    lines.append(text)
    print(text, flush=True)


def check(ok: bool, text: str) -> bool:
    log(("ОК   " if ok else "ОШИБКА ") + text)
    if not ok:
        problems.append(text)
    return ok


def seats_for(players: int) -> list:
    return [
        {"id": "p%d" % index, "name": "Игрок %d" % (index + 1), "bot": True}
        for index in range(players)
    ]


def rigged(
    players: int,
    hands: list,
    rounds_done: int = 1,
    attacker: int = 0,
    mode: str = "transfer",
) -> games.Durak:
    """Стол с заданными руками: первый отбой уже позади, атакует attacker."""

    game = games.create_game("durak", {"mode": mode}, seats_for(players))
    game.hands = [list(hand) for hand in hands]
    game.deck = []
    game.out = []
    game.table = []
    game.discard = 0
    game.trump = "H"
    game.trump_card = "KH"
    game.rounds_done = rounds_done
    game.attacker = attacker
    game.defender = (attacker + 1) % players
    game.turn = attacker
    game.defender_cards = len(game.hands[game.defender])
    game.finished = False
    game.winner = None
    game.result = ""
    game.log = []
    return game


def transfer_of(game: games.Durak, seat: int) -> dict:
    return game.public(seat).get("transfer") or {}


def hand(ranks: str, suit: str) -> list:
    return [rank + suit for rank in ranks.split()]


def case_first_move() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6 7", "D")],
        rounds_done=0,
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "первый ход: перевод запрещён")
    check(
        "первом ходу" in str(info.get("reason") or ""),
        "первый ход: причина названа (%s)" % info.get("reason"),
    )
    try:
        game.act(1, {"play": "6C", "transfer": True})
        check(False, "первый ход: попытка перевода должна быть отклонена")
    except games.GameError as exc:
        check("первом ходу" in str(exc), "первый ход: отказ с пояснением (%s)" % exc)


def case_transfer_ok() -> None:
    game = rigged(
        3,
        [hand("6 7 8", "S"), hand("6 9 10", "C"), hand("6 J Q", "D")],
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(bool(info.get("allowed")), "перевод разрешён защищающемуся")
    check(info.get("target") == 2, "перевод адресован следующему месту (%s)" % info.get("target"))
    check(
        info.get("targetName") == "Игрок 3",
        "имя адресата в ответе (%s)" % info.get("targetName"),
    )
    check(info.get("cards") == ["6C"], "карты для перевода (%s)" % info.get("cards"))
    view = game.public(1)
    check(
        view.get("transferCards") == info.get("cards"),
        "transferCards совпадает с transfer.cards",
    )
    game.act(1, {"play": "6C", "transfer": True})
    check(game.defender == 2 and game.turn == 2, "после перевода защищается место 2")
    check(game.attacker == 0, "атакующий не изменился (3 места)")
    check(len(game.table) == 2, "карта перевода легла на стол (%d)" % len(game.table))
    check(
        game.defender_cards == len(game.hands[2]),
        "лимит подкидывания считается по новой руке",
    )
    check(
        any("переводит" in line for line in game.log),
        "в лог записан перевод",
    )


def case_wrong_seat() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6 7", "D")],
    )
    game.hands[0].remove("6S")
    game.table = [{"attack": "6S", "defend": None}]
    game.turn = 0
    try:
        game.act(0, {"play": "7S", "transfer": True})
        check(False, "атакующий не должен переводить")
    except games.GameError as exc:
        check("защищающийся" in str(exc), "атакующему отказ: %s" % exc)


def case_after_cover() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("7 8", "S"), hand("6 7", "D")],
    )
    game.table = [{"attack": "6S", "defend": "7S"}]
    game.turn = 1
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "после отбоя карты перевод запрещён")
    check(
        "до отбоя" in str(info.get("reason") or ""),
        "после отбоя причина названа (%s)" % info.get("reason"),
    )


def case_table_limit() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6 7 8 9 10 J Q", "D")],
    )
    game.table = [{"attack": card, "defend": None} for card in ("6S", "7S", "8S", "6C", "7C", "8C")]
    game.turn = 1
    game.defender_cards = len(game.hands[1])
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "6 карт на столе: перевод запрещён лимитом")
    check(
        "не перевести" in str(info.get("reason") or ""),
        "лимит стола: причина названа (%s)" % info.get("reason"),
    )


def case_next_hand_too_small() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6", "D")],
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "у следующего мало карт: перевод запрещён")
    check(
        "меньше карт" in str(info.get("reason") or ""),
        "мало карт у адресата: причина названа (%s)" % info.get("reason"),
    )


def case_no_rank_card() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("7 8", "C"), hand("6 7", "D")],
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "нет карты того же достоинства: перевод запрещён")
    check(
        "достоинства" in str(info.get("reason") or ""),
        "нет карты нужного достоинства: причина названа (%s)" % info.get("reason"),
    )
    check(info.get("cards") == [], "список карт для перевода пуст")



def case_one_on_one() -> None:
    game = rigged(
        2,
        [hand("6 6 7", "S"), hand("6 7 8 9 10", "C")],
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(bool(info.get("allowed")), "один на один: перевод разрешён")
    check(
        info.get("target") == 0,
        "один на один: перевод возвращает атаку (%s)" % info.get("target"),
    )
    game.act(1, {"play": "6C", "transfer": True})
    check(
        game.attacker == 1 and game.defender == 0,
        "один на один: роли сменились (атака %s, защита %s)" % (game.attacker, game.defender),
    )
    check(game.turn == 0, "один на один: ход у нового защищающегося")
    check(game.attacker != game.defender, "один на один: атакующий и защищающийся разные")
    back = transfer_of(game, 0)
    check(bool(back.get("allowed")), "один на один: обратный перевод разрешён")
    if back.get("allowed"):
        game.act(0, {"play": back["cards"][0], "transfer": True})
        check(
            game.attacker == 0 and game.defender == 1,
            "один на один: обратный перевод вернул роли (атака %s, защита %s)"
            % (game.attacker, game.defender),
        )
    last = transfer_of(game, game.defender)
    check(
        not last.get("allowed") or bool(last.get("cards")),
        "один на один: перевод без карты нужного достоинства закрыт",
    )


def case_chain_six() -> None:
    suits = ("S", "C", "D", "H", "S", "C")
    game = rigged(6, [hand("6 7 8 9", suit) for suit in suits])
    game.act(0, {"play": "6S"})
    seats = []
    for _ in range(6):
        info = transfer_of(game, game.defender)
        if not info.get("allowed"):
            break
        seats.append(game.defender)
        game.act(game.defender, {"play": info["cards"][0], "transfer": True})
    check(len(seats) >= 3, "цепочка переводов прошла по местам %s" % seats)
    check(
        len(game.table) <= game.BOUT_NEXT,
        "цепочка не превысила лимит отбоя (%d карт)" % len(game.table),
    )
    check(game.attacker != game.defender, "после цепочки роли разные")
    check(any("переводит" in line for line in game.log), "цепочка записана в лог")




def case_no_transfer_mode() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6 7", "D")],
        mode="podkidnoy",
    )
    game.act(0, {"play": "6S"})
    info = transfer_of(game, 1)
    check(not info.get("allowed"), "подкидной: перевод выключен")
    check(
        "без перевода" in str(info.get("reason") or ""),
        "подкидной: причина названа (%s)" % info.get("reason"),
    )
    observer = transfer_of(game, -1)
    check(not observer.get("allowed"), "наблюдатель: перевод недоступен")


def case_public_contract() -> None:
    game = rigged(
        3,
        [hand("6 7", "S"), hand("6 7", "C"), hand("6 7", "D")],
    )
    game.act(0, {"play": "6S"})
    info = game.public(1).get("transfer")
    keys = set(info.keys()) if isinstance(info, dict) else set()
    check(
        {"mode", "allowed", "cards", "target", "targetName", "reason"} <= keys,
        "public(): поля transfer на месте (%s)" % sorted(keys),
    )
    check(info.get("mode") == "transfer", "public(): режим передан (%s)" % info.get("mode"))
    other = transfer_of(game, 2)
    check(not other.get("allowed"), "не защищающийся: перевод недоступен")


def case_bot_parties() -> None:
    total = 0
    for players in (2, 3, 4, 5, 6):
        parties = 30
        failures = 0
        for index in range(1, parties + 1):
            game = games.create_game("durak", {"mode": "transfer"}, seats_for(players))
            steps = 0
            while not game.finished and steps < 8000:
                seat = game.turn
                if seat is None:
                    failures += 1
                    log("места: %d, партия %d — ход не принадлежит никому" % (players, index))
                    break
                action = game.bot_action(seat)
                if not action:
                    failures += 1
                    log("места: %d, партия %d — бот не нашёл ход" % (players, index))
                    log("лог: " + " | ".join(game.log[-4:]))
                    break
                try:
                    game.act(seat, action)
                except games.GameError as exc:
                    failures += 1
                    log("места: %d, партия %d — отказ %s: %s" % (players, index, action, exc))
                    log("лог: " + " | ".join(game.log[-4:]))
                    break
                steps += 1
                if game.attacker == game.defender:
                    failures += 1
                    log("места: %d, партия %d — роли совпали" % (players, index))
                    break
                if len(game.table) > game._max_pairs():
                    failures += 1
                    log("места: %d, партия %d — стол больше лимита" % (players, index))
                    break
            else:
                if not game.finished:
                    failures += 1
                    log(
                        "места: %d, партия %d — не завершилась за %d шагов"
                        % (players, index, steps)
                    )
            total += 1
        check(failures == 0, "боты на %d местах: %d партий без сбоев" % (players, parties))
    check(total == 150, "сыграно партий ботов: %d" % total)


def main() -> int:
    case_first_move()
    case_transfer_ok()
    case_wrong_seat()
    case_after_cover()
    case_table_limit()
    case_next_hand_too_small()
    case_no_rank_card()
    case_one_on_one()
    case_chain_six()
    case_no_transfer_mode()
    case_public_contract()
    case_bot_parties()
    log(
        "ИТОГ: "
        + ("правила перевода в порядке" if not problems else "проблем: %d" % len(problems))
    )
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())

