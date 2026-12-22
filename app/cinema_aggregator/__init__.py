"""Встроенный онлайн-каталог «Кинозала» GarnyDS.

Провайдеры каталога — это балансеры и открытые API, а не сайты-обёртки:

* :mod:`cinema_aggregator.providers.rutube` — Rutube (поиск + HLS);
* :mod:`cinema_aggregator.providers.vk` — VK Видео (анонимный токен + mp4);
* :mod:`cinema_aggregator.providers.hdvb` — HDVB через apivb.com (HLS);
* :mod:`cinema_aggregator.providers.kodik` — Kodik через открытый API (HLS).

Все четыре доступны из России без VPN, не требуют ключей Кинопоиска/TMDB и
отдают прямой поток, поэтому «Кинозал» играет фильм у всех участников одним
``<video>`` с синхронной паузой и перемоткой.

Описание фильма для карточки каталога берётся из самого источника (Rutube,
VK Видео), а если его там нет — из русской Википедии
(:mod:`cinema_aggregator.overview`).

Использование (сервер комнаты, вне event loop)::

    import cinema_aggregator
    data = cinema_aggregator.search("матрица", "", 12, config)
    stream = cinema_aggregator.play(item["source"], item["id"], config)

Модуль не зависит от FastAPI и сторонних библиотек (только стандартная),
поэтому работает и в настольной сборке, и в APK.
"""

from __future__ import annotations

from . import overview
from .errors import ProviderError
from .service import (
    DEFAULT_LIMIT,
    DEFAULT_SORT,
    FULL_DURATION,
    POSTER_HOSTS,
    PROVIDERS,
    SORTS,
    play,
    poster_allowed,
    reset_caches,
    search,
    sources,
    variants,
)

__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_SORT",
    "FULL_DURATION",
    "POSTER_HOSTS",
    "PROVIDERS",
    "ProviderError",
    "SORTS",
    "overview",
    "play",
    "poster_allowed",
    "reset_caches",
    "search",
    "sources",
    "variants",
]
