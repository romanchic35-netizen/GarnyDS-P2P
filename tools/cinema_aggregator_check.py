"""Проверка встроенного онлайн-каталога «Кинозала» (cinema_aggregator).

Что проверяется:

* без интернета — список источников (Rutube, VK Видео, HDVB, Kodik) и
  отсутствие полей удалённого окна «Ключи источников», контракт провайдеров,
  белый список афиш, ошибки на короткий запрос, неизвестный источник, пустой
  идентификатор, отключение источника настройкой, а также разбор
  мастер-плейлистов HLS и выбор качества (Rutube, VK, HDVB);
* без интернета — метаданные карточек (вид «Фильм»/«Сериал», озвучка,
  чистое название, длительность), порядок выдачи каталога (свежие /
  популярные / рейтинг / название) и фильтр «Без трейлеров (> 40 мин)»;
* вживую — поиск по открытым источникам (Rutube, VK Видео, HDVB, Kodik),
  варианты и выдача потока, его открытие: HLS начинается с ``#EXTM3U``,
  mp4 отдаёт видео. Если источник не отвечает (нет сети, площадка лежит),
  это «пропуск», а не провал: скрипт годится для запуска в офлайне.

Запуск: python tools/cinema_aggregator_check.py
Отчёт: tools/cinema_aggregator_report.txt
"""

from __future__ import annotations

import inspect
import socket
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
from cinema_aggregator import net as catalog_net  # noqa: E402
from cinema_aggregator import service as catalog_service  # noqa: E402
from cinema_aggregator.providers import common as provider_common  # noqa: E402

REPORT = ROOT / "tools" / "cinema_aggregator_report.txt"
QUERY = "матрица"
LIVE_TIMEOUT = 15
SOURCE_IDS = ["rutube", "vk", "hdvb", "kodik"]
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
        ids == SOURCE_IDS,
    )
    check(
        "у источников есть название и подпись",
        all(row.get("title") and row.get("note") for row in rows),
    )
    check(
        "в sources() нет полей окна «Ключи источников»",
        all(
            not any(
                name in row
                for name in (
                    "needsToken",
                    "hasToken",
                    "tokenHint",
                    "helpUrl",
                    "guide",
                    "device",
                )
            )
            for row in rows
        ),
    )
    check(
        "у провайдеров нет полей окна ключей (NEEDS_TOKEN, TOKEN_HINT, GUIDE, device_code)",
        all(
            not hasattr(provider, name)
            for provider in PROVIDERS
            for name in (
                "NEEDS_TOKEN",
                "TOKEN_HINT",
                "HELP_URL",
                "GUIDE",
                "device_code",
                "device_token",
            )
        ),
    )
    check(
        "контракт провайдеров: SOURCE_ID, TITLE, NOTE, search, play",
        all(
            getattr(provider, "SOURCE_ID", "")
            and getattr(provider, "TITLE", "")
            and getattr(provider, "NOTE", "")
            and callable(getattr(provider, "search", None))
            and callable(getattr(provider, "play", None))
            for provider in PROVIDERS
        ),
    )
    odd = sources({"rutube_enabled": False})
    check(
        "источник отключается настройкой rutube_enabled",
        any(row.get("id") == "rutube" and row.get("enabled") is False for row in odd),
    )
    reset_caches()
    gone = search("матрица", "filmix", 3, {})
    check(
        "удалённый источник (filmix) больше не ищется",
        not gone.get("items") and not gone.get("errors"),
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
        ("https://filmix.my/p.jpg", False),
        ("https://thumbs.filmixapp.me/i/1.jpg", False),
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
    kodik_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "kodik"
    )
    check(
        "Kodik: адрес API из настроек kodik_api",
        kodik_provider._api({}) == provider_common.KODIK_API
        and kodik_provider._api({"kodik_api": "https://kodik.example/"})
        == "https://kodik.example"
        and kodik_provider._api({"kodik_api": "ftp://bad"})
        == provider_common.KODIK_API,
    )
    check(
        "Kodik: открытый токен API не пустой",
        len(str(provider_common.KODIK_PUBLIC_TOKEN)) >= 16,
    )
    net_dns = str(
        catalog_net.connection_error(
            urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        )
    )
    net_timeout = str(
        catalog_net.connection_error(urllib.error.URLError(TimeoutError("timed out")))
    )
    net_refused = str(
        catalog_net.connection_error(OSError("[Errno 10061] connection refused"))
    )
    check(
        "net: DNS-сбой, таймаут и отказ соединения называются по-русски",
        net_dns == "нет соединения (домен не найден: DNS)"
        and net_timeout == "нет соединения (таймаут)"
        and net_refused == "нет соединения (сервер отклонил подключение)"
        and "<urlopen" not in net_dns,
        "%s | %s" % (net_dns, net_timeout),
    )
    meta_checks()
    quality_checks()
    quality_extra_checks()
    episode_checks()
    sorts_checks()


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


