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
* без интернета — подборки площадок: ключ подборки, прямая ссылка на
  подборку Rutube (``rutube.ru/plst/<id>/``) и плейлист VK
  (``vkvideo.ru/playlist/<owner>_<album>``), сборка сериала из подборки или
  альбома владельца, лимиты выдачи (30 карточек на источник, 60 максимум);
* без интернета — витрина Kodik (популярное/новинки, десятилетие, жанр и вид),
  склейка повторов по «название + год», фильтр ``kind`` и счётчики видов
  ``kinds`` в поиске, кэш ответа и выключенный источник (Kodik подменяется
  заглушкой);
* вживую — поиск по открытым источникам (Rutube, VK Видео, HDVB, Kodik),
  варианты и выдача потока, его открытие: HLS начинается с ``#EXTM3U``,
  mp4 отдаёт видео, а ссылка на подборку — одна карточка сериала. Если
  источник не отвечает (нет сети, площадка лежит), это «пропуск», а не
  провал: скрипт годится для запуска в офлайне.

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
    featured,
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
from cinema_aggregator.providers import kodik as kodik_module  # noqa: E402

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
        ("https://sun9-46.vkuserphoto.ru/p.jpg", True),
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
    featured_checks()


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
    original_albums = vk_provider._albums
    vk_provider._search_raw = lambda *args, **kwargs: vk_search
    # Альбомов у владельца нет: ряд серий собирается поиском по названию.
    vk_provider._albums = lambda owner, options: []
    try:
        vk_episode_rows = vk_provider.variants(vk_first, {})
    finally:
        vk_provider._search_raw = original_search
        vk_provider._albums = original_albums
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
    original_albums = vk_provider._albums
    vk_provider._search_raw = lambda *args, **kwargs: vk_playlist_raw
    vk_provider._video = lambda ident, options: vk_playlist_videos.get(ident, {})
    # Альбомов у владельца нет: ряд серий собирается поиском по названию.
    vk_provider._albums = lambda owner, options: []
    try:
        vk_playlist = vk_provider.search("ну погоди", 12, {})
    finally:
        vk_provider._search_raw = original_search_raw
        vk_provider._video = original_video
        vk_provider._albums = original_albums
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

    # Подборки площадок (нативные плейлисты): ключ подборки, разбор ссылки и
    # сборка сериала из подборки, а не поиском по названию.
    check(
        "ключ подборки: тип, год и сезон отрезаются",
        provider_common.playlist_key("Паук-Нуар (цветная версия) (сериал, 2026)")
        == "паук нуар цветная версия"
        and provider_common.playlist_key("Кухня | 6 сезон") == "кухня"
        and provider_common.playlist_key("Экстраординарная (сериал, 2023)")
        == "экстраординарная"
        and provider_common.playlist_season("Кухня | 6 сезон") == 6
        and provider_common.playlist_season("Экстраординарная (сериал, 2023)") == 0,
        provider_common.playlist_key("Паук-Нуар (цветная версия) (сериал, 2026)"),
    )
    check(
        "подборка подходит по началу названия ролика, тематическая — нет",
        provider_common.playlist_matches(
            "Экстраординарная (сериал, 2023)",
            "Экстраординарная 1 сезон 1 серия «Без дара» (сериал, 2023)",
        )
        and provider_common.playlist_matches("Кухня | 6 сезон", "Кухня | 6 сезон 20 серия")
        and not provider_common.playlist_matches("Комедии США", "Комедии США 1 серия")
        and not provider_common.playlist_matches("Все фильмы", "Все фильмы 1 серия")
        and not provider_common.playlist_matches(
            "Паук-Нуар (сериал, 2026)", "Паук 1 серия"
        ),
    )

    rutube_html = (
        '<a class="pl" href="/plst/1652672/">'
        "Паук-Нуар (цветная версия) (сериал, 2026)</a>"
        '<a class="pl" href="/plst/1042484/">Комедии США</a>'
    )
    rutube_pairs = rutube_provider._playlist_pairs(rutube_html)
    check(
        "Rutube: HTML профиля даёт пары «подборка — название»",
        rutube_pairs
        == [
            ("1652672", "Паук-Нуар (цветная версия) (сериал, 2026)"),
            ("1042484", "Комедии США"),
        ],
        str(rutube_pairs),
    )
    check(
        "Rutube: прямая ссылка на подборку разбирается",
        rutube_provider._playlist_link("https://rutube.ru/plst/1652672/") == "1652672"
        and rutube_provider._playlist_link("rutube.ru/plst/1981182") == "1981182"
        and rutube_provider._playlist_link("https://rutube.ru/plst/abc/") == ""
        and rutube_provider._playlist_link("ну погоди") == "",
    )

    original_channel = rutube_provider._channel_playlists
    rutube_provider._channel_playlists = lambda author: [
        ("1042484", "Комедии США"),
        ("1652672", "Паук-Нуар (цветная версия) (сериал, 2026)"),
        ("1981182", "Экстраординарная (сериал, 2023)"),
    ]
    try:
        rutube_plst_found = rutube_provider._playlist_for(
            "12345", "Паук-Нуар (цветная версия) 4 серия (сериал, 2026)"
        )
        rutube_plst_missing = rutube_provider._playlist_for(
            "12345", "Комедии США 1 серия"
        )
    finally:
        rutube_provider._channel_playlists = original_channel
    check(
        "Rutube: подборка канала находится по названию ролика",
        rutube_plst_found == "1652672" and rutube_plst_missing == "",
        "%s / %s" % (rutube_plst_found, rutube_plst_missing),
    )

    # Rutube: серии из подборки канала и карточка по ссылке на подборку.
    rutube_provider._EPISODES_CACHE.clear()
    rutube_provider._PLAYLIST_VIDEOS_CACHE.clear()
    rutube_plst_rows = {
        "results": [
            {"id": "b" * 32, "title": "Ну погоди! Серия 2", "duration": 610},
            {"id": "a" * 32, "title": "Ну погоди! Серия 1", "duration": 600},
            {"id": "e" * 32, "title": "Ну погоди! Серия 3", "duration": 620},
        ],
        "has_next": False,
    }
    original_channel = rutube_provider._channel_playlists
    original_fetch = rutube_provider.fetch_json
    rutube_provider._channel_playlists = lambda author: [("777", "Ну погоди!")]
    rutube_provider.fetch_json = lambda *args, **kwargs: rutube_plst_rows
    try:
        rutube_plst_episodes = rutube_provider._episodes(
            "a" * 32, "Ну погоди! Серия 1", "12345"
        )
    finally:
        rutube_provider._channel_playlists = original_channel
        rutube_provider.fetch_json = original_fetch
    check(
        "Rutube: серии берутся из подборки канала, порядок — по номерам",
        [row["episode"] for row in rutube_plst_episodes] == [1, 2, 3]
        and [row["id"] for row in rutube_plst_episodes]
        == ["a" * 32, "b" * 32, "e" * 32],
        str([row["episode"] for row in rutube_plst_episodes]),
    )
    rutube_provider._EPISODES_CACHE.clear()
    rutube_provider._PLAYLIST_VIDEOS_CACHE.clear()

    rutube_plst_info = {
        "id": 1652672,
        "title": "Паук-Нуар (цветная версия) (сериал, 2026)",
        "description": "Нью-Йорк 1930-х живёт в дымке ночных улиц.",
        "thumbnail_url": "https://pic.rtbcdn.ru/playlist/paak.jpg",
    }

    def rutube_link_fetch(url: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        if "/api/playlist/custom/1652672/videos/" in str(url):
            return rutube_plst_rows
        return rutube_plst_info

    original_fetch = rutube_provider.fetch_json
    rutube_provider.fetch_json = rutube_link_fetch
    try:
        rutube_link_cards = rutube_provider.search(
            "https://rutube.ru/plst/1652672/", 12, {}
        )
    finally:
        rutube_provider.fetch_json = original_fetch
    check(
        "Rutube: ссылка на подборку — карточка сериала со всеми сериями",
        len(rutube_link_cards) == 1
        and rutube_link_cards[0]["title"]
        == "Паук-Нуар (цветная версия) (сериал, 2026)"
        and rutube_link_cards[0].get("playlist") is True
        and rutube_link_cards[0].get("episodes") == 3
        and rutube_link_cards[0].get("kind") == "serial"
        and rutube_link_cards[0].get("link") == "https://rutube.ru/plst/1652672/"
        and rutube_link_cards[0].get("poster")
        == "https://pic.rtbcdn.ru/playlist/paak.jpg"
        and len(rutube_provider._EPISODES_CACHE.get("a" * 32) or []) == 3,
        str([row["title"] for row in rutube_link_cards]),
    )
    rutube_provider._EPISODES_CACHE.clear()
    rutube_provider._PLAYLIST_VIDEOS_CACHE.clear()

    # VK: прямая ссылка на плейлист, альбомы владельца и серии из альбома.
    check(
        "VK: прямая ссылка на плейлист разбирается",
        vk_provider._playlist_link("https://vkvideo.ru/playlist/-18496184_55633803")
        == ("-18496184", 55633803)
        and vk_provider._playlist_link("vk.com/playlist/-1_5") == ("-1", 5)
        and vk_provider._playlist_link("https://vkvideo.ru/playlist/-1_0") is None
        and vk_provider._playlist_link("ну погоди") is None,
    )
    vk_provider._ALBUMS_CACHE.clear()
    vk_albums_answer = {
        "response": {
            "count": 2,
            "items": [
                {"id": 55633803, "title": "Кухня | 6 сезон"},
                {"id": 55633920, "title": "Усатые факты"},
            ],
        }
    }
    original_fetch_json = vk_provider.fetch_json
    original_token = vk_provider._TOKENS.token
    vk_provider.fetch_json = lambda *args, **kwargs: vk_albums_answer
    vk_provider._TOKENS.token = lambda options: "test-token"
    try:
        vk_albums = vk_provider._albums("-18496184", {})
        vk_album_found = vk_provider._album_for(
            "-18496184", "Кухня | 6 сезон 20 серия", {}
        )
        vk_album_other = vk_provider._album_for(
            "-18496184", "Кухня | 5 сезон 1 серия", {}
        )
    finally:
        vk_provider.fetch_json = original_fetch_json
        vk_provider._TOKENS.token = original_token
    check(
        "VK: альбомы владельца читаются из video.getAlbums",
        vk_albums
        == [(55633803, "Кухня | 6 сезон"), (55633920, "Усатые факты")]
        and vk_album_found == 55633803
        and vk_album_other == 0,
        "%s / %s" % (vk_album_found, vk_album_other),
    )
    vk_provider._ALBUMS_CACHE.clear()

    vk_album_rows = [
        {
            "id": 224, "owner_id": -18496184, "title": "Кухня | 6 сезон 4 серия",
            "duration": 1600,
        },
        {
            "id": 222, "owner_id": -18496184, "title": "Кухня | 6 сезон 2 серия",
            "duration": 1600,
        },
        {
            "id": 221, "owner_id": -18496184, "title": "Кухня | 6 сезон 1 серия",
            "duration": 1600,
        },
    ]
    vk_album_series = vk_provider._album_series(vk_album_rows, "-18496184")
    check(
        "VK: серии альбома упорядочены по номерам",
        [row["episode"] for row in vk_album_series] == [1, 2, 4]
        and [row["id"] for row in vk_album_series]
        == ["-18496184_221", "-18496184_222", "-18496184_224"],
        str([row["id"] for row in vk_album_series]),
    )
    reset_caches()


def sorts_checks() -> None:
    """Вид тайтла, метаданные карточек, сортировка и фильтр трейлеров."""
    report("--- сериалы, метаданные и сортировка (без сети) ---")
    check(
        "вид тайтла: фильм / сериал / мультфильм / аниме по названию и описанию",
        provider_common.detect_kind("Матрица (1999)") == "movie"
        and provider_common.detect_kind("Игра престолов — сериал") == "serial"
        and provider_common.detect_kind("Фильм 1-4 серия") == "serial"
        and provider_common.detect_kind("Сериал", "S01E02 вышел вчера") == "serial"
        and provider_common.detect_kind("Матрица", "1 сезон, 4 серия") == "serial"
        and provider_common.detect_kind("Матрица", "Нео выбирает красную таблетку")
        == "movie"
        and provider_common.detect_kind("Ну, погоди!", "мультфильм") == "cartoon"
        and provider_common.detect_kind("Наруто", "аниме-сериал", "Аниме") == "anime"
        and provider_common.detect_kind("Матрица", "", "мультсериал") == "cartoon"
        and provider_common.detect_kind("Матрица", "", "", "cartoon-serial")
        == "cartoon"
        and provider_common.detect_kind("Матрица", "", "", "anime-serial") == "anime"
        and provider_common.detect_kind("Матрица", "", "", "foreign-serial") == "serial"
        and provider_common.detect_kind("Матрица", "", "", "foreign-movie") == "movie",
    )
    check(
        "озвучка распознаётся: дубляж, многоголосый, оригинал, LostFilm, RHS",
        provider_common.detect_voice("Дублированный") == "Дубляж"
        and provider_common.detect_voice("многоголосый закадровый") == "Многоголосый"
        and provider_common.detect_voice("Оригинал") == "Оригинал"
        and provider_common.detect_voice("LostFilm") == "LostFilm"
        and provider_common.detect_voice("Матрица (RHS)") == "RHS"
        and provider_common.detect_voice("rhs") == "RHS"
        and provider_common.detect_voice("Прах") == ""
        and provider_common.detect_voice("") == "",
    )
    check(
        "unix_ts: unix-время числом и ISO-строкой → секунды, мусор → 0",
        provider_common.unix_ts(1700000000) == 1700000000
        and provider_common.unix_ts("1700000000") == 1700000000
        and provider_common.unix_ts("2024-10-04T19:29:52") == 1728070192
        and provider_common.unix_ts("2024-10-04T19:29:52Z") == 1728070192
        and provider_common.unix_ts("2024-10-04T19:29:52+03:00") == 1728059392
        and provider_common.unix_ts("") == 0
        and provider_common.unix_ts(None) == 0
        and provider_common.unix_ts(0) == 0
        and provider_common.unix_ts("не дата") == 0,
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
        catalog_service.SORTS
        == ("fresh", "published_ts", "views", "duration", "title")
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
    by_date = catalog_service._sorted_items(rows, "матрица", "published_ts")
    by_views = catalog_service._sorted_items(rows, "матрица", "views")
    by_duration = catalog_service._sorted_items(rows, "матрица", "duration")
    by_title = catalog_service._sorted_items(rows, "матрица", "title")
    check(
        "service: свежие по году, дата заливки, просмотры, длительность, название",
        [row["title"] for row in fresh]
        == [
            "HDVB фильм",
            "Матрица — трейлер",
            "Матрица: Перезагрузка",
            "Матрица (1999)",
        ]
        and [row["title"] for row in by_date]
        == [
            "Матрица — трейлер",
            "Матрица: Перезагрузка",
            "Матрица (1999)",
            "HDVB фильм",
        ]
        and [row["title"] for row in by_views]
        == [
            "Матрица: Перезагрузка",
            "Матрица (1999)",
            "Матрица — трейлер",
            "HDVB фильм",
        ]
        and [row["title"] for row in by_duration]
        == [
            "Матрица: Перезагрузка",
            "Матрица (1999)",
            "Матрица — трейлер",
            "HDVB фильм",
        ],
        " · ".join(row["title"] for row in fresh),
    )
    check(
        "service: порядок по названию — по алфавиту",
        [row["title"] for row in by_title]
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

    # Лимит выдачи: источники отдают страницы по 20-100 роликов, поэтому
    # интерфейс просит 30 карточек на источник, а сервис не просит у площадки
    # больше 60 карточек — иначе выдача площадок обрезалась вполовину.
    check(
        "service: лимиты выдачи — 30 по умолчанию, 60 максимум",
        DEFAULT_LIMIT == 30 and catalog_service.MAX_LIMIT == 60,
        "%s / %s" % (DEFAULT_LIMIT, catalog_service.MAX_LIMIT),
    )
    asked_limits: List[int] = []

    class _ManySearch:
        SOURCE_ID = "rutube"
        TITLE = "Много"
        NOTE = "тест"

        def search(
            self, text: str, limit: int, options: Dict[str, Any]
        ) -> List[Dict[str, Any]]:
            asked_limits.append(int(limit))
            return [
                {
                    "source": "rutube",
                    "id": "f" * 28 + "%04d" % number,
                    "title": "Матрица %04d" % number,
                    "overview": "Описание",
                    "kind": "movie",
                    "duration": 3600,
                    "year": 2000,
                    "poster": "",
                    "link": "",
                    "note": "",
                    "voice": "",
                    "genre": "",
                    "views": number,
                    "published_ts": 1700000000 + number,
                }
                for number in range(int(limit))
            ]

    original_providers = catalog_service.PROVIDERS
    catalog_service.PROVIDERS = [_ManySearch()]
    try:
        reset_caches()
        many_default = search("матрица", "", 0, {})
        reset_caches()
        many_max = search("матрица", "", 100, {})
    finally:
        catalog_service.PROVIDERS = original_providers
        reset_caches()
    check(
        "service: выдача растёт до 60 карточек, а просьба больше — режется",
        len(many_default.get("items") or []) == DEFAULT_LIMIT
        and len(many_max.get("items") or []) == catalog_service.MAX_LIMIT
        and asked_limits == [DEFAULT_LIMIT, catalog_service.MAX_LIMIT],
        "%s / %s / %s"
        % (
            len(many_default.get("items") or []),
            len(many_max.get("items") or []),
            asked_limits,
        ),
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
    # Живой ответ Rutube отдаёт created_ts ISO-строкой («2024-10-04T19:29:52»):
    # раньше digits() превращал её в 0 и сортировка «Сначала свежие» не работала.
    rutube_iso = rutube_provider._item(
        {
            "id": "b" * 32,
            "title": "Матрица",
            "duration": 5400,
            "description": "Боевик",
            "created_ts": "2024-10-04T19:29:52",
            "hits": 1500,
            "movie_meta": {"genres": ["Боевик"], "kinopoisk_rating": 8.5},
        }
    )
    check(
        "Rutube: дата публикации ISO-строкой → unix-время",
        rutube_iso["published_ts"] == provider_common.unix_ts("2024-10-04T19:29:52")
        and rutube_iso["published_ts"] > 0
        and rutube_iso["views"] == 1500,
        str(rutube_iso["published_ts"]),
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
        "VK: карточка отдаёт вид (мультфильм), дату, просмотры и озвучку",
        vk_item is not None
        and vk_item["kind"] == "cartoon"
        and vk_item["published_ts"] == 1710000000
        and vk_item["views"] == 1500
        and vk_item["voice"] == "Многоголосый"
        and vk_item["note"] == "VK Видео · мультфильм",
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


def featured_checks() -> None:
    """Витрина Kodik и виды карточек: 4 вида, фильтр ``kind`` и кэш (без сети)."""
    report("--- витрина Kodik и виды карточек (без сети) ---")
    check(
        "вид тайтла: 4 вида — фильм, сериал, мультфильм, аниме",
        provider_common.KINDS == ("movie", "serial", "cartoon", "anime")
        and provider_common.normalize_kind("фильм") == "movie"
        and provider_common.normalize_kind("Мультфильмы") == "cartoon"
        and provider_common.normalize_kind("сериалы") == "serial"
        and provider_common.normalize_kind("аниме") == "anime"
        and provider_common.normalize_kind("мусор") == ""
        and provider_common.kind_note("cartoon") == "мультфильм"
        and provider_common.kind_note("anime") == "аниме"
        and provider_common.kind_note("") == "фильм"
        and provider_common.series_kind("Ну, погоди!", "мультсериал") == "cartoon"
        and provider_common.series_kind("Матрица") == "serial",
    )
    kodik = kodik_module
    check(
        "Kodik: вид карточки по типу и жанрам material_data",
        kodik._kind_of({"type": "anime-serial"}) == "anime"
        and kodik._kind_of({"type": "cartoon-serial"}) == "cartoon"
        and kodik._kind_of({"type": "soviet-cartoon"}) == "cartoon"
        and kodik._kind_of(
            {"type": "foreign-movie", "material_data": {"genres": ["мультфильм"]}}
        )
        == "cartoon"
        and kodik._kind_of(
            {"type": "foreign-movie", "material_data": {"genres": ["аниме"]}}
        )
        == "anime"
        and kodik._kind_of({"type": "foreign-serial"}) == "serial"
        and kodik._kind_of({"type": "foreign-movie"}) == "movie",
    )
    check(
        "Kodik: десятилетия витрины и список лет для year",
        kodik.FEATURED_SORTS == ("kinopoisk_rating", "year")
        and kodik.FEATURED_DECADES.get("1990") == (1990, 1999)
        and kodik._featured_years("1990").split(",")[0] == "1990"
        and kodik._featured_years("1990").split(",")[-1] == "1999"
        and len(kodik._featured_years("2020").split(",")) == 10
        and kodik._featured_years("") == ""
        and kodik._featured_years("мусор") == "",
    )
    url_popular = kodik._featured_url({}, "kinopoisk_rating", "1990,1991", "комедия")
    url_new = kodik._featured_url({}, "year", "", "")
    check(
        "Kodik: адрес витрины — sort, список лет и жанр",
        "sort=kinopoisk_rating" in url_popular
        and "year=1990,1991" in url_popular
        and "genres=" in url_popular
        and "with_material_data=true" in url_popular
        and "&year=" not in url_new
        and "&genres=" not in url_new
        and "sort=year" in url_new,
        url_popular,
    )

    rows_stub = {
        "results": [
            {
                "id": "a1",
                "type": "foreign-movie",
                "title": "Матрица",
                "year": 1999,
                "material_data": {
                    "kinopoisk_rating": 8.5,
                    "genres": ["фантастика", "боевик"],
                    "description": "Нео узнаёт правду о своём мире.",
                    "poster_url": "https://st.kp.yandex.net/p.jpg",
                },
            },
            {
                # Та же «Матрица» в другой озвучке и с рейтингом ниже —
                # склеивается с первой, остаётся карточка с лучшим рейтингом.
                "id": "a2",
                "type": "foreign-movie",
                "title": "Матрица",
                "year": 1999,
                "material_data": {
                    "kinopoisk_rating": 6.1,
                    "genres": ["фантастика"],
                },
            },
            {
                "id": "b1",
                "type": "cartoon-serial",
                "title": "Ну, погоди!",
                "year": 1969,
                "material_data": {
                    "kinopoisk_rating": 8.8,
                    "genres": ["мультфильм"],
                },
            },
            {
                "id": "c1",
                "type": "anime-serial",
                "title": "Наруто",
                "year": 2002,
                "material_data": {"kinopoisk_rating": 8.2, "genres": ["аниме"]},
            },
            {
                "id": "d1",
                "type": "foreign-serial",
                "title": "Игра престолов",
                "year": 2011,
                "material_data": {"kinopoisk_rating": 9.0, "genres": ["фэнтези"]},
            },
        ]
    }
    asked: List[str] = []

    def fake_get_json(url, **kwargs):
        asked.append(str(url))
        return rows_stub

    real_get_json = kodik.get_json
    kodik.get_json = fake_get_json
    kodik._FEATURED_CACHE.clear()
    original_providers = catalog_service.PROVIDERS
    reset_caches()
    try:
        showcase = featured("popular", "", "", "", DEFAULT_LIMIT, {})
        showcase_new = featured("new", "1990", "комедия", "", DEFAULT_LIMIT, {})
        showcase_kind = featured("popular", "", "", "cartoon", DEFAULT_LIMIT, {})
        showcase_cached = featured("popular", "", "", "", DEFAULT_LIMIT, {})
        off = featured(
            "no-such-mode",
            "мусор",
            "",
            "мусор",
            20,
            {"kodik_enabled": False},
        )
    finally:
        kodik.get_json = real_get_json
        kodik._FEATURED_CACHE.clear()
        catalog_service.PROVIDERS = original_providers
        reset_caches()
    items = showcase.get("items") or []
    check(
        "service: витрина — 4 вида, повторы склеены по названию и году",
        showcase.get("mode") == "popular"
        and showcase.get("errors") == {}
        and [str(item.get("title")) for item in items]
        == ["Матрица", "Ну, погоди!", "Наруто", "Игра престолов"]
        and items[0].get("id") == "a1"
        and items[0].get("rating") == "8.5"
        and items[0].get("genre") == "фантастика, боевик"
        and items[0].get("poster") == "https://st.kp.yandex.net/p.jpg"
        and items[0].get("kind") == "movie"
        and items[1].get("kind") == "cartoon"
        and items[2].get("kind") == "anime"
        and items[3].get("kind") == "serial",
        " · ".join(
            "%s (%s)" % (item.get("title"), item.get("kind")) for item in items
        ),
    )
    check(
        "service: витрина — новинки, десятилетие и жанр уходят в Kodik",
        showcase_new.get("mode") == "new"
        and showcase_new.get("decade") == "1990"
        and showcase_new.get("genre") == "комедия"
        and len(asked) >= 2
        and "sort=year" in asked[1]
        and "year=1990," in asked[1]
        and "genres=" in asked[1],
        asked[1] if len(asked) > 1 else "",
    )
    check(
        "service: витрина — фильтр по виду и кэш ответа",
        [str(item.get("title")) for item in showcase_kind.get("items") or []]
        == ["Ну, погоди!"]
        and showcase_kind.get("kind") == "cartoon"
        and showcase_cached.get("items") == items
        # Фильтр по виду режется уже после ответа Kodik, поэтому список
        # «популярного» берётся из кэша площадки: запросов всего два —
        # «популярное» и «новинки 1990-х с комедиями».
        and len(asked) == 2,
        "%s запросов к Kodik" % len(asked),
    )
    check(
        "service: выключенный Kodik — пустая витрина с причиной в errors",
        off.get("items") == []
        and off.get("mode") == "popular"
        and off.get("decade") == ""
        and off.get("kind") == ""
        and "kodik" in (off.get("errors") or {})
        and len(asked) == 2,
    )

    class _KindsSearch:
        SOURCE_ID = "rutube"
        TITLE = "Виды"
        NOTE = "тест"

        def search(
            self, text: str, limit: int, options: Dict[str, Any]
        ) -> List[Dict[str, Any]]:
            rows: List[Dict[str, Any]] = []
            for kind, title in (
                ("movie", "Матрица"),
                ("serial", "Матрица: сериал"),
                ("cartoon", "Матрица: мультфильм"),
                ("anime", "Матрица: аниме"),
            ):
                rows.append(
                    {
                        "source": "rutube",
                        "id": kind[0] * 32,
                        "title": title,
                        "overview": "Описание",
                        "kind": kind,
                        "duration": 3600,
                        "year": 1999,
                        "poster": "",
                        "link": "",
                        "note": "",
                        "voice": "",
                        "genre": "",
                        "views": 10,
                        "published_ts": 1700000000,
                    }
                )
            return rows

    catalog_service.PROVIDERS = [_KindsSearch()]
    reset_caches()
    try:
        all_kinds = search("матрица", "rutube", DEFAULT_LIMIT, {})
        reset_caches()
        only_anime = search(
            "матрица", "rutube", DEFAULT_LIMIT, {}, "fresh", 0, "anime"
        )
    finally:
        catalog_service.PROVIDERS = original_providers
        reset_caches()
    check(
        "service: поиск — счётчики видов kinds и фильтр kind",
        all_kinds.get("kinds") == {"movie": 1, "serial": 1, "cartoon": 1, "anime": 1}
        and len(all_kinds.get("items") or []) == 4
        and all_kinds.get("kind") == ""
        and only_anime.get("kind") == "anime"
        and [
            str(row.get("title")) for row in only_anime.get("items") or []
        ]
        == ["Матрица: аниме"]
        and only_anime.get("kinds")
        == {"movie": 1, "serial": 1, "cartoon": 1, "anime": 1},
        str(all_kinds.get("kinds")),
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

    # Подборка по прямой ссылке: площадка отдаёт одну карточку сериала, а её
    # серии — переключателем вариантов.
    live_links = (
        ("rutube", "https://rutube.ru/plst/1652672/"),
        ("vk", "https://vkvideo.ru/playlist/-18496184_55633803"),
    )
    for source_id, link in live_links:
        try:
            data = search(link, source_id, 3, {})
        except Exception as exc:  # noqa: BLE001
            skip(
                "%s: подборка по ссылке" % source_id,
                "%s: %s" % (type(exc).__name__, exc),
            )
            continue
        rows = [
            row for row in (data.get("items") or []) if row.get("source") == source_id
        ]
        if not rows:
            skip(
                "%s: подборка по ссылке" % source_id,
                str((data.get("errors") or {}).get(source_id) or "пустая выдача")[:160],
            )
            continue
        online = True
        card = rows[0]
        check(
            "%s: ссылка на подборку — карточка сериала" % source_id,
            card.get("playlist") is True
            and int(card.get("episodes") or 0) >= 2
            and card.get("kind") == "serial"
            and (not card.get("poster") or poster_allowed(str(card.get("poster")))),
            "%s · серий %s" % (card.get("title"), card.get("episodes")),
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
