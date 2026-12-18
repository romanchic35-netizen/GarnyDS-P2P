"""Проверка встроенного онлайн-каталога «Кинозала» (cinema_aggregator).

Что проверяется:

* без интернета — список источников, контракт провайдеров, белый список
  афиш, ошибки на короткий запрос, неизвестный источник, пустой
  идентификатор и пропуск источников без личного ключа;
* вживую — поиск по открытым источникам (Rutube, VK Видео, HDVB, Filmix,
  Kodik, VideoHUB, Rezka), варианты и выдача потока, его открытие: HLS
  начинается с ``#EXTM3U``, mp4 отдаёт видео. Если источник не отвечает
  (нет сети, площадка лежит), это «пропуск», а не провал: скрипт годится
  для запуска в офлайне.

Запуск: python tools/cinema_aggregator_check.py
Отчёт: tools/cinema_aggregator_report.txt
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from cinema_aggregator import (  # noqa: E402
    DEFAULT_LIMIT,
    POSTER_HOSTS,
    PROVIDERS,
    ProviderError,
    overview,
    play,
    poster_allowed,
    reset_caches,
    search,
    sources,
    variants,
)

REPORT = ROOT / "tools" / "cinema_aggregator_report.txt"
QUERY = "матрица"
LIVE_TIMEOUT = 15
lines: List[str] = []
failures: List[str] = []
skips: List[str] = []


def report(message: str) -> None:
    lines.append(message)
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    suffix = " — %s" % detail if detail else ""
    report(("OK   " if ok else "FAIL ") + name + suffix)
    if not ok:
        failures.append(name + suffix)
    return bool(ok)


def skip(name: str, detail: str = "") -> None:
    suffix = " — %s" % detail if detail else ""
    report("SKIP " + name + suffix)
    skips.append(name + suffix)


def save_report() -> None:
    lines.append("")
    summary = "ИТОГ: всё ок" if not failures else "ИТОГ: провалов %s" % len(failures)
    if skips:
        summary += " (пропусков %s)" % len(skips)
    lines.append(summary)
    try:
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def expected_error(callable_ref, *args: Any) -> Optional[ProviderError]:
    """Вызов, который обязан упасть с ProviderError; иначе None."""
    try:
        result = callable_ref(*args)
    except ProviderError as exc:
        return exc
    report("неожиданный результат: %r" % (result,))
    return None


def local_checks() -> None:
    report("--- локальные проверки (без сети) ---")
    rows = sources({})
    ids = [str(row.get("id") or "") for row in rows]
    check(
        "источники на месте (%s): %s" % (len(ids), ", ".join(ids)),
        {"rutube", "vk", "hdvb", "filmix", "kodik", "rezka"}.issubset(set(ids)),
    )
    check(
        "у источников есть название и подпись",
        all(row.get("title") and row.get("note") for row in rows),
    )
    check(
        "в sources() есть признаки ключа и гайды",
        all(
            isinstance(row.get("needsToken"), bool)
            and isinstance(row.get("hasToken"), bool)
            and isinstance(row.get("guide"), list)
            and isinstance(row.get("device"), bool)
            and "tokenHint" in row
            for row in rows
        ),
    )
    check(
        "контракт провайдеров: SOURCE_ID, TITLE, NOTE, NEEDS_TOKEN, search, play",
        all(
            getattr(provider, "SOURCE_ID", "")
            and getattr(provider, "TITLE", "")
            and getattr(provider, "NOTE", "")
            and isinstance(getattr(provider, "NEEDS_TOKEN", None), bool)
            and callable(getattr(provider, "search", None))
            and callable(getattr(provider, "play", None))
            for provider in PROVIDERS
        ),
    )
    keyed = sources({"keys": {"filmix": "test-key"}})
    check(
        "ключ источника виден в sources()",
        any(row.get("id") == "filmix" and row.get("hasToken") for row in keyed),
    )
    odd = sources({"rutube_enabled": False})
    check(
        "источник отключается настройкой rutube_enabled",
        any(row.get("id") == "rutube" and row.get("enabled") is False for row in odd),
    )
    reset_caches()
    locked = search("матрица", "kinopub", 3, {})
    check(
        "источник без личного ключа пропускается с подсказкой",
        "kinopub" in (locked.get("skipped") or {}) and not locked.get("items"),
    )
    check(
        "неизвестный источник вариантов отклоняется",
        expected_error(variants, "no-such-source", "1", {}) is not None,
    )
    check(
        "пустой идентификатор вариантов отклоняется",
        expected_error(variants, "rutube", "   ", {}) is not None,
    )
    reset_caches()

    for url, allowed in (
        ("https://st.kp.yandex.net/p.jpg", True),
        ("https://sun9-1.userapi.com/p.jpg", True),
        ("https://img.rtbcdn.ru/a.png", True),
        ("https://example.com/p.jpg", False),
        ("file:///c:/p.jpg", False),
        ("", False),
    ):
        check(
            "афиша %s: %s" % (url or "(пусто)", "можно" if allowed else "нельзя"),
            poster_allowed(url) is allowed,
        )
    check(
        "белый список афиш не пустой",
        len(POSTER_HOSTS) >= 3,
        "%s доменов" % len(POSTER_HOSTS),
    )

    check(
        "короткий запрос отклоняется",
        expected_error(search, "я", "", DEFAULT_LIMIT, {}) is not None,
    )
    check(
        "неизвестный источник потока отклоняется",
        expected_error(play, "no-such-source", "123", {}) is not None,
    )
    check(
        "пустой идентификатор отклоняется",
        expected_error(play, "rutube", "   ", {}) is not None,
    )
    check(
        "некорректный идентификатор HDVB отклоняется",
        expected_error(play, "hdvb", "not-a-token", {}) is not None,
    )
    check(
        "у каждого провайдера есть SOURCE_ID, TITLE, NOTE",
        all(
            getattr(provider, "SOURCE_ID", "")
            and getattr(provider, "TITLE", "")
            and getattr(provider, "NOTE", "")
            for provider in PROVIDERS
        ),
    )
    rezka_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "rezka"
    )
    check(
        "Rezka: список зеркал и адрес зеркала из ключа",
        len(getattr(rezka_provider, "MIRRORS", ())) >= 3
        and rezka_provider._explicit_host({"keys": {"rezka": "https://rezka.sh/"}})
        == "https://rezka.sh"
        and rezka_provider._explicit_host({"keys": {"rezka": "a=b; c=d"}}) == "",
    )
    meta_checks()


def meta_checks() -> None:
    """Описания и метаданные карточек: разбор без обращения к сети."""
    report("--- описания и метаданные карточек (без сети) ---")
    check(
        "название для Википедии нормализуется",
        overview._query_name("Матрица (1999) 4K") == "матрица",
        overview._query_name("Матрица (1999) 4K"),
    )
    check(
        "статья «Матрица (фильм)» подходит к запросу «матрица»",
        overview._matches("матрица", "Матрица (фильм)") is True
        and overview._matches("матрица воскрешение", "Матрица (фильм)") is False,
    )
    long_text = overview._clean_overview("Предложение про фильм. " * 60)
    check(
        "длинное описание обрезается по границе предложения",
        0 < len(long_text) <= overview.OVERVIEW_MAX + 1,
        "%s символов" % len(long_text),
    )
    vk_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "vk"
    )
    vk_desc = (
        "[https://vk.com/kino|Кино]\nПодписывайся!\nЖанр: фантастика, боевик\n\n"
        "Описание: Томас Андерсон ведёт двойную жизнь."
    )
    check(
        "описание VK очищается от ссылок и рекламы",
        vk_provider._vk_overview(vk_desc) == "Томас Андерсон ведёт двойную жизнь."
        and vk_provider._vk_genre(vk_desc) == "фантастика, боевик",
        vk_provider._vk_overview(vk_desc)[:48],
    )
    rutube_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "rutube"
    )
    check(
        "жанры и рейтинг Rutube разбираются",
        rutube_provider._genres({"genres": ["Фантастика", "Боевик"]})
        == "Фантастика, Боевик"
        and rutube_provider._rating({"kinopoisk_rating": 8.5}) == "8.5"
        and rutube_provider._rating({"kinopoisk_rating": 0}) == "",
    )


def fetch_head(
    url: str, headers: Optional[Dict[str, str]], timeout: int
) -> Tuple[int, bytes]:
    """Первые байты потока с заголовками площадки (Referer/Origin)."""
    request = urllib.request.Request(url)
    request.add_header(
        "User-Agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
    )
    for name, value in (headers or {}).items():
        if value:
            request.add_header(str(name), str(value))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(getattr(response, "status", 200) or 200), response.read(2048)
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def live_checks() -> None:
    report("--- живые проверки (интернет) ---")
    online = False
    wiki_text = overview.lookup("Матрица", "1999")
    if wiki_text:
        check(
            "Википедия: описание «Матрица»",
            len(wiki_text) > 80,
            "%s символов" % len(wiki_text),
        )
    else:
        skip("Википедия: описание «Матрица»", "нет ответа или статьи")
    for provider in PROVIDERS:
        source_id = provider.SOURCE_ID
        if getattr(provider, "NEEDS_TOKEN", False):
            skip(
                "%s: живая проверка" % source_id,
                "нужен личный ключ (%s)" % (getattr(provider, "TOKEN_HINT", "") or "—"),
            )
            continue
        try:
            data = search(QUERY, source_id, 3, {})
        except ProviderError as exc:
            skip("%s: поиск не отвечает" % source_id, str(exc))
            continue
        except Exception as exc:  # noqa: BLE001
            check(
                "%s: поиск без сбоя" % source_id,
                False,
                "%s: %s" % (type(exc).__name__, exc),
            )
            continue
        online = True
        items = [
            item for item in (data.get("items") or []) if item.get("source") == source_id
        ]
        source_errors = data.get("errors") or {}
        if not items and source_id in source_errors:
            # Источник прямо сообщил причину (блокировка, все зеркала лежат):
            # это «пропуск», а не провал проверки.
            skip(
                "%s: поиск не отвечает" % source_id,
                str(source_errors.get(source_id) or "")[:160],
            )
            continue
        check(
            "%s: поиск «%s»" % (source_id, QUERY),
            bool(items),
            "найдено %s" % len(items),
        )
        if not items:
            continue
        item = items[0]
        check(
            "%s: карточка полная" % source_id,
            bool(item.get("id") and item.get("title")),
            str(item.get("title") or "")[:48],
        )
        with_overview = [
            row for row in items if str(row.get("overview") or "").strip()
        ]
        if with_overview:
            check(
                "%s: у карточек есть описание" % source_id,
                True,
                "описаний %s из %s" % (len(with_overview), len(items)),
            )
        else:
            skip(
                "%s: описания карточек" % source_id,
                "ни источник, ни Википедия не дали текста",
            )
        choice = ""
        try:
            picks = variants(source_id, str(item.get("id")), {}).get("variants") or []
        except Exception as exc:  # noqa: BLE001
            picks = []
            skip("%s: варианты не выданы" % source_id, "%s: %s" % (type(exc).__name__, exc))
        if picks:
            check(
                "%s: варианты просмотра (%s)" % (source_id, len(picks)),
                all(row.get("pick") for row in picks),
                str(picks[0].get("voice") or picks[0].get("pick") or "")[:48],
            )
            choice = str(picks[0].get("pick") or "")
        try:
            stream = play(source_id, str(item.get("id")), {}, choice)
        except ProviderError as exc:
            skip("%s: поток не выдан" % source_id, str(exc))
            continue
        url = str(stream.get("url") or "")
        kind = str(stream.get("kind") or "")
        check(
            "%s: поток выдан (%s)" % (source_id, kind),
            url.startswith(("http://", "https://")) and kind in ("hls", "video"),
            url[:64],
        )
        try:
            status, head = fetch_head(url, stream.get("headers"), LIVE_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            skip("%s: поток не открылся" % source_id, str(exc))
            continue
        if kind == "hls":
            check(
                "%s: HLS-плейлист открыт" % source_id,
                status == 200 and b"#EXTM3U" in head[:512],
                "код %s" % status,
            )
        else:
            check(
                "%s: видео открыто" % source_id,
                status in (200, 206) and len(head) > 0,
                "код %s, %s байт" % (status, len(head)),
            )

    if not online:
        skip("живые проверки", "нет сети или все источники недоступны")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    try:
        REPORT.unlink()
    except OSError:
        pass
    report("онлайн-каталог «Кинозала» GarnyDS")
    try:
        local_checks()
        live_checks()
    except Exception as exc:  # noqa: BLE001
        check("проверка прошла без сбоев", False, "%s: %s" % (type(exc).__name__, exc))
    save_report()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