def quality_checks() -> None:
    """Качества источников: разбор плейлистов и выбор разрешения без сети."""
    report("--- качества и выбор разрешения (без сети) ---")
    master = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720",
            "720/index.m3u8",
            "#EXT-X-STREAM-INF:BANDWIDTH=2100000,RESOLUTION=1920x1080",
            "1080/index.m3u8",
            "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=854x480",
            "https://cdn.example/480/index.m3u8",
            "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720",
            "720b/index.m3u8",
        ]
    )
    rows = provider_common.hls_streams(
        master, "https://cdn.example/master/index.m3u8"
    )
    check(
        "мастер-плейлист HLS: разрешения по убыванию, дубли убраны, ссылки полные",
        [height for height, _link in rows] == [1080, 720, 480]
        and rows[0][1] == "https://cdn.example/master/1080/index.m3u8"
        and rows[1][1] == "https://cdn.example/master/720/index.m3u8"
        and rows[2][1] == "https://cdn.example/480/index.m3u8",
    )
    check(
        "медиа-плейлист без RESOLUTION не даёт разрешений",
        provider_common.hls_streams(
            "#EXTM3U\n#EXTINF:4,\nseg0.ts\n", "https://a.example/b.m3u8"
        )
        == [],
    )
    check(
        "подпись качества и разбор выбора q:",
        provider_common.quality_label(1080) == "1080p"
        and provider_common.quality_label("720p") == "720p"
        and provider_common.pick_height("q:720", "") == 720
        and provider_common.pick_height("q:auto", "Авто") == 0
        and provider_common.pick_height("", "1080p") == 1080,
    )

    rutube_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "rutube"
    )
    rutube_video = "0" * 32
    rutube_provider._STREAM_CACHE.put(
        rutube_video,
        {
            "master": "https://bl.rutube.ru/master.m3u8",
            "streams": [
                (1080, "https://bl.rutube.ru/1080.m3u8"),
                (720, "https://bl.rutube.ru/720.m3u8"),
            ],
            "title": "Матрица",
        },
    )
    # Ряд серий этой проверке не нужен: пустой кэш избавляет от поиска в сети.
    rutube_provider._EPISODES_CACHE.put(rutube_video, [])
    rutube_rows = rutube_provider.variants(rutube_video, {})
    check(
        "Rutube: варианты качества из мастер-плейлиста",
        [row["pick"] for row in rutube_rows] == ["q:auto", "q:1080", "q:720"]
        and [row["quality"] for row in rutube_rows] == ["Авто", "1080p", "720p"],
    )
    rutube_picked = rutube_provider.play(rutube_video, {}, "q:720")
    rutube_auto = rutube_provider.play(rutube_video, {}, "q:auto")
    check(
        "Rutube: выбор качества отдаёт нужный поток, «Авто» — мастер",
        rutube_picked["url"] == "https://bl.rutube.ru/720.m3u8"
        and rutube_auto["url"] == "https://bl.rutube.ru/master.m3u8",
    )


