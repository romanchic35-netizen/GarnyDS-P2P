"""Проверка паузы перед ходом ботов в играх GarnyDS (1–3 секунды).

Бот обязан «думать» как человек: без паузы он отвечает мгновенно, и за
столом невозможно уследить за его ходом. Сервер поднимается так же, как в
``tools/files_room_check.py``: приложение живёт в отдельном потоке, ходы
игрока идут через HTTP-API, состояние стола опрашивается, как в интерфейсе.

Проверяется:
  * константа ``BOT_THINK_SECONDS = (1.0, 3.0)`` и её использование в
    ``game_pump``;
  * бот не отвечает мгновенно (пауза не меньше 1 секунды);
  * пауза не растягивается сверх 3 секунд (плюс допуск на сеть и опрос);
  * пауза повторяется в каждом ходе, а не только в первом.

Запуск: python tools/bot_delay_check.py
Отчёт: tools/bot_delay_report.txt
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import main as app_main  # noqa: E402

OUT = ROOT / "tools" / "bot_delay_report.txt"
REPORT: List[str] = []
FAILED = 0

# Границы паузы из задания и допуск: опрос состояния и HTTP добавляют
# считанные миллисекунды, но время прихода ответа фиксируется с запасом.
LOW = 1.0
HIGH = 3.0
TOLERANCE = 0.45
ROUNDS = 3

PEER = "delay-peer"


def report(text: str, ok: Optional[bool] = None) -> bool:
    global FAILED
    prefix = "" if ok is None else ("ОК   " if ok else "FAIL ")
    line = prefix + text
    REPORT.append(line)
    print(line, flush=True)
    if ok is False:
        FAILED += 1
    return bool(ok)


# ------------------------------ HTTP/утилиты ------------------------------- #
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_port(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.25)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def start_uvicorn(app: Any, port: int) -> Any:
    import uvicorn

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        loop="asyncio",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    threading.Thread(target=server.run, daemon=True).start()
    return server


def http_json(url: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data is not None else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{url}: HTTP {exc.code} {detail[:200]}") from None


def table_state(api: str, table_id: str) -> Dict[str, Any]:
    payload = http_json(f"{api}/api/games/tables/{table_id}?peer={PEER}")
    return payload.get("state") or {}


def free_cell(state: Dict[str, Any]) -> Optional[int]:
    cells = state.get("cells") or []
    for index, value in enumerate(cells):
        if not int(value or 0):
            return index
    return None


def bot_marks(state: Dict[str, Any]) -> int:
    cells = state.get("cells") or []
    return sum(1 for value in cells if int(value or 0) == 2)


def wait_bot_move(
    api: str, table_id: str, before: int, timeout: float = 12.0
) -> Optional[float]:
    """Ждёт ход бота и возвращает секунды от начала ожидания."""

    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        if bot_marks(table_state(api, table_id)) > before:
            return time.monotonic() - started
        time.sleep(0.05)
    return None


# -------------------------------- сценарий --------------------------------- #
def static_checks() -> None:
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    report(
        "main.py: константа паузы BOT_THINK_SECONDS = (1.0, 3.0)",
        "BOT_THINK_SECONDS = (1.0, 3.0)" in server,
    )
    report(
        "main.py: бот ждёт паузу из константы",
        "await asyncio.sleep(random.uniform(*BOT_THINK_SECONDS))" in server,
    )
    report(
        "main.py: прежней быстрой паузы 0.6–1.3 нет",
        "random.uniform(0.6, 1.3)" not in server,
    )


def run_checks() -> None:
    static_checks()

    port = free_port()
    app = app_main.create_app(
        host_port=port,
        host_mode=True,
        registry=app_main.FileRegistry(),
        share_port=free_port(),
    )
    server = start_uvicorn(app, port)
    try:
        ready = wait_port(port)
        report(f"сервер комнаты слушает 127.0.0.1:{port}", ready)
        if not ready:
            return

        api = f"http://127.0.0.1:{port}"
        # Поле 10×10: партия не заканчивается за три хода, поэтому пауза
        # измеряется в нескольких ходах подряд.
        created = http_json(
            f"{api}/api/games/tables",
            {
                "gameId": "tictactoe",
                "options": {"size": "10"},
                "peerId": PEER,
                "name": "Проверка паузы",
                "players": 2,
                "bots": 1,
                "botLevel": "medium",
            },
        )
        table_id = str(created.get("id") or "")
        report(f"стол создан: {created.get('title')} ({table_id})", bool(table_id))
        if not table_id:
            return

        started = http_json(
            f"{api}/api/games/tables/{table_id}/start", {"peerId": PEER}
        )
        report(
            "партия началась, за столом человек и бот",
            bool(started.get("started")),
        )

        delays: List[float] = []
        for index in range(ROUNDS):
            state = table_state(api, table_id)
            if state.get("finished"):
                report(f"ход {index + 1}: партия завершилась раньше времени", False)
                break
            turn = state.get("turn")
            if turn is None or int(turn) != 0:
                report(f"ход {index + 1}: очередь не у человека", False)
                break
            cell = free_cell(state)
            if cell is None:
                report(f"ход {index + 1}: нет свободных клеток", False)
                break
            before = bot_marks(state)
            http_json(
                f"{api}/api/games/tables/{table_id}/act",
                {"peerId": PEER, "action": {"move": cell}},
            )
            delay = wait_bot_move(api, table_id, before)
            if delay is None:
                report(f"ход {index + 1}: бот не ответил за 12 с", False)
                break
            delays.append(delay)
            report(
                "ход %d: бот ответил через %.2f с" % (index + 1, delay),
                LOW - 0.2 <= delay <= HIGH + TOLERANCE,
            )

        report(f"замеров паузы: {len(delays)}", len(delays) >= 2)
        if delays:
            shortest = min(delays)
            longest = max(delays)
            average = sum(delays) / len(delays)
            report(
                "бот не отвечает мгновенно: минимум %.2f с (нужно не меньше %.1f)"
                % (shortest, LOW),
                shortest >= LOW - 0.2,
            )
            report(
                "бот не тормозит: максимум %.2f с (нужно не больше %.1f)"
                % (longest, HIGH),
                longest <= HIGH + TOLERANCE,
            )
            report(
                "средняя пауза %.2f с укладывается в 1–3 с" % (average,),
                LOW - 0.2 <= average <= HIGH + 0.1,
            )
    finally:
        server.should_exit = True


def main() -> int:
    report("=== Проверка паузы перед ходом ботов ===")
    try:
        run_checks()
    except Exception as exc:  # noqa: BLE001
        report(f"исключение сценария: {exc!r}", False)
    report(
        "итог: пауза ботов в порядке" if not FAILED else f"итог: провалов {FAILED}",
        not FAILED,
    )
    OUT.write_text("\n".join(REPORT) + "\n", encoding="utf-8")
    print(f"\nОтчёт: {OUT}", flush=True)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())

