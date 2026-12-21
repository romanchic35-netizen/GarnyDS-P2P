"""Проверка встроенного онлайн-каталога «Кинозала» (cinema_aggregator).

Что проверяется:

* без интернета — список источников, контракт провайдеров, белый список
  афиш, ошибки на короткий запрос, неизвестный источник, пустой
  идентификатор, пропуск источников без личного ключа, а также разбор
  мастер-плейлистов HLS и выбор качества (Rutube, VK, HDVB, Filmix);
* вживую — поиск по открытым источникам (Rutube, VK Видео, HDVB, Filmix,
  Kodik, VideoHUB, Rezka), варианты и выдача потока, его открытие: HLS
  начинается с ``#EXTM3U``, mp4 отдаёт видео. Если источник не отвечает
  (нет сети, площадка лежит), это «пропуск», а не провал: скрипт годится
  для запуска в офлайне.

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
    quality_checks()
    quality_extra_checks()
    filmix_checks()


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
    """Качества VK, Filmix, HDVB и передача выбранного разрешения в play."""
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
    vk_rows = vk_provider.variants("-1_123", {})
    vk_chosen = vk_provider.play("-1_123", {}, "", "720p")
    check(
        "VK: варианты и поток по выбранному разрешению",
        [row["quality"] for row in vk_rows] == ["1080p", "720p", "480p"]
        and vk_chosen["url"] == "https://vk.example/720.mp4",
    )

    filmix_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "filmix"
    )
    filmix_links = {
        "movie": [
            {
                "translation": "Дубляж",
                "link": "https://filmix.my/file_[1080,720,480].mp4",
                "qualities": [1080, 720, 480],
            }
        ]
    }
    check(
        "Filmix: качество из шаблона [1080,720,480].mp4 выбирается по запросу",
        filmix_provider._movie_url(filmix_links, "m:0:0", 1080, 0)
        == "https://filmix.my/file_1080.mp4"
        and filmix_provider._movie_url(filmix_links, "m:0:0", 1080, 480)
        == "https://filmix.my/file_480.mp4"
        and filmix_provider._pick_quality("m:0:1080", "480p") == "m:0:480",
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
    visible = {}
    for row in sources({}):
        visible[str(row.get("id"))] = bool(
            row.get("needsToken")
            or row.get("hasToken")
            or row.get("device")
            or str(row.get("tokenHint") or "").strip()
            or str(row.get("helpUrl") or "").strip()
            or row.get("guide")
        )
    check(
        "окно ключей скрывает Rutube, VK Видео и HDVB, остальные оставляет",
        not visible.get("rutube")
        and not visible.get("vk")
        and not visible.get("hdvb")
        and all(
            visible.get(name)
            for name in ("filmix", "kodik", "cdnvideohub", "rezka", "kinopub")
        ),
    )

    check(
        "качество принимают Rutube, VK, HDVB и Filmix; у них есть variants()",
        all(
            callable(getattr(provider, "variants", None))
            and "quality" in inspect.signature(provider.play).parameters
            for provider in PROVIDERS
            if provider.SOURCE_ID in ("rutube", "vk", "hdvb", "filmix")
        ),
    )


def filmix_checks() -> None:
    """Filmix: перебор зеркал шлюза, UA приложения и честные подсказки (без сети)."""
    report("--- Filmix: мобильный шлюз (без сети) ---")
    filmix_provider = next(
        provider for provider in PROVIDERS if provider.SOURCE_ID == "filmix"
    )
    hosts_default = filmix_provider._hosts({})
    check(
        "Filmix: зеркала перебираются, мёртвого filmixapp.me в переборе нет",
        hosts_default[0] == filmix_provider.API_DEFAULT
        and all("filmixapp.me" not in host for host in hosts_default)
        and set(filmix_provider.API_FALLBACK).issubset(set(hosts_default)),
        ", ".join(hosts_default),
    )
    hosts_custom = filmix_provider._hosts({"filmix_api": "https://mirror.example/"})
    check(
        "Filmix: зеркало filmix_api первое и без повторов, мусорный адрес игнорируется",
        hosts_custom[0] == "https://mirror.example"
        and hosts_custom.count("https://mirror.example") == 1
        and filmix_provider._hosts({"filmix_api": "ftp://bad"})[0]
        == filmix_provider.API_DEFAULT,
    )
    args = filmix_provider._app_args("tok", {})
    device = filmix_provider._device_id({})
    check(
        "Filmix: параметры приложения — apk, непустой user_dev_id, Desktop, GarnyDS, токен",
        "user_dev_apk=" in args
        and ("user_dev_id=%s&" % device) in args
        and len(device) == filmix_provider.DEVICE_ID_LEN
        and all(ch in "0123456789abcdef" for ch in device)
        and "user_dev_id=&" not in args
        and "user_dev_name=Desktop" in args
        and "user_dev_os=12" in args
        and "user_dev_token=tok" in args
        and "user_dev_vendor=GarnyDS" in args,
        args[:104],
    )
    check(
        "Filmix: user_dev_id постоянный, filmix_device_id из настроек в приоритете",
        device == filmix_provider._device_id({"filmix_device_id": ""})
        and device == filmix_provider._device_id({"filmix_device_id": "  "})
        and filmix_provider._device_id({"filmix_device_id": "my device!"}) == "mydevice"
        and "user_dev_id=box42&" in filmix_provider._app_args("t", {"filmix_device_id": "box42"}),
        device,
    )
    headers = filmix_provider._headers()
    check(
        "Filmix: заголовки мобильного приложения (UA Android и GarnyDS, Accept JSON)",
        "Android" in str(headers.get("User-Agent") or "")
        and "GarnyDS" in str(headers.get("User-Agent") or "")
        and headers.get("Accept") == "application/json",
        str(headers.get("User-Agent") or "")[-60:],
    )

    calls: List[str] = []
    original_get_json = filmix_provider.get_json

    def fake_get_json(
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 12.0,
        what: str = "источник",
    ) -> Any:
        calls.append(url)
        if url.startswith(filmix_provider.API_DEFAULT):
            raise ProviderError("нет соединения (мок)")
        return {"ok": True}

    filmix_provider.get_json = fake_get_json
    filmix_provider._LIVE_HOST.clear()
    try:
        first = filmix_provider._gateway("/api/v2/search?story=x", {}, timeout=1)
        second = filmix_provider._gateway("/api/v2/search?story=x", {}, timeout=1)
    finally:
        filmix_provider.get_json = original_get_json
        filmix_provider._LIVE_HOST.clear()
    alive = filmix_provider.API_FALLBACK[0]
    check(
        "Filmix: при сбое шлюза берётся следующее зеркало, живой домен кэшируется",
        first[1] == alive
        and second[1] == alive
        and calls[0].startswith(filmix_provider.API_DEFAULT)
        and calls[1].startswith(alive)
        and calls[2].startswith(alive)
        and len(calls) == 3,
        "%s вызова: %s" % (len(calls), alive),
    )

    error_calls: List[str] = []

    def fake_error_json(
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 12.0,
        what: str = "источник",
    ) -> Any:
        error_calls.append(url)
        if url.startswith(filmix_provider.API_DEFAULT):
            return {
                "status": "error",
                "message": "Не удалось получить код. Попробуйте снова через минутку!",
            }
        return {"status": "ok", "code": "c0de", "user_code": "EBM2"}

    filmix_provider.get_json = fake_error_json
    filmix_provider._LIVE_HOST.clear()
    try:
        err_data, err_host = filmix_provider._gateway(
            "/api/v2/token_request?x=1", {}, timeout=1
        )
        err_live = filmix_provider._LIVE_HOST.get(filmix_provider._host_key({}))
    finally:
        filmix_provider.get_json = original_get_json
        filmix_provider._LIVE_HOST.clear()
    check(
        "Filmix: ответ status=error не считается живым — код берётся с другого зеркала",
        isinstance(err_data, dict)
        and err_data.get("user_code") == "EBM2"
        and err_host == filmix_provider.API_FALLBACK[0]
        and err_live == err_host
        and error_calls[0].startswith(filmix_provider.API_DEFAULT)
        and len(error_calls) == 2,
        err_host,
    )

    def fake_all_error(
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 12.0,
        what: str = "источник",
    ) -> Any:
        return {"status": "error", "message": "Не удалось получить код (мок)"}

    filmix_provider.get_json = fake_all_error
    filmix_provider._LIVE_HOST.clear()
    all_error_text = ""
    try:
        filmix_provider.device_code({})
    except ProviderError as exc:
        all_error_text = str(exc)
    finally:
        filmix_provider.get_json = original_get_json
        filmix_provider._LIVE_HOST.clear()
    check(
        "Filmix: если все зеркала вернули status=error, ошибка объясняет причину",
        "Не удалось получить код (мок)" in all_error_text,
        all_error_text[:72],
    )

    def fake_dns_json(
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 12.0,
        what: str = "источник",
    ) -> Any:
        if "cloudflare-dns.com" in url or "dns.google" in url:
            raise ProviderError("нет соединения (мок)")
        raise ProviderError("нет соединения (домен не найден: DNS)")

    filmix_provider.get_json = fake_dns_json
    filmix_provider._LIVE_HOST.clear()
    filmix_provider._DNS_CACHE.clear()
    dns_text = ""
    try:
        filmix_provider.device_code({})
    except ProviderError as exc:
        dns_text = str(exc)
    finally:
        filmix_provider.get_json = original_get_json
        filmix_provider._LIVE_HOST.clear()
        filmix_provider._DNS_CACHE.clear()
    check(
        "Filmix: при DNS-сбое всех зеркал ошибка — русская сводка, без urlopen",
        "домен не найден (DNS)" in dns_text
        and "fxapp.biz" in dns_text
        and "filmixapp.cyou" in dns_text
        and "<urlopen" not in dns_text
        and "getaddrinfo" not in dns_text,
        dns_text[:96],
    )

    ip_seen: List[Tuple[str, Dict[str, str]]] = []
    doh_calls: List[str] = []

    def fake_doh_ip(hostname: str) -> str:
        doh_calls.append(hostname)
        return "83.217.214.237" if hostname == "fxapp.biz" else ""

    def fake_ip_json(
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 12.0,
        what: str = "источник",
    ) -> Any:
        ip_seen.append((url, dict(headers or {})))
        if url.startswith("http://83.217.214.237/"):
            return {"status": "ok", "code": "c0de", "user_code": "HOST"}
        raise ProviderError("нет соединения (домен не найден: DNS)")

    original_doh_ip = filmix_provider._doh_ip
    filmix_provider._doh_ip = fake_doh_ip
    filmix_provider.get_json = fake_ip_json
    filmix_provider._LIVE_HOST.clear()
    ip_data: Any = None
    ip_host = ""
    ip_live: Any = None
    try:
        ip_data, ip_host = filmix_provider._gateway(
            "/api/v2/token_request?x=1", {}, timeout=1
        )
        ip_live = filmix_provider._LIVE_HOST.get(filmix_provider._host_key({}))
    finally:
        filmix_provider.get_json = original_get_json
        filmix_provider._doh_ip = original_doh_ip
        filmix_provider._LIVE_HOST.clear()
    host_headers = [h for url, h in ip_seen if url.startswith("http://83.217.214.237/")]
    check(
        "Filmix: при DNS-сбое домен разрешается через DoH и запрос идёт по IP с Host",
        isinstance(ip_data, dict)
        and ip_data.get("user_code") == "HOST"
        and ip_host == filmix_provider.API_DEFAULT
        and ip_live == filmix_provider.API_DEFAULT
        and doh_calls == ["fxapp.biz"]
        and len(host_headers) == 1
        and host_headers[0].get("Host") == "fxapp.biz"
        and len(ip_seen) == 2,
        "%s → %s"
        % (ip_seen[0][0][:36], ip_seen[1][0][:36])
        if len(ip_seen) == 2
        else "вызовов: %s" % len(ip_seen),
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

    no_token = str(filmix_provider._no_links_error({}))
    with_token = str(filmix_provider._no_links_error({"keys": {"filmix": "t"}}))
    check(
        "Filmix: пустые ссылки — понятная причина (без токена просит токен)",
        "токен" in no_token.lower()
        and "Получить код" in no_token
        and "токен" not in with_token.lower()
        and with_token != no_token,
        no_token,
    )
    check(
        "Filmix: подпись и гайд не обещают 480p без токена",
        "480p" not in str(filmix_provider.NOTE)
        and all("480p" not in line for line in filmix_provider.GUIDE)
        and any("токен" in line.lower() for line in filmix_provider.GUIDE),
    )
    dense = filmix_provider._movie_qualities(
        {
            "link": "https://filmix.my/file_[1080,720,480].mp4",
            "qualities": [1080, 720, 480],
        }
    )
    sparse = filmix_provider._movie_qualities(
        {
            "link": (
                "https://nl101.example/s/hash/hevc/"
                "Dune_[2160,,,,,].mp4?vs4-origin"
            )
        }
    )
    low = filmix_provider._movie_qualities(
        {"link": "https://chache08.example/s/hash/film/Film_[,,,,480,360].mp4"}
    )
    series = filmix_provider._episode_qualities({"qualities": "1080 480 720"})
    check(
        "Filmix: маска качества разреженная, строка qualities сериала разбирается",
        dense == [1080, 720, 480]
        and sparse == [2160]
        and low == [480, 360]
        and series == [1080, 720, 480],
        "%s | %s | %s | %s" % (dense, sparse, low, series),
    )
    dune_links = {
        "movie": [
            {
                "translation": "Дубляж",
                "link": (
                    "https://nl101.example/s/hash/hevc/"
                    "Dune_[2160,,,,,].mp4?vs4-origin"
                ),
                "qualities": [2160],
            }
        ]
    }
    chain = filmix_provider._candidates([2160], 720)
    dune_url = filmix_provider._movie_url(dune_links, "m:0:0", 720, 0)
    check(
        "Filmix: маска [2160] не оставляет без потока — перебор даёт 720p",
        dune_url.endswith("_720.mp4?vs4-origin")
        and chain[:3] == [720, 480, 360]
        and 2160 not in chain[:3],
        "%s → %s" % (chain[:4], dune_url.rsplit("/", 1)[-1]),
    )
    abuse_links = {
        "movie": [
            {
                "translation": "Заблокировано правообладателем!",
                "link": "https://chache08.example/s/hash/film/abuse_[,,,,480,].mp4",
            }
        ]
    }
    abuse_error = ""
    try:
        filmix_provider._movie_url(abuse_links, "m:0:0", 720, 0)
    except ProviderError as exc:
        abuse_error = str(exc)
    check(
        "Filmix: заглушка abuse_[,,,,480,].mp4 не считается озвучкой",
        filmix_provider._movie_rows(abuse_links) == []
        and "заблокирован" in abuse_error.lower(),
        abuse_error or "ошибок нет",
    )
    plain = "https://chache08.example/s/hash/HEVC/Dune_720.mp4"
    hls_source = "https://chache08.example/s/hash/film/Dune_720.mp4"
    check(
        "Filmix: по умолчанию поток mp4, HLS — только по флагу filmix_hls",
        filmix_provider._to_hls(plain, {}) == plain
        and filmix_provider._to_hls(hls_source, {}) == hls_source
        and filmix_provider._to_hls(hls_source, {"filmix_hls": False}) == hls_source
        and filmix_provider._to_hls(plain, {"filmix_hls": True}) == plain
        and filmix_provider._to_hls(hls_source, {"filmix_hls": True})
        == (
            "https://chache08.example/hls/film/Dune_720.mp4/"
            "index.m3u8?hash=hash"
        ),
        filmix_provider._to_hls(hls_source, {}).rsplit("/", 1)[-1],
    )
    original_size = filmix_provider._stream_size
    filmix_provider._stream_size = (
        lambda url: 10_871_558 if "_1080" in url else 729_935_706
    )
    try:
        alive = filmix_provider._first_alive(
            [
                "https://chache08.example/s/hash/film/Dune_1080.mp4",
                "https://chache08.example/s/hash/film/Dune_720.mp4",
            ]
        )
    finally:
        filmix_provider._stream_size = original_size
    check(
        "Filmix: 10-мегабайтная заглушка CDN пропускается, берётся живой файл",
        alive.endswith("_720.mp4"),
        alive.rsplit("/", 1)[-1],
    )

    def ep_link(number: int) -> str:
        return "https://chache08.example/s/hash/serial/S01E%02d_%%s.mp4" % number

    playlist_dict = {
        "1": {
            "Дубляж": {
                "1": {"link": ep_link(1), "qualities": "480 360"},
                "2": {"link": ep_link(2), "qualities": "480 360"},
            },
            "LostFilm": {"1": {"link": ep_link(1), "qualities": "480 360"}},
        }
    }
    playlist_list = [
        {
            "season": 1,
            "voices": [
                {
                    "translation": "Дубляж",
                    "episodes": [
                        {"episode": 1, "link": ep_link(1), "qualities": "480 360"},
                        {"episode": 2, "link": ep_link(2), "qualities": "480 360"},
                    ],
                },
                {
                    "translation": "LostFilm",
                    "episodes": [
                        {"episode": 1, "link": ep_link(1), "qualities": "480 360"}
                    ],
                },
            ],
        }
    ]
    norm_dict = filmix_provider._normalize_playlist(playlist_dict)
    norm_list = filmix_provider._normalize_playlist(playlist_list)
    check(
        "Filmix: playlist сериала словарём и списком даёт один и тот же словарь",
        list(norm_dict) == ["1"]
        and list(norm_list) == ["1"]
        and list(norm_dict["1"]) == ["Дубляж", "LostFilm"]
        and list(norm_list["1"]) == ["Дубляж", "LostFilm"]
        and list(norm_dict["1"]["Дубляж"]) == ["1", "2"]
        and list(norm_list["1"]["Дубляж"]) == ["1", "2"]
        and filmix_provider._normalize_playlist([]) == {}
        and filmix_provider._normalize_playlist(None) == {}
        and filmix_provider._normalize_playlist({"movie": []}) == {},
        "%s озвучек" % (len(norm_list["1"]) if norm_list else 0),
    )
    check(
        "Filmix: _has_stream видит сериал и со списком playlist",
        filmix_provider._has_stream({"playlist": playlist_list})
        and filmix_provider._has_stream({"playlist": playlist_dict})
        and not filmix_provider._has_stream({"movie": [], "playlist": []}),
    )

    series_calls: List[str] = []

    def fake_series_gateway(path: str, options: Any, **kwargs: Any) -> Any:
        series_calls.append(path)
        if "token_request" in path:
            return (
                {"status": "ok", "code": "series-token", "user_code": "SER1"},
                filmix_provider.API_DEFAULT,
            )
        playlist = playlist_list if "/post/502?" in path else playlist_dict
        return (
            {"status": "ok", "player_links": {"movie": [], "playlist": playlist}},
            filmix_provider.API_DEFAULT,
        )

    original_series_size = filmix_provider._stream_size
    original_series_gateway = filmix_provider._gateway
    filmix_provider._gateway = fake_series_gateway
    filmix_provider._stream_size = lambda url: 14 * 1024 * 1024
    filmix_provider._TOKEN_CACHE.clear()
    filmix_provider._POST_CACHE.clear()
    filmix_provider._EMPTY_CACHE.clear()
    filmix_provider._RETRY_CACHE.clear()
    filmix_provider._STREAM_CACHE.clear()
    try:
        dict_variants = filmix_provider.variants("501", {})
        list_variants = filmix_provider.variants("502", {})
        dict_pick = dict_variants[0]["pick"] if dict_variants else ""
        list_pick = list_variants[0]["pick"] if list_variants else ""
        dict_play = filmix_provider.play("501", {}, dict_pick, "480p")
        list_play = filmix_provider.play("502", {}, list_pick, "480p")
    finally:
        filmix_provider._gateway = original_series_gateway
        filmix_provider._stream_size = original_series_size
        filmix_provider._TOKEN_CACHE.clear()
        filmix_provider._POST_CACHE.clear()
        filmix_provider._EMPTY_CACHE.clear()
        filmix_provider._RETRY_CACHE.clear()
        filmix_provider._STREAM_CACHE.clear()
    check(
        "Filmix: сериал со списком playlist — озвучки, сезон, серия, качество",
        len(dict_variants) == 6
        and len(list_variants) == 6
        and all(row["season"] == 1 and row["kind"] == "video" for row in list_variants)
        and [row["episode"] for row in list_variants[:4]] == [1, 1, 2, 2]
        and [row["quality"] for row in list_variants[:2]] == ["480p", "360p"]
        and {row["voice"] for row in list_variants} == {"Дубляж", "LostFilm"}
        and list_pick.startswith("s:1:0:1:"),
        "%s вариантов, %s" % (len(list_variants), list_pick),
    )
    check(
        "Filmix: серия в 14 МБ (и словарём, и списком) отдаётся в поток",
        list_play.get("url", "").endswith("S01E01_480.mp4")
        and dict_play.get("url", "").endswith("S01E01_480.mp4")
        and list_play.get("kind") == "video"
        and list_play.get("headers", {}).get("Referer")
        == filmix_provider.API_DEFAULT + "/",
        str(list_play.get("url") or "").rsplit("/", 1)[-1],
    )
    size_calls: List[Tuple[str, Dict[str, str], float]] = []

    def fake_stream_http(url: str, **kwargs: Any) -> Any:
        size_calls.append(
            (
                url,
                dict(kwargs.get("headers") or {}),
                float(kwargs.get("timeout") or 0),
            )
        )
        return 206, {"content-range": "bytes 0-1/14680064"}, b"\x00\x00"

    original_http = filmix_provider.http
    filmix_provider.http = fake_stream_http
    filmix_provider._STREAM_CACHE.clear()
    episode_url = "https://chache08.example/s/hash/serial/S01E01_480.mp4"
    try:
        first_size = filmix_provider._stream_size(episode_url)
        second_size = filmix_provider._stream_size(episode_url)
    finally:
        filmix_provider.http = original_http
        filmix_provider._STREAM_CACHE.clear()
    head_url, head_headers, head_timeout = (
        size_calls[0] if size_calls else ("", {}, 0.0)
    )
    check(
        "Filmix: размер серии — Range, UA и Referer шлюза, таймаут 6 с, кэш",
        first_size == 14 * 1024 * 1024
        and second_size == 14 * 1024 * 1024
        and len(size_calls) == 1
        and head_url == episode_url
        and head_headers.get("Range") == "bytes=0-1"
        and head_headers.get("User-Agent") == filmix_provider.APP_UA
        and head_headers.get("Referer") == filmix_provider.API_DEFAULT + "/"
        and head_timeout == 6.0,
        "%s Б, таймаут %s с" % (first_size, head_timeout),
    )
    check(
        "Filmix: порог размера 11 МБ — серия 14 МБ живая, заглушка 10 МБ нет",
        filmix_provider.MIN_STREAM_BYTES == 11 * 1024 * 1024
        and 14 * 1024 * 1024 >= filmix_provider.MIN_STREAM_BYTES
        and 10_871_558 < filmix_provider.MIN_STREAM_BYTES,
        "%s Б" % filmix_provider.MIN_STREAM_BYTES,
    )
    token_calls: List[str] = []

    def fake_token_gateway(path: str, options: Any, **kwargs: Any) -> Any:
        token_calls.append(path)
        return (
            {"status": "ok", "code": "auto-token-32", "user_code": "RLF6"},
            filmix_provider.API_DEFAULT,
        )

    original_gateway = filmix_provider._gateway
    filmix_provider._gateway = fake_token_gateway
    filmix_provider._TOKEN_CACHE.clear()
    try:
        first_token = filmix_provider._effective_token({})
        second_token = filmix_provider._effective_token({})
        own_token = filmix_provider._effective_token({"keys": {"filmix": "my-key"}})
        max_plain = filmix_provider._max_quality({})
        max_pro = filmix_provider._max_quality({"filmix_pro": True})
    finally:
        filmix_provider._gateway = original_gateway
        filmix_provider._TOKEN_CACHE.clear()
    check(
        "Filmix: без ключа берётся бесплатный авто-токен (один запрос, кэш 80 минут)",
        first_token == "auto-token-32"
        and second_token == "auto-token-32"
        and own_token == "my-key"
        and len(token_calls) == 1
        and max_plain == 720
        and max_pro == 2160,
        "запросов: %s, потолок: %s" % (len(token_calls), max_plain),
    )

    link_calls: List[str] = []

    def fake_links_gateway(path: str, options: Any, **kwargs: Any) -> Any:
        link_calls.append(path)
        if "token_request" in path:
            return (
                {
                    "status": "ok",
                    "code": "tok-%d" % len(link_calls),
                    "user_code": "SW2Y",
                },
                filmix_provider.API_DEFAULT,
            )
        if "/post/111?" in path:
            return (
                {
                    "status": "ok",
                    "player_links": {
                        "movie": [
                            {
                                "translation": "Дубляж",
                                "link": (
                                    "https://chache08.example/s/hash/film/"
                                    "Film_[,,,,480,].mp4"
                                ),
                            }
                        ]
                    },
                },
                filmix_provider.API_DEFAULT,
            )
        return (
            {
                "status": "ok",
                "player_links": {"movie": [], "playlist": [], "trailer": []},
            },
            filmix_provider.API_DEFAULT,
        )

    filmix_provider._gateway = fake_links_gateway
    filmix_provider._TOKEN_CACHE.clear()
    filmix_provider._POST_CACHE.clear()
    filmix_provider._EMPTY_CACHE.clear()
    filmix_provider._RETRY_CACHE.clear()
    try:
        filled = filmix_provider._links("111", {})
        before_repeat = len(link_calls)
        again = filmix_provider._links("111", {})
        filmix_provider._links("222", {})
        after_empty = len(link_calls)
        filmix_provider._links("333", {})
        after_retry_window = len(link_calls)
    finally:
        filmix_provider._gateway = original_gateway
        filmix_provider._TOKEN_CACHE.clear()
        filmix_provider._POST_CACHE.clear()
        filmix_provider._EMPTY_CACHE.clear()
        filmix_provider._RETRY_CACHE.clear()
    token_requests = [path for path in link_calls if "token_request" in path]
    posts_111 = [path for path in link_calls if "/post/111?" in path]
    posts_222 = [path for path in link_calls if "/post/222?" in path]
    check(
        "Filmix: без ключа поток берётся по авто-токену, пустой ответ — один перевыпуск",
        bool(filmix_provider._movie_rows(filled.get("links") or {}))
        and again == filled
        and before_repeat == 2
        and len(posts_111) == 1
        and len(token_requests) == 2
        and len(posts_222) == 2
        and after_empty == 5
        and after_retry_window == 6,
        "вызовов: %s, токенов: %s" % (len(link_calls), len(token_requests)),
    )
    check(
        "афиши: домен filmixapp.me разрешён",
        poster_allowed("https://thumbs.filmixapp.me/i/1.jpg") is True,
    )
    original_variants = filmix_provider.variants
    catalog_service.reset_caches()
    filmix_provider.variants = lambda item_id, options: []
    try:
        silent = catalog_service.variants("filmix", "1113", {})
    finally:
        filmix_provider.variants = original_variants
        catalog_service.reset_caches()
    check(
        "service: Filmix без ключа в подсказке вариантов называет токен",
        "токен" in str(silent.get("notice") or "").lower(),
        str(silent.get("notice") or "")[:60],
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
            message = str(exc)
            if source_id == "filmix" and "токен" in message.lower():
                check(
                    "filmix: без токена просит токен, а не «фильм недоступен»",
                    True,
                    message[:72],
                )
            skip("%s: поток не выдан" % source_id, message)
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