def quality_extra_checks() -> None:
    """Качества VK и HDVB, передача разрешения в play и контракт источников."""
    vk_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "vk"
    )
    vk_files = {
        "mp4_1080": "https://vk.example/1080.mp4",
        "mp4_720": {"url": "https://vk.example/720.mp4"},
        "video_480": "https://vk.example/480.mp4",
        "hls": "https://vk.example/index.m3u8",
    }
    check(
        "VK: разрешения из files (mp4_/url<q>/video_) без hls",
        [height for height, _link in vk_provider._quality_urls(vk_files)]
        == [1080, 720, 480],
    )
    vk_provider._VIDEO_CACHE.put(
        "%s|-1_123" % vk_provider.CLIENT_ID,
        {"files": vk_files, "title": "Матрица"},
    )
    # Серий у этого ролика нет: пустой кэш избавляет от поиска в сети.
    vk_provider._EPISODES_CACHE.put("-1_123", [])
    vk_rows = vk_provider.variants("-1_123", {})
    vk_chosen = vk_provider.play("-1_123", {}, "", "720p")
    check(
        "VK: варианты и поток по выбранному разрешению",
        [row["quality"] for row in vk_rows] == ["1080p", "720p", "480p"]
        and vk_chosen["url"] == "https://vk.example/720.mp4",
    )

    hdvb_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "hdvb"
    )
    hdvb_token = "a" * 32
    hdvb_provider._STREAM_CACHE.put(
        hdvb_token,
        {
            "url": "https://cdn.example/master.m3u8",
            "kind": "hls",
            "title": "",
            "headers": {"Referer": "https://vid.example/"},
            "streams": [
                (1080, "https://cdn.example/1080.m3u8"),
                (480, "https://cdn.example/480.m3u8"),
            ],
        },
    )
    hdvb_rows = hdvb_provider.variants(hdvb_token, {})
    hdvb_low = hdvb_provider.play(hdvb_token, {}, "q:480")
    check(
        "HDVB: варианты из мастер-плейлиста и поток выбранного разрешения",
        [row["quality"] for row in hdvb_rows] == ["Авто", "1080p", "480p"]
        and hdvb_low["url"] == "https://cdn.example/480.m3u8",
    )

    check(
        "service: качество нормализуется («Авто» → auto, «720p», «1080» → 1080p)",
        catalog_service._quality_text("Авто") == "auto"
        and catalog_service._quality_text("720p") == "720p"
        and catalog_service._quality_text("1080") == "1080p",
    )

    class _OldPlay:
        @staticmethod
        def play(ident, cfg, pick=""):
            return {"url": "https://old.example/" + pick}

    class _NewPlay:
        @staticmethod
        def play(ident, cfg, pick="", quality=""):
            return {"url": "https://new.example/" + pick + "/" + quality}

    check(
        "service: без quality зовётся старый контракт, с quality — новый",
        catalog_service._provider_play(_OldPlay, "1", {}, "p", "720p")["url"]
        == "https://old.example/p"
        and catalog_service._provider_play(_NewPlay, "1", {}, "q", "720p")["url"]
        == "https://new.example/q/720p",
    )

    check(
        "варианты есть у всех источников: Rutube, VK, HDVB, Kodik",
        all(
            callable(getattr(provider, "variants", None))
            for provider in PROVIDERS
        ),
    )
    check(
        "качество в play принимают Rutube, VK и HDVB",
        all(
            "quality" in inspect.signature(provider.play).parameters
            for provider in PROVIDERS
            if provider.SOURCE_ID in ("rutube", "vk", "hdvb")
        ),
    )
    kodik_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "kodik"
    )
    kodik_rows = kodik_provider.variants.__doc__ or ""
    check(
        "Kodik: варианты — переводы и серии, а не качество",
        "переводы" in kodik_rows.lower(),
    )


