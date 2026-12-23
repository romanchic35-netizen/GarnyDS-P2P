"""Общие помощники источников онлайн-каталога.

Здесь только то, что нужно сразу нескольким провайдерам: разбор года и
числовых полей, запросы JSON, небольшой кэш ответов площадок и разбор
мастер-плейлистов HLS (разрешения и выбор качества).
"""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from ..net import fetch_json

YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")

# Публичный токен Kodik из lampac: открыт и работает без регистрации.
KODIK_API = "https://kodik-api.com"
KODIK_PUBLIC_TOKEN = "41dd95f84c21719b09d6c71182237a25"


def digits(value: Any, default: int = 0) -> int:
    """Число из строки/числа: «1 080p» → 1080, мусор → ``default``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default
    match = re.search(r"\d+", str(value or ""))
    return int(match.group(0)) if match else default


# Дата публикации ролика: площадки отдают её unix-временем (VK — `date`) или
# ISO-строкой («2024-10-04T19:29:52» — так её отдаёт Rutube в `created_ts`).
# Оба вида приводим к unix-секундам UTC: по этому полю работает сортировка
# «По дате заливки на сайт».
ISO_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?$"
)


def unix_ts(value: Any, default: int = 0) -> int:
    """unix-время публикации: секунды числом или ISO-строка → секунды.

    Строка без часового пояса считается временем UTC. Пустое поле и мусор не
    ломают сортировку: для них возвращается ``default`` (0 — «дата
    неизвестна»).
    """
    if isinstance(value, bool) or value in (None, ""):
        return default
    if isinstance(value, (int, float)):
        total = int(value)
        return total if total > 0 else default
    text = str(value).strip()
    if not text:
        return default
    if re.fullmatch(r"\d+", text):
        total = int(text)
        return total if total > 0 else default
    if not ISO_TS_RE.match(text):
        return default
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return default
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    total = int(stamp.timestamp())
    return total if total > 0 else default


def year_of(value: Any = None, text: str = "") -> str:
    """Год выпуска: из поля ответа площадки или из названия фильма."""
    number = digits(value, 0) if value not in (None, "") else 0
    if 1900 <= number <= 2100:
        return str(number)
    match = YEAR_RE.search(str(text or ""))
    return match.group(1) if match else ""


def clean_url(value: Any) -> str:
    """Только http/https-ссылка, иначе пустая строка."""
    url = str(value or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    return url if url.startswith(("http://", "https://")) else ""


# --- Метаданные карточки: вид, озвучка, чистое название, длительность ----- #

# Сериал узнаём по словам в названии и по меткам серий в описании:
# «сериал», «сезон», «серия», «1-4 серия», «S01E02». Остальное — фильм.
SERIAL_TITLE_RE = re.compile(
    r"(?i)(?:^|[^\w])(?:сериал\w*|сезон\w*|сери[йя]|серию|серии)(?![\w])"
)
SERIAL_MARKS_RE = re.compile(
    r"(?i)(?:(?:^|[^\w])s\d{1,2}\s*[-._ ]?e\d{1,3}"
    r"|(?:^|[^\w])сезон\s*\d{1,2}"
    r"|\d{1,2}\s*сезон"
    r"|\d{1,3}\s*[-–—]\s*\d{1,3}\s*сери[йяю]"
    r"|\d{1,3}\s*сери[йяю]"
    r"|(?:^|[^\w])(?:серия|серии|серию)\s*\d{1,3})"
)

# Озвучка из строки перевода/описания: порядок правил — от точного к общему.
VOICE_RULES: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"lost\s*film|лостфильм", re.IGNORECASE), "LostFilm"),
    (re.compile(r"anilibria|анилибри[яи]", re.IGNORECASE), "AniLibria"),
    # Студия RHS: в названиях и описаниях пишется латиницей отдельным словом
    # («Матрица (RHS)»), поэтому ищем её только как целое слово.
    (re.compile(r"(?:^|[^\w])rhs(?:$|[^\w])", re.IGNORECASE), "RHS"),
    (re.compile(r"дубляж|дублирован", re.IGNORECASE), "Дубляж"),
    (re.compile(r"многоголос", re.IGNORECASE), "Многоголосый"),
    (re.compile(r"двухголос", re.IGNORECASE), "Двухголосый"),
    (re.compile(r"одноголос|авторск", re.IGNORECASE), "Одноголосый"),
    (re.compile(r"оригинал|original", re.IGNORECASE), "Оригинал"),
    (re.compile(r"субтитр", re.IGNORECASE), "Субтитры"),
)

# Технические пометки в названиях площадок: «[18-2] /», «[HDVB]», «(1999)»,
# «— rutube.ru». В карточке остаётся только настоящее название.
TITLE_PREFIX_RE = re.compile(r"^(?:\[[^\]]*\]|\([^)]*\)|\d+\s*[-–—]\s*\d+)\s*/\s*")
TITLE_TAG_RE = re.compile(
    r"\s*\[[^\]]*(?:hdvb|rutube|kodik|1080|720|480|4k|uhd|hd|без рекламы|дубляж)[^\]]*\]\s*",
    re.IGNORECASE,
)
TITLE_YEAR_RE = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$")
TITLE_DOMAIN_RE = re.compile(
    r"\s*(?:[-–—|]\s*)?(?:https?://)?(?:www\.)?[\w-]+"
    r"\.(?:ru|com|net|org|tv|me|biz|info|pro|cc)\b/?\s*$",
    re.IGNORECASE,
)


# Виды карточек каталога: фильм, сериал, мультфильм и аниме.
KINDS = ("movie", "serial", "cartoon", "anime")

# Синонимы видов, которые приходят от площадок и из строки запроса: параметр
# ``kind`` каталога и поле ``kind`` карточки всегда приводятся к KINDS.
KIND_ALIASES: Dict[str, str] = {
    "movie": "movie",
    "film": "movie",
    "фильм": "movie",
    "фильмы": "movie",
    "serial": "serial",
    "series": "serial",
    "tv": "serial",
    "сериал": "serial",
    "сериалы": "serial",
    "cartoon": "cartoon",
    "animation": "cartoon",
    "мультфильм": "cartoon",
    "мультфильмы": "cartoon",
    "мультсериал": "cartoon",
    "мультик": "cartoon",
    "anime": "anime",
    "аниме": "anime",
}

# Аниме и мультфильмы в названии, жанрах и описании: «аниме», «мультфильм»,
# «мультсериал», «мультик». Проверяются раньше сериалов: «аниме-сериал» —
# это аниме, а «мультсериал» — мультфильм.
ANIME_RE = re.compile(r"(?i)(?:^|[^\w])(?:аниме|anime)(?:$|[^\w])")
CARTOON_RE = re.compile(
    r"(?i)(?:мультфильм\w*|мультсериал\w*|мультик\w*|мульт\b|cartoon\w*)"
)


def normalize_kind(value: Any) -> str:
    """Вид каталога из строки: ``"series"`` → ``"serial"``, мусор → ``""``."""
    text = str(value or "").strip().lower().replace("ё", "е")
    return KIND_ALIASES.get(text, "")


# Подпись вида для ``note`` карточки: «Rutube · сериал», «VK Видео · аниме».
KIND_NOTES: Dict[str, str] = {
    "movie": "фильм",
    "serial": "сериал",
    "cartoon": "мультфильм",
    "anime": "аниме",
}


def kind_note(value: Any) -> str:
    """Русская подпись вида: ``"cartoon"`` → «мультфильм», мусор → «фильм»."""
    return KIND_NOTES.get(normalize_kind(value), "фильм")


def series_kind(title: Any = "", description: Any = "", genres: Any = "") -> str:
    """Вид подборки/плейлиста: сериал, мультсериал или аниме-сериал.

    Подборка собрана из серий, поэтому «фильм» для неё невозможен: если по
    названию и описанию вид не распознан как мультфильм или аниме, это сериал.
    """
    kind = detect_kind(title, description, genres)
    return "serial" if kind == "movie" else kind


def detect_kind(
    title: Any = "",
    description: Any = "",
    genres: Any = "",
    source_type: Any = "",
) -> str:
    """Вид карточки каталога: ``movie``, ``serial``, ``cartoon`` или ``anime``.

    Порядок правил: явный тип источника → аниме → мультфильм → сериал →
    фильм. Тип источника (``anime-serial``, ``cartoon-serial`` и т. п.)
    главнее текста: название «Наруто» без пометок останется аниме, если
    площадка так его и пометила.
    """
    kind = normalize_kind(source_type)
    if kind:
        return kind
    # Типы площадок вида «anime-serial», «cartoon-serial», «foreign-movie»:
    # синонимов в KIND_ALIASES для них нет, поэтому разбираем основу типа.
    raw_type = str(source_type or "").strip().lower()
    if raw_type:
        if "anime" in raw_type or ANIME_RE.search(raw_type):
            return "anime"
        if "cartoon" in raw_type or CARTOON_RE.search(raw_type):
            return "cartoon"
        if "serial" in raw_type:
            return "serial"
        if "movie" in raw_type or "film" in raw_type:
            return "movie"
    name = str(title or "")
    text = str(description or "")
    extras = f"{genres or ''} {text}"
    if ANIME_RE.search(f"{name} {extras}"):
        return "anime"
    if CARTOON_RE.search(f"{name} {extras}"):
        return "cartoon"
    if SERIAL_TITLE_RE.search(name) or SERIAL_MARKS_RE.search(name):
        return "serial"
    if SERIAL_MARKS_RE.search(text):
        return "serial"
    return "movie"


# --- Серии и сезоны в названиях роликов (Rutube, VK Видео) ---------------- #

# «S01E02», «s1 e3» — сезон и серия латиницей, как в раздачах.
EPISODE_SE_RE = re.compile(r"(?i)(?:^|[^\w])s\s*(\d{1,2})\s*[-._ ]?\s*e\s*(\d{1,3})(?![\w])")
# «2 сезон», «сезон 2», «2-й сезон» — номер сезона словом.
SEASON_WORD_RE = re.compile(
    r"(?i)(?:(\d{1,2})\s*[-–—]?\s*(?:й|ой|ый|ий)?\s*сезон\w*|сезон\w*\s*(\d{1,2}))"
)
# Номер серии: «серия 5», «5 серия», «5-я серия», «выпуск 5», «эпизод 5», «часть 5».
EPISODE_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"(?i)сери[йяю]\s*(\d{1,3})(?!\d)"),
    re.compile(r"(?i)(\d{1,3})\s*[-–—]?\s*(?:я|ой|ый|ая)?\s*сери[яю](?![а-яё])"),
    re.compile(r"(?i)выпуск\w*\s*(\d{1,3})(?!\d)"),
    re.compile(r"(?i)(\d{1,3})\s*[-–—]?\s*выпуск\w*"),
    re.compile(r"(?i)эпизод\w*\s*(\d{1,3})(?!\d)"),
    re.compile(r"(?i)(\d{1,3})\s*[-–—]?\s*эпизод\w*"),
    re.compile(r"(?i)(?:^|[^\w])part\s*(\d{1,3})(?!\d)"),
    re.compile(r"(?i)(?:^|[^\w])часть\s*(\d{1,3})(?!\d)"),
)
# Диапазон серий («серии 1-10», «выпуски 5-8», «1-10 серия»): это сборник,
# а не одна серия, — такие ролики в ряд серий не попадают.
EPISODE_RANGE_RE = re.compile(
    r"(?i)(?:\d{1,3}\s*[-–—]\s*\d{1,3}\s*(?:сери|выпуск|эпизод)"
    r"|(?:сери|выпуск|эпизод)\w*\s*\d{1,3}\s*[-–—]\s*\d{1,3})"
)
# Служебные фразы, которые вырезаются из названия до разбора слов: сборники
# студий, латинские дубли имени и апскейлы — иначе один сериал распадается на
# несколько ключей («ну погоди» и «ну погоди новогодний золотая коллекция»).
EPISODE_NOISE_PHRASE_RE = re.compile(
    r"(?i)(?:золот\w*\s+коллекц\w*|союзмультфильм\w*|souzmultfilm\w*|"
    r"nu\s+pogody|ai[-\s]?upscal\w*|апскейл\w*|официальн\w*\s+канал\w*)"
)
# Служебные слова, которые не участвуют в ключе склейки серий в один сериал.
EPISODE_NOISE_RE = re.compile(
    r"(?i)\b(?:сериал\w*|сезон\w*|сери[йяю]|серии|серий|сериях|выпуск\w*|эпизод\w*|"
    r"часть|части|полный|полностью|подряд|все|всё|смотреть|онлайн|бесплатно|"
    r"качестве|хорошем|новые|новый|hd|full|web|rip|официальн\w*|upscal\w*|"
    r"720p|1080p|480p|4k|uhd)\b"
)


def episode_number(title: Any = "", description: Any = "") -> Tuple[int, int]:
    """Сезон и серия из названия: ``(сезон, серия)``; ``(0, 0)`` — не распознано.

    Сезон без пометки считается первым: у роликов Rutube и VK сезоны почти
    никогда не указаны. Сборники («серии 1-10») и пометки количества серий
    («16 серий» — это число серий, а не серия №16) серией не считаются.
    """
    text = f"{title or ''} {description or ''}"
    if not text.strip() or EPISODE_RANGE_RE.search(text):
        return 0, 0
    season = 0
    season_match = SEASON_WORD_RE.search(text)
    if season_match:
        season = digits(season_match.group(1) or season_match.group(2), 0)
    se = EPISODE_SE_RE.search(text)
    if se:
        number = digits(se.group(2), 0)
        if number > 0:
            return digits(se.group(1), 0) or 1, number
    for pattern in EPISODE_PATTERNS:
        found = pattern.search(text)
        if not found:
            continue
        number = digits(found.group(1), 0)
        if number > 0:
            return season or 1, number
    return season, 0


def episode_base_title(title: Any = "") -> str:
    """Ключ сериала: название без сезонов, серий, года и служебных слов.

    «Ну погоди! Серия 3 (1986)» и «Ну погоди — 4 серия» дают один ключ
    «ну погоди», по нему серии разных каналов склеиваются в один сериал.
    """
    text = str(title or "").replace("ё", "е").replace("Ё", "Е").lower()
    if not text:
        return ""
    text = YEAR_RE.sub(" ", text)
    text = text.replace("_", " ")
    text = EPISODE_NOISE_PHRASE_RE.sub(" ", text)
    text = EPISODE_NOISE_RE.sub(" ", text)
    text = re.sub(r"\d{1,4}", " ", text)
    text = re.sub(r"[^\w\s]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def series_key(title: Any = "") -> str:
    """Ключ сериала: часть названия до номера сезона или серии.

    «Джентльмены 1 сезон 1 серия «Изысканная агрессия» (сериал, 2024)» →
    «джентльмены», и у второй серии «Джентльмены 1 сезон 2 серия «Всё по
    плану»» ключ тот же: название эпизода после номера серии в ключ не входит.
    Пометки после номера серии («сезон 1 — серия 2») тоже отсекаются: ключ
    берётся по самому раннему совпадению маркера сезона или серии.
    """
    text = str(title or "")
    if not text.strip():
        return ""
    offsets: List[int] = []
    for pattern in (EPISODE_SE_RE, SEASON_WORD_RE) + EPISODE_PATTERNS:
        found = pattern.search(text)
        if found:
            offsets.append(found.start())
    head = text[: min(offsets)] if offsets else text
    return episode_base_title(head)


# --- Подборки и альбомы площадок (Rutube, VK Видео) ----------------------- #

# Тип и год в названии подборки: «Паук-Нуар (цветная версия) (сериал, 2026)» →
# «Паук-Нуар (цветная версия)». Скобки с чем-то другим («(цветная версия)»)
# — часть названия, их не трогаем: иначе версии сериала слились бы в одну.
PLAYLIST_TYPE_RE = re.compile(
    r"(?i)\(\s*(?:мини[- ])?(?:теле)?(?:сериал|мультсериал|фильм|мультфильм|"
    r"шоу|тв-шоу|передача|документальн\w*)\w*[^)]*\)"
)
# Слова тематических подборок каналов («Комедии США», «Все фильмы»): это не
# название сериала, по ним подборка или альбом к ролику не подбираются.
PLAYLIST_GENERIC = frozenset(
    (
        "фильмы",
        "сериалы",
        "мультфильмы",
        "мультсериалы",
        "мультики",
        "комедии",
        "мелодрамы",
        "боевики",
        "триллеры",
        "ужасы",
        "драмы",
        "фэнтези",
        "фантастика",
        "детективы",
        "приключения",
        "новинки",
        "шоу",
        "передачи",
        "клипы",
        "концерты",
        "подборка",
        "подборки",
        "лучшее",
        "русские",
        "зарубежные",
        "американские",
        "советские",
        "отечественные",
        "индийские",
        "турецкие",
        "корейские",
        "сша",
        "россии",
        "ссср",
        "европы",
        "азии",
    )
)


def playlist_key(value: Any = "") -> str:
    """Ключ подборки/альбома: название без типа, года, сезона и служебных слов.

    «Паук-Нуар (цветная версия) (сериал, 2026)» → «паук нуар цветная версия»,
    «Кухня | 6 сезон» → «кухня»: по этому ключу подборка канала находится по
    названию ролика (см. :func:`playlist_matches`).
    """
    text = str(value or "").replace("ё", "е").replace("Ё", "Е").lower()
    if not text:
        return ""
    text = text.replace("_", " ")
    text = PLAYLIST_TYPE_RE.sub(" ", text)
    text = YEAR_RE.sub(" ", text)
    text = EPISODE_NOISE_PHRASE_RE.sub(" ", text)
    text = EPISODE_NOISE_RE.sub(" ", text)
    text = re.sub(r"\d{1,4}", " ", text)
    text = re.sub(r"[^\w\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def playlist_season(value: Any = "") -> int:
    """Сезон из названия подборки/альбома: «Кухня | 6 сезон» → 6; иначе 0."""
    match = SEASON_WORD_RE.search(str(value or ""))
    if not match:
        return 0
    return digits(match.group(1) or match.group(2), 0)


def playlist_matches(name: Any, title: Any) -> bool:
    """Подборка ``name`` относится к ролику ``title``: её ключ — начало ключа ролика.

    Название ролика продолжается номером серии и названием эпизода
    («Экстраординарная 1 сезон 1 серия «Без дара»»), поэтому ключ подборки
    («экстраординарная») сверяется с началом ключа ролика, а не на равенство.
    Тематические подборки каналов («Комедии США», «Все фильмы») не подходят:
    их названия — не название сериала.
    """
    key = playlist_key(name)
    if len(key) < 3:
        return False
    if all(word in PLAYLIST_GENERIC for word in key.split()):
        return False
    roll = episode_base_title(title)
    if not roll:
        return False
    return roll == key or roll.startswith(key + " ")


def series_count_text(count: Any) -> str:
    """Число серий словами: ``13`` → «13 серий», ``2`` → «2 серии», ``1`` → «1 серия»."""
    total = max(0, digits(count, 0))
    tail = total % 100
    if 10 < tail < 20:
        word = "серий"
    elif tail % 10 == 1:
        word = "серия"
    elif 1 < tail % 10 < 5:
        word = "серии"
    else:
        word = "серий"
    return f"{total} {word}"


def playlist_note(count: Any) -> str:
    """Подпись плейлиста для карточки: «Плейлист · 13 серий»."""
    return f"Плейлист · {series_count_text(count)}"


def detect_voice(text: Any = "") -> str:
    """Озвучка из перевода или описания: «Дубляж», «Многоголосый», … (или пусто)."""
    value = str(text or "")
    if not value:
        return ""
    for pattern, label in VOICE_RULES:
        if pattern.search(value):
            return label
    return ""


def clean_title(value: Any = "") -> str:
    """Название без служебных пометок площадок; пустое не возвращаем."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    result = TITLE_PREFIX_RE.sub("", text)
    result = TITLE_TAG_RE.sub(" ", result)
    result = TITLE_YEAR_RE.sub("", result)
    result = TITLE_DOMAIN_RE.sub("", result)
    result = " ".join(result.split()).strip(" -–—|/")
    return result or text


