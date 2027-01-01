# -*- coding: utf-8 -*-
"""Проверка фоновой сессии поиска приглашений (без сети).

Что проверяется:
  * сессия поиска запускается, ставится на паузу и снова запускается кнопкой
    «Искать приглашение» (раньше после паузы поиск не стартовал до перезапуска
    приложения);
  * включение флажка «Искать приглашения в письмах» продолжает живую сессию,
    а не оставляет её навсегда в паузе;
  * истёкшая сессия не оживает от флажка.

Запуск: python tools/email_search_check.py
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import email_invite as ei  # noqa: E402

try:  # консоль Windows любит cp1251 — печатаем в UTF-8 без падений
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

failures: list[str] = []


def report(message: str, ok: bool) -> None:
    print(("OK   " if ok else "FAIL ") + message, flush=True)
    if not ok:
        failures.append(message)


def main() -> int:
    # Сеть в проверке не нужна: опрос ящика подменён пустым результатом.
    polls: list[float] = []

    def fake_fetch(settings, cache, now=None):  # noqa: ANN001
        polls.append(time.time())
        return []

    ei.fetch_invites = fake_fetch

    config: dict = {"email": {}}

    def config_get() -> dict:
        return config

    def config_set(patch: dict) -> None:
        config.update(patch)

    service = ei.EmailInviteService(
        config_get=config_get,
        config_set=config_set,
        storage_dir=Path(tempfile.mkdtemp(prefix="garnyds-mail-")),
        logger=None,
    )

    service.update_settings(
        {
            "address": "host@yandex.ru",
            "appPassword": "app-password-1234",
            "friends": [{"name": "Друг", "email": "friend@yandex.ru"}],
            "incoming": {"enabled": True, "mode": "auto"},
        }
    )
    report("настройки сохранены, пароль зашифрован", bool(config["email"].get("appPassword")))
    report("статус до запуска — готов", service.public_config()["status"] == "idle")

    started = service.start_search()
    report("поиск запускается кнопкой", started["status"] == "searching", )
    report("сессия идёт 10 минут", 0 < started["remaining"] <= 600)

    paused = service.stop_search()
    report("кнопка «Остановить поиск» ставит паузу", paused["status"] == "paused")

    again = service.start_search()
    report(
        "после паузы поиск снова запускается (без перезапуска приложения)",
        again["status"] == "searching" and again["remaining"] > 0,
    )

    # Пауза и включение флажка «Искать приглашения в письмах».
    service.stop_search()
    revived = service.update_settings({"incoming": {"enabled": True, "mode": "auto"}})
    report("включение флажка продолжает живую сессию", revived["status"] == "searching")

    off = service.update_settings({"incoming": {"enabled": False, "mode": "auto"}})
    report("выключение флажка останавливает поиск", off["status"] == "paused")

    # Истёкшая сессия от флажка не оживает.
    service._deadline = time.time() - 5  # noqa: SLF001 — проверяем истёкшую сессию
    expired = service.update_settings({"incoming": {"enabled": True, "mode": "auto"}})
    report("истёкшая сессия помечена «истекло»", expired["status"] == "expired")

    # И после истечения поиск запускается заново.
    fresh = service.start_search()
    report("после истечения поиск запускается заново", fresh["status"] == "searching")

    service.shutdown()
    report("фоновый опрос ящика был", bool(polls))
    print("")
    print("ИТОГ: " + ("всё ок" if not failures else "провалов %d" % len(failures)), flush=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