def episode_checks() -> None:
    """Сериалы из роликов: склейка серий Rutube и VK, выбор ``e:`` без сети."""
    report("--- сериалы: серии, сезон и выбор e: (без сети) ---")
    check(
        "номер сезона и серии разбирается из названия",
        provider_common.episode_number("Ну погоди! Серия 3") == (1, 3)
        and provider_common.episode_number("Ну, погоди — 4 серия") == (1, 4)
        and provider_common.episode_number("Сериал S02E07") == (2, 7)
        and provider_common.episode_number("2 сезон 5 серия") == (2, 5)
        and provider_common.episode_number("Ну погоди — выпуск 6") == (1, 6)
        and provider_common.episode_number("Матрица (1999)") == (0, 0)
        and provider_common.episode_number("Сборник серий 1-10") == (0, 0)
        and provider_common.episode_number("1-10 серия") == (0, 0),
    )
    check(
        "«16 серий» — это число серий, а не серия №16",
        provider_common.episode_number("Ну, погоди! 16 серий (1969-1986)") == (0, 0)
        and provider_common.episode_number("Ну, погоди! Выпуск 8 (16 серий)") == (1, 8),
    )
    check(
        "базовое название склеивает серии разных каналов",
        provider_common.episode_base_title("Ну погоди! Серия 3 (1986)")
        == provider_common.episode_base_title("Ну, погоди — 4 серия")
        == "ну погоди"
        and provider_common.episode_base_title("Матрица (1999)") == "матрица",
        provider_common.episode_base_title("Ну погоди! Серия 3 (1986)"),
    )
    check(
        "шумные пометки не мешают ключу: коллекция, студия, латиница, апскейл",
        provider_common.episode_base_title(
            "Ну погоди! Выпуск 8 Золотая коллекция Союзмультфильм"
        )
        == "ну погоди"
        and provider_common.episode_base_title(
            "Ну, погоди — 4 серия (Nu Pogody) AI-upscaled"
        )
        == "ну погоди"
        and provider_common.episode_base_title("Фиксики 52 серия _720p") == "фиксики",
    )
    check(
        "подпись плейлиста склоняется по числу серий",
        provider_common.playlist_note(13) == "Плейлист · 13 серий"
        and provider_common.playlist_note(2) == "Плейлист · 2 серии"
        and provider_common.playlist_note(1) == "Плейлист · 1 серия"
        and provider_common.playlist_note(21) == "Плейлист · 21 серия",
    )

    rutube_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "rutube"
    )
    rutube_first = "a" * 32
    rutube_second = "b" * 32
    rutube_dup = "c" * 32
    rutube_collection = "d" * 32
    rutube_movie = "e" * 32
    rutube_search = {
        "results": [
            {"id": rutube_first, "title": "Ну погоди! Серия 1", "duration": 600},
            {"id": rutube_second, "title": "Ну погоди! 2 серия", "duration": 610},
            {"id": rutube_dup, "title": "Ну погоди! Серия 1", "duration": 600},
            {
                "id": rutube_collection,
                "title": "Ну погоди! Сборник серий 1-10",
                "duration": 6000,
            },
            {"id": rutube_movie, "title": "Матрица (1999)", "duration": 5400},
        ]
    }
    rutube_provider._STREAM_CACHE.put(
        rutube_first,
        {
            "master": "https://bl.rutube.ru/first.m3u8",
            "streams": [],
            "title": "Ну погоди! Серия 1",
        },
    )
    rutube_provider._STREAM_CACHE.put(
        rutube_second,
        {
            "master": "https://bl.rutube.ru/second.m3u8",
            "streams": [],
            "title": "Ну погоди! 2 серия",
        },
    )
    rutube_provider._EPISODES_CACHE.clear()
    original_fetch = rutube_provider.fetch_json
    rutube_provider.fetch_json = lambda *args, **kwargs: rutube_search
    try:
        rutube_episode_rows = rutube_provider.variants(rutube_first, {})
    finally:
        rutube_provider.fetch_json = original_fetch
    check(
        "Rutube: серии склеиваются по номерам, дубль и сборник отброшены",
        [row["episode"] for row in rutube_episode_rows] == [1, 2]
        and [row["season"] for row in rutube_episode_rows] == [1, 1]
        and [row["pick"] for row in rutube_episode_rows]
        == [
            "e:1:1:%s:q:0" % rutube_first,
            "e:1:2:%s:q:0" % rutube_second,
        ],
        ", ".join(row["pick"] for row in rutube_episode_rows),
    )
    rutube_selected = rutube_provider.play(
        rutube_first, {}, "e:1:2:%s:q:0" % rutube_second
    )
    check(
        "Rutube: выбор серии включает поток её ролика",
        rutube_selected["url"] == "https://bl.rutube.ru/second.m3u8"
        and rutube_selected["title"] == "Ну погоди! 2 серия",
        rutube_selected["url"],
    )
    check(
        "Rutube: разбор выбора e: даёт ролик серии и качество",
        rutube_provider._pick_video("e:1:2:%s:q:720" % rutube_second)
        == (rutube_second, "q:720")
        and rutube_provider._pick_video("e:1:2:%s:q:0" % rutube_second)
        == (rutube_second, "q:0")
        and rutube_provider._pick_video("q:1080") == ("", "q:1080")
        and rutube_provider._pick_video("e:1:2:bad:q:0") == ("", ""),
    )
    # Разрешения серии: спрашиваются у первой серии ряда один раз, а строки
    # «серия × качество» дают селектор качества и внутри сериала.
    rutube_quality_id = "f" * 32
    rutube_provider._STREAM_CACHE.put(
        rutube_quality_id,
        {
            "master": "https://bl.rutube.ru/quality.m3u8",
            "streams": [
                (1080, "https://bl.rutube.ru/quality1080.m3u8"),
                (720, "https://bl.rutube.ru/quality720.m3u8"),
            ],
            "title": "Ну погоди! Серия 3",
        },
    )
    rutube_heights = rutube_provider._episode_qualities(
        [{"id": rutube_quality_id, "season": 1, "episode": 3}]
    )
    rutube_quality_rows = rutube_provider._episode_rows(
        [
            {
                "id": rutube_first,
                "season": 1,
                "episode": 1,
                "title": "Ну погоди! Серия 1",
                "duration": 600,
            }
        ],
        rutube_heights,
    )
    check(
        "Rutube: у серии выбор качества — «Авто» и разрешения мастера",
        rutube_heights == [1080, 720]
        and [row["quality"] for row in rutube_quality_rows]
        == ["Авто", "1080p", "720p"]
        and [row["pick"] for row in rutube_quality_rows]
        == [
            "e:1:1:%s:q:0" % rutube_first,
            "e:1:1:%s:q:1080" % rutube_first,
            "e:1:1:%s:q:720" % rutube_first,
        ],
        ", ".join(row["pick"] for row in rutube_quality_rows),
    )

    vk_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "vk"
    )
    vk_first = "-1_101"
    vk_second = "-1_102"
    vk_foreign = "-5_201"
    vk_provider._VIDEO_CACHE.put(
        "%s|%s" % (vk_provider.CLIENT_ID, vk_first),
        {
            "id": 101,
            "owner_id": -1,
            "title": "Ну погоди серия 1",
            "files": {"mp4_720": "https://vk.example/first.mp4"},
        },
    )
    vk_provider._VIDEO_CACHE.put(
        "%s|%s" % (vk_provider.CLIENT_ID, vk_second),
        {
            "id": 102,
            "owner_id": -1,
            "title": "Ну погоди серия 2",
            "files": {"mp4_720": "https://vk.example/second.mp4"},
        },
    )
    vk_search = [
        {"id": 101, "owner_id": -1, "title": "Ну погоди серия 1", "duration": 600},
        {"id": 102, "owner_id": -1, "title": "Ну погоди серия 2", "duration": 600},
        {"id": 201, "owner_id": -5, "title": "Ну погоди серия 2", "duration": 600},
        {"id": 301, "owner_id": -1, "title": "Матрица", "duration": 5400},
    ]
    vk_provider._EPISODES_CACHE.clear()
    original_search = vk_provider._search_raw
    vk_provider._search_raw = lambda *args, **kwargs: vk_search
    try:
        vk_episode_rows = vk_provider.variants(vk_first, {})
    finally:
        vk_provider._search_raw = original_search
    check(
        "VK: серии склеиваются по номерам, дубль с чужого канала отброшен",
        sorted({row["episode"] for row in vk_episode_rows}) == [1, 2]
        and all(row["season"] == 1 for row in vk_episode_rows)
        and all(vk_foreign not in row["pick"] for row in vk_episode_rows),
        ", ".join(row["pick"] for row in vk_episode_rows),
    )
    # У серии — своя строка «Авто» и по строке на каждое mp4-качество:
    # разрешения спрашиваются у первой серии (video.get уже в кэше).
    check(
        "VK: у серии выбор качества — «Авто» и mp4-разрешения",
        [row["quality"] for row in vk_episode_rows]
        == ["Авто", "720p", "Авто", "720p"]
        and [row["pick"] for row in vk_episode_rows]
        == [
            "e:1:1:%s:q:0" % vk_first,
            "e:1:1:%s:q:720" % vk_first,
            "e:1:2:%s:q:0" % vk_second,
            "e:1:2:%s:q:720" % vk_second,
        ],
        ", ".join(row["pick"] for row in vk_episode_rows),
    )
    vk_selected = vk_provider.play(vk_first, {}, "e:1:2:%s:q:0" % vk_second)
    check(
        "VK: выбор серии отдаёт поток её ролика",
        vk_selected["url"] == "https://vk.example/second.mp4"
        and all(vk_foreign not in row["pick"] for row in vk_episode_rows),
        vk_selected["url"],
    )

    reset_caches()
    service_rows = catalog_service.variants("rutube", rutube_first, {})
    check(
        "service: серии доходят до интерфейса числами сезона и серии",
        any(
            row.get("season") == 1 and row.get("episode") == 2
            for row in service_rows.get("variants", [])
        ),
        str(service_rows.get("variants", []))[:120],
    )
    check(
        "service: у серий есть название и длительность для списка в деталях",
        all(
            row.get("title")
            for row in service_rows.get("variants", [])
        )
        and any(
            row.get("duration") == 600
            for row in service_rows.get("variants", [])
        ),
        str(service_rows.get("variants", []))[:160],
    )
    reset_caches()

    # Поиск сворачивает серии одного сериала в одну карточку-плейлист:
    # отдельными карточками остаются ролики вне плейлиста.
    rutube_provider._EPISODES_CACHE.clear()
    rutube_playlist_search = {
        "results": [
            {"id": "1" * 32, "title": "Ну погоди! Серия 1", "duration": 600},
            {"id": "2" * 32, "title": "Ну погоди! Серия 2", "duration": 610},
            {"id": "3" * 32, "title": "Ну погоди! Серия 3", "duration": 620},
            {"id": "4" * 32, "title": "Фиксики. Серия 5", "duration": 300},
            {"id": "5" * 32, "title": "Матрица (1999)", "duration": 5400},
        ]
    }
    original_fetch = rutube_provider.fetch_json
    rutube_provider.fetch_json = lambda *args, **kwargs: rutube_playlist_search
    try:
        rutube_playlist = rutube_provider.search("ну погоди", 12, {})
    finally:
        rutube_provider.fetch_json = original_fetch
    check(
        "Rutube: три серии — одна карточка-плейлист, серии скрыты",
        [row["title"] for row in rutube_playlist]
        == ["Ну погоди! Серия 1", "Фиксики. Серия 5", "Матрица (1999)"]
        and rutube_playlist[0].get("playlist") is True
        and rutube_playlist[0].get("episodes") == 3
        and rutube_playlist[0].get("note") == "Плейлист · 3 серии"
        and rutube_playlist[0].get("kind") == "serial"
        and [
            part.get("episode")
            for part in rutube_playlist[0].get("parts") or []
        ]
        == [1, 2, 3]
        and all("playlist" not in row for row in rutube_playlist[1:]),
        ", ".join(row["title"] for row in rutube_playlist),
    )
    rutube_provider._EPISODES_CACHE.clear()

    vk_provider._EPISODES_CACHE.clear()
    vk_playlist_raw = [
        {
            "id": 101, "owner_id": -1, "title": "Ну погоди серия 1",
            "duration": 600,
            "files": {"mp4_720": "https://vk.example/p1.mp4"},
        },
        {
            "id": 102, "owner_id": -1, "title": "Ну погоди серия 2",
            "duration": 610,
            "files": {"mp4_720": "https://vk.example/p2.mp4"},
        },
        {
            "id": 103, "owner_id": -1, "title": "Ну погоди серия 3",
            "duration": 620,
            "files": {"mp4_720": "https://vk.example/p3.mp4"},
        },
        {
            "id": 501, "owner_id": -1, "title": "Фиксики серия 5",
            "duration": 300,
            "files": {"mp4_720": "https://vk.example/f5.mp4"},
        },
        {
            "id": 601, "owner_id": -1, "title": "Матрица",
            "duration": 5400,
            "files": {"mp4_720": "https://vk.example/m.mp4"},
        },
    ]
    vk_playlist_videos = {
        "%s_%s" % (row["owner_id"], row["id"]): row for row in vk_playlist_raw
    }
    original_search_raw = vk_provider._search_raw
    original_video = vk_provider._video
    vk_provider._search_raw = lambda *args, **kwargs: vk_playlist_raw
    vk_provider._video = lambda ident, options: vk_playlist_videos.get(ident, {})
    try:
        vk_playlist = vk_provider.search("ну погоди", 12, {})
    finally:
        vk_provider._search_raw = original_search_raw
        vk_provider._video = original_video
    check(
        "VK: три серии — одна карточка-плейлист, серии скрыты",
        [row["title"] for row in vk_playlist]
        == ["Ну погоди серия 1", "Фиксики серия 5", "Матрица"]
        and vk_playlist[0].get("playlist") is True
        and vk_playlist[0].get("episodes") == 3
        and vk_playlist[0].get("note") == "Плейлист · 3 серии"
        and [
            part.get("episode")
            for part in vk_playlist[0].get("parts") or []
        ]
        == [1, 2, 3]
        and all("playlist" not in row for row in vk_playlist[1:]),
        ", ".join(row["title"] for row in vk_playlist),
    )
    vk_provider._EPISODES_CACHE.clear()
    reset_caches()


