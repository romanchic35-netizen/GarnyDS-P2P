"""Проверка игровых столов: каталог, создание, старт, ход, выход."""

from __future__ import annotations

import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "tables_out.txt"
lines: list[str] = []
SSL_CTX = ssl._create_unverified_context()


def report(text: str) -> None:
    lines.append(text)
    print(text)


def call(url: str, payload: dict | None = None, method: str = "GET") -> tuple[int, object]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20, context=SSL_CTX) as response:
            body = response.read().decode("utf-8", errors="ignore")
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        try:
            return exc.code, json.loads(body) if body else {}
        except ValueError:
            return exc.code, body


def first_empty_cell(state: dict) -> int | None:
    for index, value in enumerate(state.get("cells") or []):
        if not value:
            return index
    return None


def main() -> int:
    port = app_main.find_free_port(8610, 20)
    report(f"порт: {port}")
    app_main.start_server(port)
    if not app_main.wait_for_server(port, timeout=25):
        report("СЕРВЕР НЕ ПОДНЯЛСЯ")
        OUT.write_text("\n".join(lines), encoding="utf-8")
        return 1
    base = f"https://127.0.0.1:{port}"

    status, catalog = call(base + "/api/games")
    games = catalog.get("games") if isinstance(catalog, dict) else []
    expected_games = len(app_main.games_module.catalog())
    report(f"GET /api/games -> {status}, игр: {len(games)} (ожидалось {expected_games})")
    if status != 200 or len(games) != expected_games:
        report("ОШИБКА: каталог игр неполный")
        OUT.write_text("\n".join(lines), encoding="utf-8")
        return 1

    failures = 0

    # ---------- Кнопка «×» у бота: место снова свободно ---------- #
    status, bot_table = call(
        base + "/api/games/tables",
        {"peerId": "peerBot", "name": "Хозяин", "gameId": "durak", "players": 4, "bots": 2},
        "POST",
    )
    if status != 200:
        report(f"bot-тест: создать стол не удалось -> {status} {bot_table}")
        failures += 1
    else:
        bot_id = bot_table["id"]
        bot_seats = [int(seat["seat"]) for seat in bot_table["seats"] if seat["bot"]]
        report(f"bot-тест: стол {bot_id}, боты на местах {bot_seats}")
        if not bot_seats:
            report("bot-тест: ОШИБКА, ботов за столом нет")
            failures += 1
        else:
            target_seat = bot_seats[0]
            status, after = call(
                base + f"/api/games/tables/{bot_id}/bot/remove",
                {"peerId": "peerBot", "seat": target_seat},
                "POST",
            )
            freed_seat = next(
                (seat for seat in (after.get("seats") or []) if int(seat["seat"]) == target_seat),
                {},
            )
            freed = bool(freed_seat) and not freed_seat.get("bot") and not freed_seat.get("taken")
            report(
                f"bot-тест: снять бота с места {target_seat} -> {status}, "
                f"место свободно={freed}"
            )
            if status != 200 or not freed:
                failures += 1
            status, denied = call(
                base + f"/api/games/tables/{bot_id}/bot/remove",
                {"peerId": "чужой", "seat": bot_seats[-1]},
                "POST",
            )
            report(f"bot-тест: чужой убирает бота -> {status} {denied}")
            if status == 200:
                failures += 1
            status, _back = call(
                base + f"/api/games/tables/{bot_id}/bot",
                {"peerId": "peerBot", "count": 1, "level": "low"},
                "POST",
            )
            report(f"bot-тест: вернуть бота на стол -> {status}")
            if status != 200:
                failures += 1
            status, _started = call(
                base + f"/api/games/tables/{bot_id}/start",
                {"peerId": "peerBot"},
                "POST",
            )
            status, denied_after = call(
                base + f"/api/games/tables/{bot_id}/bot/remove",
                {"peerId": "peerBot"},
                "POST",
            )
            report(f"bot-тест: убрать бота после старта -> {status} {denied_after}")
            if status == 200:
                failures += 1
            call(base + f"/api/games/tables/{bot_id}?peer=peerBot", None, "DELETE")
    for spec in games:
        game_id = spec["id"]
        players = int(spec["max"])
        status, table = call(
            base + "/api/games/tables",
            {
                "peerId": "peer1",
                "name": "Тестер",
                "gameId": game_id,
                "players": players,
                "bots": players - 1,
                "options": {},
            },
            "POST",
        )
        if status != 200:
            report(f"{game_id}: создать стол не удалось -> {status} {table}")
            failures += 1
            continue
        table_id = table["id"]
        taken = sum(1 for seat in table["seats"] if seat["taken"])
        report(
            f"{game_id}: стол {table_id} создан, занято {taken}/{players}, "
            f"место {table['yourSeat']}"
        )
        status, started = call(
            base + f"/api/games/tables/{table_id}/start",
            {"peerId": "peer1"},
            "POST",
        )
        if status != 200:
            report(f"{game_id}: старт не удался -> {status} {started}")
            failures += 1
            continue
        state = started.get("state") or {}
        report(
            f"{game_id}: старт ок, ход={state.get('turn')}, "
            f"финиш={state.get('finished')}, лог={len(state.get('log') or [])}"
        )
        if state.get("game") != game_id:
            report(f"{game_id}: ОШИБКА состояния, game={state.get('game')}")
            failures += 1

        status, spectator = call(base + f"/api/games/tables/{table_id}")
        if status == 200:
            spec_state = spectator.get("state") or {}
            report(
                f"{game_id}: наблюдатель you={spec_state.get('you')}, "
                f"мест={len(spec_state.get('seats') or [])}"
            )
        else:
            report(f"{game_id}: наблюдатель не получил состояние -> {status}")
            failures += 1

        if game_id == "tictactoe":
            cell = first_empty_cell(state)
            status, after = call(
                base + f"/api/games/tables/{table_id}/act",
                {"peerId": "peer1", "action": {"move": cell}},
                "POST",
            )
            report(f"tictactoe: ход в клетку {cell} -> {status}")
            if status != 200:
                report(f"tictactoe: ход отклонён -> {after}")
                failures += 1
            else:
                bad_status, bad_body = call(
                    base + f"/api/games/tables/{table_id}/act",
                    {"peerId": "peer1", "action": {"move": cell}},
                    "POST",
                )
                report(f"tictactoe: повторный ход -> {bad_status} {bad_body}")
                if bad_status == 200:
                    failures += 1

        status, restarted = call(
            base + f"/api/games/tables/{table_id}/restart",
            {"peerId": "peer1"},
            "POST",
        )
        report(f"{game_id}: новая партия -> {status}")
        if status != 200:
            failures += 1
        status, removed = call(
            base + f"/api/games/tables/{table_id}?peer=peer1", None, "DELETE"
        )
        report(f"{game_id}: стол закрыт -> {status} {removed}")
        if status != 200:
            failures += 1

    # Совместный стол: создание, вход второго участника, старт, выход.
    status, table = call(
        base + "/api/games/tables",
        {"peerId": "peerA", "name": "Аня", "gameId": "checkers", "players": 2, "bots": 0},
        "POST",
    )
    if status != 200:
        report(f"join-тест: создать не удалось -> {status} {table}")
        failures += 1
    else:
        table_id = table["id"]
        status, joined = call(
            base + f"/api/games/tables/{table_id}/join",
            {"peerId": "peerB", "name": "Боря"},
            "POST",
        )
        report(f"join-тест: вход Бори -> {status}, место {joined.get('yourSeat')}")
        if status != 200:
            failures += 1
        status, started = call(
            base + f"/api/games/tables/{table_id}/start", {"peerId": "peerA"}, "POST"
        )
        bots = sum(1 for seat in (started.get("seats") or []) if seat["bot"])
        report(f"join-тест: старт -> {status}, ботов {bots}")
        if status != 200:
            failures += 1
        status, left = call(
            base + f"/api/games/tables/{table_id}/leave", {"peerId": "peerB"}, "POST"
        )
        report(f"join-тест: выход Бори -> {status} {left}")
        listing = call(base + "/api/games")[1]
        report(f"join-тест: столов в списке {len(listing.get('tables') or [])}")
        call(base + f"/api/games/tables/{table_id}?peer=peerA", None, "DELETE")

    report(f"ИТОГО ошибок: {failures}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