def human_duration(seconds: Any) -> str:
    """Длительность для подписи: ``5520`` → «1 ч 32 мин», ``2400`` → «40 мин»."""
    total = digits(seconds, 0)
    if total <= 0:
        return ""
    hours, minutes = divmod(total // 60, 60)
    if hours > 0:
        return f"{hours} ч {minutes:02d} мин" if minutes else f"{hours} ч"
    return f"{minutes} мин" if minutes > 0 else "меньше минуты"


def get_json(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
    what: str = "источник",
) -> Any:
    return fetch_json(url, headers=headers, timeout=timeout, what=what)


class TTLCache:
    """Небольшой кэш ответов площадки в памяти процесса (потокобезопасный)."""

    def __init__(self, ttl: float = 600.0, limit: int = 64) -> None:
        self.ttl = float(ttl)
        self.limit = int(limit)
        self._data: Dict[str, Tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                return None
            if time.time() - entry[0] > self.ttl:
                self._data.pop(key, None)
                return None
            return entry[1]

    def put(self, key: str, value: Any) -> Any:
        with self._lock:
            self._data[key] = (time.time(), value)
            if len(self._data) > self.limit:
                oldest = min(self._data, key=lambda name: self._data[name][0])
                self._data.pop(oldest, None)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


# --- Мастер-плейлист HLS: разрешения и ссылки на дочерние потоки ---------- #

HLS_RESOLUTION_RE = re.compile(r"RESOLUTION=\d+x(\d+)", re.IGNORECASE)


def hls_streams(text: Any, base_url: str = "") -> List[Tuple[int, str]]:
    """Потоки мастер-плейлиста ``.m3u8``: ``[(высота, ссылка), ...]``.

    Каждая строка ``#EXT-X-STREAM-INF`` с атрибутом ``RESOLUTION=WxH``
    связывается со следующей за ней строкой-ссылкой на дочерний плейлист.
    Относительные ссылки дополняются адресом мастер-плейлиста (``base_url``),
    повторы одной высоты отбрасываются, результат — от большего к меньшему.
    Мастер без ``RESOLUTION`` или обычный медиа-плейлист дают пустой список.
    """
    rows: Dict[int, str] = {}
    pending = 0
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.upper().startswith("#EXT-X-STREAM-INF"):
                match = HLS_RESOLUTION_RE.search(line)
                pending = int(match.group(1)) if match else 0
            continue
        if pending <= 0:
            continue
        link = line.split("|", 1)[0].strip()
        if base_url:
            link = urljoin(base_url, link)
        if link.startswith(("http://", "https://")) and pending not in rows:
            rows[pending] = link
        pending = 0
    return sorted(rows.items(), key=lambda row: -row[0])


def quality_label(height: Any) -> str:
    """Подпись разрешения для интерфейса: ``1920x1080`` / ``1080`` → «1080p»."""
    value = digits(height, 0)
    return f"{value}p" if value > 0 else ""


def pick_height(pick: Any = "", quality: Any = "") -> int:
    """Высота из выбора ``q:1080`` и/или качества «1080p» (0 — «Авто»/не задано)."""
    text = str(pick or "").strip().lower()
    if text.startswith("q:"):
        value = digits(text[2:], 0)
        if value > 0:
            return value
    return digits(quality, 0)