def sorts_checks() -> None:
    """Вид тайтла, метаданные карточек, сортировка и фильтр трейлеров."""
    report("--- сериалы, метаданные и сортировка (без сети) ---")
    check(
        "вид тайтла: фильм / сериал по названию и описанию",
        provider_common.detect_kind("Матрица (1999)") == "movie"
        and provider_common.detect_kind("Игра престолов — сериал") == "serial"
        and provider_common.detect_kind("Фильм 1-4 серия") == "serial"
        and provider_common.detect_kind("Сериал", "S01E02 вышел вчера") == "serial"
        and provider_common.detect_kind("Матрица", "1 сезон, 4 серия") == "serial"
        and provider_common.detect_kind("Матрица", "Нео выбирает красную таблетку")
        == "movie",
    )
    check(
        "озвучка распознаётся: дубляж, многоголосый, оригинал, LostFilm",
        provider_common.detect_voice("Дублированный") == "Дубляж"
        and provider_common.detect_voice("многоголосый закадровый") == "Многоголосый"
        and provider_common.detect_voice("Оригинал") == "Оригинал"
        and provider_common.detect_voice("LostFilm") == "LostFilm"
        and provider_common.detect_voice("") == "",
    )
    check(
        "название очищается от пометок площадок",
        provider_common.clean_title("[18-2] / Матрица (1999)") == "Матрица"
        and provider_common.clean_title("[HDVB] Титаник") == "Титаник"
        and provider_common.clean_title("Титаник — rutube.ru") == "Титаник"
        and provider_common.clean_title("") == "",
    )
    check(
        "длительность подписью: часы + минуты, минуты, пусто",
        provider_common.human_duration(5520) == "1 ч 32 мин"
        and provider_common.human_duration(2400) == "40 мин"
        and provider_common.human_duration(0) == "",
    )
    check(
        "service: порядки выдачи и порог «Без трейлеров (> 40 мин)»",
        catalog_service.SORTS == ("fresh", "views", "rating", "title")
        and catalog_service.DEFAULT_SORT == "fresh"
        and catalog_service.FULL_DURATION == 2400,
    )
    rows = [
        {"title": "Матрица (1999)", "year": "1999", "published_ts": 100,
         "views": 10, "rating": "8.5", "duration": 5520},
        {"title": "Матрица: Перезагрузка", "year": "2003", "published_ts": 300,
         "views": 500, "rating": "7.0", "duration": 8280},
        {"title": "Матрица — трейлер", "year": "2021", "published_ts": 500,
         "views": 1, "rating": "", "duration": 90},
        {"title": "HDVB фильм", "year": "2024", "published_ts": 0,
         "views": 0, "rating": "9.1", "duration": 0},
    ]
    fresh = catalog_service._sorted_items(rows, "матрица", "fresh")
    by_views = catalog_service._sorted_items(rows, "матрица", "views")
    by_rating = catalog_service._sorted_items(rows, "матрица", "rating")
    by_title = catalog_service._sorted_items(rows, "матрица", "title")
    check(
        "service: свежие (по дате), популярные, рейтинг и название",
        fresh[0]["title"] == "Матрица — трейлер"
        and fresh[-1]["title"] == "HDVB фильм"
        and by_views[0]["title"] == "Матрица: Перезагрузка"
        and by_rating[0]["title"] == "HDVB фильм"
        and [row["title"] for row in by_title]
        == sorted(row["title"] for row in rows),
    )
    mixed = rows + [
        {"title": "Ну погоди", "year": "1969", "published_ts": 0,
         "views": 0, "rating": "", "duration": 0,
         "playlist": True, "episodes": 13},
    ]
    check(
        "service: плейлисты поднимаются наверх при любом порядке",
        all(
            catalog_service._sorted_items(mixed, "матрица", order)[0][
                "title"
            ]
            == "Ну погоди"
            for order in catalog_service.SORTS
        ),
    )
    kept = catalog_service._long_enough(rows, catalog_service.FULL_DURATION)
    check(
        "service: «Без трейлеров (> 40 мин)» убирает ролик 90 с, 0 с остаётся",
        [row["title"] for row in kept]
        == ["Матрица (1999)", "Матрица: Перезагрузка", "HDVB фильм"],
    )
    empty = search(
        "матрица",
        "",
        3,
        {
            "rutube_enabled": False,
            "vk_enabled": False,
            "hdvb_enabled": False,
            "kodik_enabled": False,
        },
        "no-such-order",
        2400,
    )
    check(
        "service: неизвестный порядок сводится к свежим, порог сохраняется",
        not empty.get("items")
        and empty.get("sort") == "fresh"
        and empty.get("min_duration") == 2400,
    )
    check(
        "источники больше не «только фильмы»: сериалы ищут все четыре",
        all(not getattr(provider, "FILMS_ONLY", False) for provider in PROVIDERS),
    )

    rutube_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "rutube"
    )
    rutube_item = rutube_provider._item(
        {
            "id": "a" * 32,
            "title": "Игра престолов сериал",
            "duration": 3600,
            "description": "Дубляж. 1 сезон, серия 1",
            "created_ts": 1700000000,
            "hits": 4200,
            "movie_meta": {"genres": ["Фэнтези"], "kinopoisk_rating": 9.1},
            "thumbnail_url": "https://img.rtbcdn.ru/p.jpg",
            "video_url": "https://rutube.ru/video/" + "a" * 32 + "/",
            "category": {"id": 22},
        }
    )
    check(
        "Rutube: карточка отдаёт вид, дату, просмотры и озвучку",
        rutube_item["kind"] == "serial"
        and rutube_item["published_ts"] == 1700000000
        and rutube_item["views"] == 4200
        and rutube_item["voice"] == "Дубляж"
        and rutube_item["duration"] == 3600
        and rutube_item["note"] == "Rutube · сериал",
        "%s · %s" % (rutube_item["kind"], rutube_item["voice"]),
    )

    vk_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "vk"
    )
    vk_item = vk_provider._video_item(
        {
            "type": "video",
            "id": 55,
            "owner_id": -1,
            "title": "Мультфильм",
            "description": "Описание: многоголосый перевод, 2 сезон",
            "duration": 2500,
            "date": 1710000000,
            "views": 1500,
            "files": {"mp4_720": "https://vk.example/720.mp4"},
            "image": [{"url": "https://sun9-1.userapi.com/p.jpg", "width": 400}],
            "share_url": "https://vk.com/video-1_55",
        }
    )
    check(
        "VK: карточка отдаёт вид, дату, просмотры и озвучку",
        vk_item is not None
        and vk_item["kind"] == "serial"
        and vk_item["published_ts"] == 1710000000
        and vk_item["views"] == 1500
        and vk_item["voice"] == "Многоголосый"
        and vk_item["note"] == "VK Видео · сериал",
    )

    hdvb_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "hdvb"
    )
    check(
        "HDVB: в поиске и фильмы, и сериалы",
        "movie" in hdvb_provider.FILM_TYPES
        and "serial" in hdvb_provider.FILM_TYPES,
    )

    kodik_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "kodik"
    )
    check(
        "Kodik: сериальные типы и серии дают «Сериал»",
        "foreign-serial" in kodik_provider.SERIAL_TYPES
        and kodik_provider._is_serial({"type": "foreign-serial"}) is True
        and kodik_provider._is_serial({"type": "foreign-movie"}) is False
        and kodik_provider._is_serial(
            {"type": "unknown", "seasons": {"1": {"episodes": {"1": "link"}}}}
        )
        is True,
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
            # Источник прямо сообщил причину (блокировка, зеркало лежит):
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
            skip(
                "%s: варианты не выданы" % source_id,
                "%s: %s" % (type(exc).__name__, exc),
            )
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
