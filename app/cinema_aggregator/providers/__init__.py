"""Источники онлайн-каталога: каждый модуль — отдельный балансер/API.

Провайдер обязан предоставить:

* ``SOURCE_ID``, ``TITLE``, ``NOTE`` — идентификатор (он же приходит с клиента),
  название для интерфейса и короткая подпись («фильмы, без сериалов»);
* ``NEEDS_TOKEN`` — нужен ли личный ключ из ``cinema_catalog.keys``;
  ``TOKEN_HINT`` / ``HELP_URL`` / ``GUIDE`` — подсказки для окна ключей;
* ``search(query, limit, options) -> list[dict]`` — список фильмов в общем
  формате каталога (source, id, title, year, note, poster, duration, link,
  overview, genre, rating);
* ``variants(item_id, options) -> list[dict]`` — варианты просмотра:
  ``{"pick", "voice", "season", "episode", "quality", "kind"}`` (озвучка,
  сезон, серия, качество). Необязательная функция: если её нет, у фильма
  один вариант;
* ``play(item_id, options, pick, quality="") -> dict`` — прямой поток
  ``{"url", "kind": "hls"|"video", "title", "headers"}`` для выбранного
  варианта (``pick`` — строка из ``variants``; пусто — лучший по умолчанию).
  ``quality`` («1080p», «720p», «Авто») — необязательный параметр: источники,
  отдающие несколько разрешений, выбирают поток именно этого качества.

``options`` — раздел ``cinema_catalog`` из config.json: адреса зеркал и
токены, которые провайдеры меняют без выпуска новой версии приложения.
Личные ключи пользователя лежат в ``options["keys"][SOURCE_ID]`` (см.
:func:`cinema_aggregator.providers.common.key_of`).
Ошибки — только :class:`cinema_aggregator.errors.ProviderError`.
"""
