"""Перекодирование фильмов «Кинозала» через ffmpeg.exe.

Зачем модуль нужен
------------------
Браузер (WebView2/Chrome) играет далеко не всё: MKV, AVI, WMV, HEVC, AC-3
и десять звуковых дорожек в одном файле для него «битые». Вместо того чтобы
просить пользователя конвертировать фильм вручную, сервер комнаты читает
файл с диска и отдаёт его браузеру потоком в MP4 (H.264 + AAC), который
играет везде.

Устройство
----------
* :func:`find_ffmpeg` — поиск ``ffmpeg.exe`` (переменная окружения, папка
  сборки, ``tools/ffmpeg``, PATH);
* :func:`probe_file` — разбор вывода ``ffmpeg -i``: длительность, контейнер,
  видеокодек с пиксельным форматом, звуковой кодек первой дорожки и списки
  звуковых (:data:`parse_tracks`) и субтитровых дорожек;
* :func:`direct_play_safe` — можно ли отдать файл браузеру как есть. Прямой
  проигрыш разрешён только для MP4/MOV с h264+yuv420p и понятным браузеру
  звуком (AAC, MP3, Opus, Vorbis) либо для WebM с VP8/VP9/AV1. Иначе MKV с
  AC-3 или DTS играл бы без звука: контейнер Chromium разбирает, а звук нет;
* :func:`build_command` — команда перекодирования: ``-c:v copy`` для
  h264/yuv420p (видео можно не трогать) либо ``libx264`` с настройками
  «быстро и без задержек», звук всегда AAC stereo 48 кГц. Параметр ``audio``
  выбирает звуковую дорожку (``-map 0:a:N``): в MKV их часто несколько
  (дубляж, оригинал, комментарий), а браузер играет только первую;
* :func:`extract_subtitles` — текстовая дорожка субтитров в WebVTT: каждый
  зритель выбирает субтитры сам, они не вжигаются в картинку и не зависят от
  перекодирования видео;
* :class:`StreamManager` — учёт процессов по ``sid`` клиента: остановка
  потока зрителя не трогает потоки остальных, а при закрытии кинозала,
  выходе из комнаты и остановке сервера все процессы гарантированно
  завершаются (``terminate`` -> ожидание -> ``kill``).

Модуль не зависит от FastAPI и умеет работать без ffmpeg: тогда он просто
сообщает, что перекодирование недоступно, и приложение продолжает играть
файлы, которые браузер понимает сам.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# Окно консоли ffmpeg в windowed-сборке быть не должно.
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Свой путь к ffmpeg.exe: удобно для тестов и нестандартных сборок.
FFMPEG_ENV = "GARNYDS_FFMPEG"

# Сколько ждать ответа ``ffmpeg -i``: диск с фильмом может «просыпаться».
PROBE_TIMEOUT = 8.0
# Кэш проб живёт час: файл за фильм не меняется.
PROBE_CACHE_TTL = 3600.0
PROBE_CACHE_LIMIT = 64

# Больше потоков одновременно держать не нужно: комната небольшая, а каждый
# процесс занимает память и диск.
MAX_STREAMS = 8
CHUNK_SIZE = 262144
STDERR_LINES = 40

# Фрагмент MP4 по 2 секунды: браузер начинает играть сразу, а не ждёт
# ключевого кадра через десять секунд (у ``-c:v copy`` свои keyframes).
FRAGMENT_MICROSECONDS = 2000000

# Пиксельные форматы, которые встречаются в выводе ``ffmpeg -i``. Список
# отсортирован от длинных к коротким: иначе ``yuv420p`` «нашёлся» бы внутри
# ``yuv420p10le``.
KNOWN_PIXEL_FORMATS = (
    "yuv420p10le",
    "yuv420p10be",
    "yuv422p10le",
    "yuv444p10le",
    "yuv420p12le",
    "yuv420p16le",
    "yuvj420p",
    "yuvj422p",
    "yuvj444p",
    "yuv420p",
    "yuv422p",
    "yuv444p",
    "nv12",
    "nv16",
    "p010le",
    "p016le",
    "rgb24",
    "bgr24",
    "rgba",
    "bgra",
    "gray",
)

# Только эти кодеки и формат безопасно копировать в MP4 без перекодирования.
COPYABLE_CODECS = {"h264"}

# Контейнеры, которые браузер открывает сам. Всё остальное (MKV, AVI, TS,
# ASF) отдаём через ffmpeg: иначе фильм играл бы «наполовину» — видео есть,
# а звук браузер не декодирует.
DIRECT_CONTAINERS = {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}
MATROSKA_CONTAINERS = {"matroska", "webm"}
WEBM_VIDEO_CODECS = {"vp8", "vp9", "av1"}

# Звук, который браузер декодирует сам. AC-3, E-AC-3, DTS, TrueHD, MP2 и PCM
# он не понимает: из такого файла шло только видео, поэтому звук всегда
# перекодируется в AAC.
DIRECT_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis"}

# Субтитры, которые ffmpeg переводит в WebVTT (текстовые). Графические
# (PGS от Blu-ray, DVD) в текст не переводятся: их пришлось бы вжигать в
# картинку, а это перекодирование видео — такие дорожки не предлагаем.
TEXT_SUBTITLE_CODECS = {
    "subrip",
    "srt",
    "ass",
    "ssa",
    "mov_text",
    "webvtt",
    "text",
    "microdvd",
    "mpl2",
    "jacosub",
    "sami",
    "realtext",
    "subviewer",
    "subviewer1",
    "vplayer",
    "pjs",
    "stl",
    "scc",
    "aqtitle",
    "lrc",
}

# Сколько дорожек показывать в интерфейсе: в фильме их единицы, а не сотни.
MAX_TRACKS = 32
# Субтитры читаются один раз и кэшируются: перемотка не должна повторять запуск.
SUBTITLE_TIMEOUT = 30.0
SUBTITLE_CACHE_TTL = 3600.0
SUBTITLE_CACHE_LIMIT = 16
# Больше этого объёма WebVTT в памяти держать не нужно (это часы текста).
SUBTITLE_MAX_BYTES = 8 * 1024 * 1024

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_RE = re.compile(
    r"Stream #\d+:\d+(?:\[[^\]]*\])?(?:\([^)]*\))?[^:]*: Video: ([A-Za-z0-9_]+)"
)
_AUDIO_RE = re.compile(
    r"Stream #\d+:\d+(?:\[[^\]]*\])?(?:\([^)]*\))?[^:]*: Audio: ([A-Za-z0-9_]+)"
)
_VIDEO_LINE_RE = re.compile(r"Stream #\d+:\d+.*?: Video:")
_INPUT_RE = re.compile(r"^Input #\d+,\s*(.+?),\s*from\s", re.MULTILINE)
_STREAM_RE = re.compile(
    r"Stream #\d+:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?[^:]*: "
    r"(Video|Audio|Subtitle|Data|Attachment):\s*(.*)"
)
_TITLE_LINE_RE = re.compile(r"^\s*title\s*:\s*(.+?)\s*$")
_LANGUAGE_LINE_RE = re.compile(r"^\s*language\s*:\s*([A-Za-z0-9_-]+)\s*$")
_FLAGS_RE = re.compile(r"\(([^)]*(?:default|forced)[^)]*)\)", re.IGNORECASE)

_ffmpeg_cache_lock = threading.Lock()
_ffmpeg_cache: Dict[str, Any] = {"value": None, "checked": False}
_probe_cache_lock = threading.Lock()
_probe_cache: Dict[str, Dict[str, Any]] = {}
_subtitle_cache_lock = threading.Lock()
_subtitle_cache: Dict[str, Dict[str, Any]] = {}


def _exe_suffix() -> str:
    return ".exe" if os.name == "nt" else ""


def _safe_dir(path: Any) -> Optional[Path]:
    try:
        return Path(str(path)).expanduser()
    except (OSError, ValueError):
        return None


def ffmpeg_candidates() -> List[Path]:
    """Все места, где может лежать ffmpeg.exe, в порядке приоритета.

    Первым идёт явный путь из переменной окружения, затем папка сборки
    (``GarnyDS.exe`` + ``ffmpeg`` рядом), затем ``_internal`` (onedir),
    затем ``tools/ffmpeg`` проекта и, наконец, PATH.
    """
    suffix = _exe_suffix()
    candidates: List[Path] = []

    raw = str(os.environ.get(FFMPEG_ENV) or "").strip().strip('"')
    if raw:
        direct = _safe_dir(raw)
        if direct is not None:
            candidates.append(direct)
            if direct.is_dir():
                candidates.append(direct / f"ffmpeg{suffix}")
                candidates.append(direct / "bin" / f"ffmpeg{suffix}")

    # Окно программы: ffmpeg кладётся рядом с exe (см. tools/build.ps1).
    if getattr(sys, "frozen", False):
        exe_dir = _safe_dir(Path(sys.executable).resolve().parent)
        if exe_dir is not None:
            candidates.extend(
                [
                    exe_dir / f"ffmpeg{suffix}",
                    exe_dir / "ffmpeg" / f"ffmpeg{suffix}",
                    exe_dir / "ffmpeg" / "bin" / f"ffmpeg{suffix}",
                ]
            )

    bundle = _safe_dir(getattr(sys, "_MEIPASS", "") or "")
    if bundle is not None:
        candidates.extend(
            [
                bundle / f"ffmpeg{suffix}",
                bundle / "ffmpeg" / f"ffmpeg{suffix}",
            ]
        )

    here = _safe_dir(__file__)
    if here is not None:
        module_dir = here.parent
        project_dir = module_dir.parent
        candidates.extend(
            [
                module_dir / f"ffmpeg{suffix}",
                module_dir / "bin" / f"ffmpeg{suffix}",
                module_dir / "vendor" / f"ffmpeg{suffix}",
                project_dir / "tools" / "ffmpeg" / "bin" / f"ffmpeg{suffix}",
                project_dir / "tools" / "ffmpeg" / f"ffmpeg{suffix}",
            ]
        )

    which = shutil.which("ffmpeg")
    if which:
        found = _safe_dir(which)
        if found is not None:
            candidates.append(found)

    unique: List[Path] = []
    seen = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return unique


def find_ffmpeg(force: bool = False) -> str:
    """Путь к рабочему ffmpeg.exe или пустая строка.

    Результат кэшируется: поиск не должен повторяться на каждый запрос.
    ``force=True`` нужен после того, как пользователь положил файл вручную.
    """
    with _ffmpeg_cache_lock:
        if _ffmpeg_cache["checked"] and not force:
            return str(_ffmpeg_cache["value"] or "")
        value = ""
        for candidate in ffmpeg_candidates():
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    value = str(candidate)
                    break
            except OSError:
                continue
        _ffmpeg_cache["value"] = value
        _ffmpeg_cache["checked"] = True
        return value


def clear_cache() -> None:
    """Сбрасывает кэш поиска ffmpeg и проб (нужно тестам и обновлению)."""
    with _ffmpeg_cache_lock:
        _ffmpeg_cache["value"] = None
        _ffmpeg_cache["checked"] = False
    with _probe_cache_lock:
        _probe_cache.clear()
    with _subtitle_cache_lock:
        _subtitle_cache.clear()


def ffmpeg_hint() -> str:
    """Понятная подсказка, куда положить ffmpeg.exe, если его нет."""
    suffix = _exe_suffix()
    return (
        "Перекодирование недоступно: не найден ffmpeg%s. Положите его в папку "
        "программы или в tools\\ffmpeg\\bin\\ffmpeg%s (либо укажите путь в "
        "переменной окружения %s)." % (suffix, suffix, FFMPEG_ENV)
    )


def status() -> Dict[str, Any]:
    """Состояние перекодирования для интерфейса и журнала."""
    path = find_ffmpeg()
    return {
        "available": bool(path),
        "path": path,
        "hint": "" if path else ffmpeg_hint(),
        "maxStreams": MAX_STREAMS,
    }


def _parse_clock(text: str) -> float:
    match = _DURATION_RE.search(text or "")
    if not match:
        return 0.0
    hours, minutes, seconds = match.groups()
    try:
        return float(hours) * 3600.0 + float(minutes) * 60.0 + float(seconds)
    except (TypeError, ValueError):
        return 0.0


def _pixel_format_in(line: str) -> str:
    for name in KNOWN_PIXEL_FORMATS:
        if re.search(r"(?<![a-z0-9_])%s(?![a-z0-9_])" % re.escape(name), line):
            return name
    return ""


def subtitle_supported(codec: str) -> bool:
    """Переводится ли эта дорожка субтитров в WebVTT (текстовые — да)."""
    return str(codec or "").strip().lower() in TEXT_SUBTITLE_CODECS


def _channels_from(rest: str) -> int:
    """Число каналов звуковой дорожки из строки ``Audio: … 5.1(side) …``."""
    text = str(rest or "")
    if re.search(r"\bstereo\b", text):
        return 2
    if re.search(r"\bmono\b", text):
        return 1
    match = re.search(r"\b(\d+)\.(\d+)(?:\([^)]*\))?", text)
    if match:
        try:
            return int(match.group(1)) + int(match.group(2))
        except (TypeError, ValueError):
            return 0
    match = re.search(r"\b(\d+)\s+channels?\b", text)
    if match:
        try:
            return int(match.group(1))
        except (TypeError, ValueError):
            return 0
    return 0


def _stream_flags(rest: str) -> str:
    """Пометки ``(default)`` / ``(forced)`` из конца строки потока."""
    tail = str(rest or "")
    match = _FLAGS_RE.search(tail)
    return match.group(1).strip().lower() if match else ""


def parse_tracks(text: str, limit: int = MAX_TRACKS) -> Dict[str, List[Dict[str, Any]]]:
    """Списки звуковых и субтитровых дорожек из вывода ``ffmpeg -i``.

    Номер дорожки (``index``) — её порядок среди потоков того же типа:
    именно его принимают ``-map 0:a:N`` и ``-map 0:s:N``. Язык берётся из
    ``Stream #0:1(rus): …``, название — из ``Metadata: title : …``.
    """
    audio: List[Dict[str, Any]] = []
    subtitles: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in str(text or "").splitlines():
        match = _STREAM_RE.search(line)
        if match:
            current = None
            _number, language, kind, rest = match.groups()
            lang = str(language or "").strip().lower()[:16]
            codec = (str(rest or "").split(",", 1)[0].split(" ", 1)[0] or "").strip().lower()
            if kind == "Audio" and len(audio) < limit:
                current = {
                    "index": len(audio),
                    "codec": codec[:24],
                    "channels": _channels_from(rest),
                    "language": lang,
                    "title": "",
                    "default": "default" in _stream_flags(rest),
                }
                audio.append(current)
            elif kind == "Subtitle" and len(subtitles) < limit:
                current = {
                    "index": len(subtitles),
                    "codec": codec[:24],
                    "language": lang,
                    "title": "",
                    "default": "default" in _stream_flags(rest),
                    "supported": subtitle_supported(codec),
                }
                subtitles.append(current)
            continue
        if current is None:
            continue
        title = _TITLE_LINE_RE.match(line)
        if title and not current.get("title"):
            current["title"] = title.group(1)[:80]
            continue
        language = _LANGUAGE_LINE_RE.match(line)
        if language and not current.get("language"):
            current["language"] = language.group(1).strip().lower()[:16]
    return {"audioTracks": audio, "subtitleTracks": subtitles}


def parse_probe_text(text: str) -> Dict[str, Any]:
    """Разбирает вывод ``ffmpeg -i`` без запуска процесса (тестируется отдельно)."""
    body = str(text or "")
    video_codec = ""
    for line in body.splitlines():
        if not _VIDEO_LINE_RE.search(line):
            continue
        match = _VIDEO_RE.search(line)
        if match:
            video_codec = match.group(1).lower()
            break
    pixel_format = ""
    for line in body.splitlines():
        if not _VIDEO_LINE_RE.search(line):
            continue
        pixel_format = _pixel_format_in(line)
        if pixel_format:
            break
    audio_codec = ""
    match = _AUDIO_RE.search(body)
    if match:
        audio_codec = match.group(1).lower()
    container = ""
    match = _INPUT_RE.search(body)
    if match:
        container = match.group(1).strip().lower()
    tracks = parse_tracks(body)
    return {
        "duration": _parse_clock(body),
        "container": container,
        "videoCodec": video_codec,
        "pixelFormat": pixel_format,
        "audioCodec": audio_codec,
        "audioTracks": tracks["audioTracks"],
        "subtitleTracks": tracks["subtitleTracks"],
        "multiAudio": len(tracks["audioTracks"]) > 1,
    }


def copy_video_safe(probe: Dict[str, Any]) -> bool:
    """Можно ли отдать видеопоток как есть (без перекодирования)."""
    codec = str((probe or {}).get("videoCodec") or "").lower()
    pixel = str((probe or {}).get("pixelFormat") or "").lower()
    return codec in COPYABLE_CODECS and pixel == "yuv420p"


def copy_audio_safe(probe: Dict[str, Any]) -> bool:
    """Декодирует ли браузер звук этого файла без перекодирования.

    Пустой кодек означает, что звуковой дорожки нет вовсе: перекодировать
    нечего, такой файл можно играть напрямую.
    """
    codec = str((probe or {}).get("audioCodec") or "").lower()
    return not codec or codec in DIRECT_AUDIO_CODECS


def container_tokens(probe: Dict[str, Any]) -> set:
    """Форматы контейнера из строки ``Input #0, mov,mp4,…``.

    ffmpeg перечисляет через запятую все расширения одного демуксера,
    поэтому MP4 — это ``mov, mp4, m4a, 3gp, 3g2, mj2``.
    """
    raw = str((probe or {}).get("container") or "").lower()
    return {token.strip() for token in raw.split(",") if token.strip()}


def webm_direct_safe(probe: Dict[str, Any]) -> bool:
    """WebM/MKV с VP8/VP9/AV1 браузер играет сам — ffmpeg не нужен."""
    tokens = container_tokens(probe)
    if not tokens or not tokens <= MATROSKA_CONTAINERS:
        return False
    codec = str((probe or {}).get("videoCodec") or "").lower()
    return codec in WEBM_VIDEO_CODECS and copy_audio_safe(probe)


def direct_play_safe(probe: Dict[str, Any]) -> bool:
    """Можно ли отдать файл браузеру как есть, без перекодирования.

    Проверяются все три условия сразу: контейнер, видеокодек и звук. Раньше
    смотрели только видео, поэтому MKV с AC-3 или DTS играл без звука:
    Chromium разбирал контейнер и H.264, а звуковую дорожку — нет.
    """
    info = probe or {}
    if not copy_audio_safe(info):
        return False
    tokens = container_tokens(info)
    if tokens and tokens <= DIRECT_CONTAINERS:
        return copy_video_safe(info)
    return webm_direct_safe(info)


def _cache_key(path: Path, size: int, mtime: float) -> str:
    return "%s|%d|%.3f" % (str(path).lower(), int(size), float(mtime))


def _probe_cache_get(key: str) -> Optional[Dict[str, Any]]:
    with _probe_cache_lock:
        entry = _probe_cache.get(key)
        if not entry:
            return None
        if time.time() - float(entry.get("cached") or 0.0) > PROBE_CACHE_TTL:
            _probe_cache.pop(key, None)
            return None
        value = dict(entry.get("value") or {})
        value["cached"] = True
        return value


def _probe_cache_put(key: str, value: Dict[str, Any]) -> None:
    with _probe_cache_lock:
        if len(_probe_cache) >= PROBE_CACHE_LIMIT:
            oldest = sorted(
                _probe_cache.items(),
                key=lambda item: float(item[1].get("cached") or 0.0),
            )
            for old_key, _ in oldest[: max(1, PROBE_CACHE_LIMIT // 4)]:
                _probe_cache.pop(old_key, None)
        _probe_cache[key] = {"cached": time.time(), "value": dict(value)}


def probe_file(
    path: str, logger: Optional[Callable[[str], None]] = None
) -> Dict[str, Any]:
    """Читает параметры файла через ``ffmpeg -i`` (без декодирования).

    Возвращает словарь с ``ok``: при ошибке в нём ``error``, а интерфейс
    показывает понятное сообщение вместо вечной загрузки.
    """
    candidate = _safe_dir(path)
    result: Dict[str, Any] = {
        "ok": False,
        "duration": 0.0,
        "container": "",
        "videoCodec": "",
        "pixelFormat": "",
        "audioCodec": "",
        "audioTracks": [],
        "subtitleTracks": [],
        "multiAudio": False,
        "copyVideo": False,
        "copyAudio": False,
        "directPlay": False,
        "error": "",
    }
    if candidate is None or not candidate.is_file():
        result["error"] = "Файл недоступен"
        return result
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        result["error"] = ffmpeg_hint()
        return result
    try:
        stat = candidate.stat()
    except OSError as exc:
        result["error"] = "Не удалось прочитать файл: %s" % exc
        return result
    key = _cache_key(candidate, stat.st_size, stat.st_mtime)
    cached = _probe_cache_get(key)
    if cached is not None:
        return cached

    command = [ffmpeg, "-hide_banner", "-nostdin", "-i", str(candidate)]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=PROBE_TIMEOUT,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        raw = (completed.stderr or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        result["error"] = "Файл не отвечает: проверка формата заняла слишком много времени"
        return result
    except OSError as exc:
        result["error"] = "ffmpeg не запустился: %s" % exc
        return result

    parsed = parse_probe_text(raw)
    result.update(parsed)
    result["copyVideo"] = copy_video_safe(parsed)
    result["copyAudio"] = copy_audio_safe(parsed)
    result["directPlay"] = direct_play_safe(parsed)
    if not parsed["videoCodec"]:
        result["error"] = "В файле нет видеодорожки"
        tail = "\n".join(raw.strip().splitlines()[-4:])
        if logger is not None and tail:
            logger("кинозал: ffmpeg не нашёл видео в «%s»: %s" % (candidate.name, tail))
        return result
    result["ok"] = True
    _probe_cache_put(key, result)
    return result




def audio_map_for(audio: Any = None) -> str:
    """Карта звуковой дорожки для ``-map``: ``0:a:N?`` (``?`` — не обязательна).

    Номер дорожки приходит из интерфейса уже проверенным, но команда
    собирается и в тестах, поэтому значение приводится к неотрицательному
    числу: отрицательное или мусор означают первую дорожку.
    """
    try:
        index = int(audio)
    except (TypeError, ValueError):
        index = 0
    if index < 0 or index >= MAX_TRACKS:
        index = 0
    return "0:a:%d?" % index


def build_command(
    ffmpeg: str,
    path: str,
    start: float = 0.0,
    probe: Optional[Dict[str, Any]] = None,
    audio: Optional[int] = None,
) -> List[str]:
    """Команда перекодирования в fragmented MP4 на stdout.

    ``-ss`` стоит до ``-i``: ffmpeg пропускает начало файла, не декодируя
    его целиком, поэтому перемотка в кинозале срабатывает быстро.
    ``audio`` выбирает звуковую дорожку фильма (в MKV их несколько).
    """
    info = probe or {}
    copy_video = copy_video_safe(info)
    command: List[str] = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"]
    offset = max(0.0, float(start or 0.0))
    if offset > 0.05:
        command += ["-ss", "%.3f" % offset]
    command += ["-i", str(path)]
    command += ["-map", "0:v:0", "-map", audio_map_for(audio), "-sn", "-dn"]
    if copy_video:
        command += ["-c:v", "copy"]
    else:
        command += [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            # Ключевой кадр примерно раз в 2 секунды: первый фрагмент готов
            # сразу, а перемотка не ждёт десяти секунд.
            "-g",
            "48",
            "-keyint_min",
            "48",
            "-sc_threshold",
            "0",
        ]
    command += [
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-ar",
        "48000",
        "-b:a",
        "192k",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration",
        str(FRAGMENT_MICROSECONDS),
        "-avoid_negative_ts",
        "make_zero",
        "-flush_packets",
        "1",
        "-f",
        "mp4",
        "pipe:1",
    ]
    return command


def build_subtitle_command(ffmpeg: str, path: str, track: int = 0) -> List[str]:
    """Команда перевода текстовой дорожки субтитров в WebVTT на stdout."""
    try:
        index = int(track)
    except (TypeError, ValueError):
        index = 0
    if index < 0 or index >= MAX_TRACKS:
        index = 0
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-map",
        "0:s:%d" % index,
        "-f",
        "webvtt",
        "pipe:1",
    ]


def _subtitle_cache_get(key: str) -> Optional[bytes]:
    with _subtitle_cache_lock:
        entry = _subtitle_cache.get(key)
        if not entry:
            return None
        if time.time() - float(entry.get("cached") or 0.0) > SUBTITLE_CACHE_TTL:
            _subtitle_cache.pop(key, None)
            return None
        return bytes(entry.get("value") or b"")


def _subtitle_cache_put(key: str, value: bytes) -> None:
    with _subtitle_cache_lock:
        if len(_subtitle_cache) >= SUBTITLE_CACHE_LIMIT:
            oldest = sorted(
                _subtitle_cache.items(),
                key=lambda item: float(item[1].get("cached") or 0.0),
            )
            for old_key, _ in oldest[: max(1, SUBTITLE_CACHE_LIMIT // 4)]:
                _subtitle_cache.pop(old_key, None)
        _subtitle_cache[key] = {"cached": time.time(), "value": bytes(value)}


def extract_subtitles(
    path: str, track: int = 0, logger: Optional[Callable[[str], None]] = None
) -> Dict[str, Any]:
    """Текстовая дорожка субтитров в WebVTT: ``{"ok": True, "data": b"WEBVTT…"}``.

    Субтитры отдаются отдельным файлом, а не вжигаются в картинку: каждый
    зритель включает их себе сам, перемотка и копирование видео не зависят
    от субтитров, а процесс живёт доли секунды (в отличие от потока).
    """
    candidate = _safe_dir(path)
    result: Dict[str, Any] = {"ok": False, "data": b"", "error": ""}
    if candidate is None or not candidate.is_file():
        result["error"] = "Файл недоступен"
        return result
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        result["error"] = ffmpeg_hint()
        return result
    try:
        stat = candidate.stat()
    except OSError as exc:
        result["error"] = "Не удалось прочитать файл: %s" % exc
        return result
    try:
        index = int(track)
    except (TypeError, ValueError):
        index = 0
    if index < 0:
        index = 0
    key = "%s|s%d" % (_cache_key(candidate, stat.st_size, stat.st_mtime), index)
    cached = _subtitle_cache_get(key)
    if cached is not None:
        result["data"] = cached
        result["ok"] = True
        return result

    command = build_subtitle_command(ffmpeg, str(candidate), index)
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=SUBTITLE_TIMEOUT,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except subprocess.TimeoutExpired:
        result["error"] = "Субтитры не прочитались: файл не отвечает"
        return result
    except OSError as exc:
        result["error"] = "ffmpeg не запустился: %s" % exc
        return result
    data = bytes(completed.stdout or b"")[:SUBTITLE_MAX_BYTES]
    if completed.returncode != 0 or not data.strip():
        tail = (completed.stderr or b"").decode("utf-8", "replace").strip()
        tail = " | ".join(tail.splitlines()[-2:])
        if logger is not None:
            logger(
                "кинозал: субтитры «%s» (дорожка %d) не извлечены: %s"
                % (candidate.name, index, tail or completed.returncode)
            )
        result["error"] = "Субтитры этой дорожки не читаются: нужны текстовые (SRT/ASS)"
        return result
    _subtitle_cache_put(key, data)
    result["data"] = data
    result["ok"] = True
    return result


def _terminate_process(proc: subprocess.Popen, timeout: float = 2.0) -> int:
    """Гасит процесс: сначала мягко, потом ``kill``. Возвращает код выхода."""
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except (OSError, ValueError):
        pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, OSError):
            try:
                proc.kill()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, OSError):
                pass
    try:
        return int(proc.returncode if proc.returncode is not None else -1)
    except (TypeError, ValueError):
        return -1


class StreamHandle:
    """Один запущенный ffmpeg: процесс, вывод ошибок и параметры потока."""

    def __init__(
        self,
        sid: str,
        proc: subprocess.Popen,
        file_id: str,
        name: str,
        start: float,
        copy_video: bool,
        command: List[str],
        on_close: Optional[Callable[["StreamHandle"], None]] = None,
        audio: int = 0,
    ) -> None:
        self.sid = sid
        self.proc = proc
        self.file_id = file_id
        self.name = name
        self.start = float(start or 0.0)
        self.copy_video = bool(copy_video)
        try:
            self.audio = max(0, int(audio or 0))
        except (TypeError, ValueError):
            self.audio = 0
        self.command = list(command)
        self.started = time.time()
        self.bytes_sent = 0
        self._on_close = on_close
        self._lock = threading.Lock()
        self._closed = False
        self._stderr: List[str] = []
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, name="ffmpeg-stderr", daemon=True
        )
        self._stderr_thread.start()

    def _read_stderr(self) -> None:
        stream = self.proc.stderr
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                with self._lock:
                    self._stderr.append(line[:400])
                    if len(self._stderr) > STDERR_LINES:
                        del self._stderr[0 : len(self._stderr) - STDERR_LINES]
        except (OSError, ValueError):
            return
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def stderr_tail(self, limit: int = 3) -> str:
        with self._lock:
            lines = list(self._stderr)[-max(1, int(limit)) :]
        return " | ".join(lines)

    def close(self) -> int:
        """Завершает процесс ровно один раз и снимает его с учёта."""
        with self._lock:
            if self._closed:
                return int(self.proc.returncode or -1)
            self._closed = True
        code = _terminate_process(self.proc)
        self._stderr_thread.join(timeout=1.0)
        if self._on_close is not None:
            try:
                self._on_close(self)
            except Exception:  # noqa: BLE001 — учёт не должен ронять поток
                pass
        return code


class StreamManager:
    """Учёт процессов ffmpeg по ``sid`` клиента и их гарантированная остановка."""

    def __init__(
        self,
        logger: Optional[Callable[[str], None]] = None,
        max_streams: int = MAX_STREAMS,
    ) -> None:
        self._lock = threading.Lock()
        self._streams: Dict[int, StreamHandle] = {}
        self._logger = logger
        self._max_streams = max(1, int(max_streams))
        self._counter = 0

    def _log(self, message: str) -> None:
        if self._logger is not None:
            try:
                self._logger(message)
            except Exception:  # noqa: BLE001
                pass

    def count(self) -> int:
        with self._lock:
            return len(self._streams)

    def count_for(self, sid: str) -> int:
        key = str(sid or "")
        with self._lock:
            return sum(1 for handle in self._streams.values() if handle.sid == key)

    def all(self) -> List[StreamHandle]:
        with self._lock:
            return list(self._streams.values())

    def start(
        self,
        sid: str,
        ffmpeg: str,
        path: str,
        file_id: str = "",
        name: str = "",
        start: float = 0.0,
        probe: Optional[Dict[str, Any]] = None,
        audio: Optional[int] = None,
    ) -> StreamHandle:
        """Запускает ffmpeg и берёт процесс на учёт."""
        command = build_command(ffmpeg, path, start=start, probe=probe, audio=audio)
        if self.count() >= self._max_streams:
            self.stop_oldest()
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW,
                bufsize=0,
            )
        except OSError as exc:
            raise RuntimeError("ffmpeg не запустился: %s" % exc) from exc
        handle = StreamHandle(
            str(sid or ""),
            proc,
            file_id=str(file_id or ""),
            name=str(name or ""),
            start=float(start or 0.0),
            copy_video=copy_video_safe(probe or {}),
            command=command,
            on_close=self._forget,
            audio=int(audio or 0),
        )
        with self._lock:
            self._counter += 1
            self._streams[self._counter] = handle
        self._log(
            "кинозал: ffmpeg запущен (pid %s, sid %s, «%s», с %.1f с%s%s)"
            % (
                proc.pid,
                handle.sid or "—",
                handle.name or "файл",
                handle.start,
                ", копия видео" if handle.copy_video else ", перекодирование",
                (", звук %d" % handle.audio) if handle.audio else "",
            )
        )
        return handle

    def _forget(self, handle: StreamHandle) -> None:
        with self._lock:
            for key, current in list(self._streams.items()):
                if current is handle:
                    self._streams.pop(key, None)
        tail = handle.stderr_tail()
        code = int(handle.proc.returncode or 0)
        if code not in (0, -15, -9) and tail:
            self._log("кинозал: ffmpeg завершился с кодом %s: %s" % (code, tail))

    def stop(self, sid: str) -> int:
        """Останавливает потоки одного клиента (новый seek того же клиента)."""
        key = str(sid or "")
        if not key:
            return 0
        targets = [handle for handle in self.all() if handle.sid == key]
        for handle in targets:
            handle.close()
        return len(targets)

    def stop_others(self, sid: str) -> int:
        """Останавливает все потоки, кроме указанного клиента."""
        key = str(sid or "")
        targets = [handle for handle in self.all() if handle.sid != key]
        for handle in targets:
            handle.close()
        return len(targets)

    def stop_oldest(self) -> int:
        handles = sorted(self.all(), key=lambda item: item.started)
        if not handles:
            return 0
        handles[0].close()
        return 1

    def stop_all(self, reason: str = "") -> int:
        """Гасит все процессы: выход из кинозала, комнаты, остановка сервера."""
        targets = self.all()
        for handle in targets:
            handle.close()
        if targets:
            self._log(
                "кинозал: остановлено ffmpeg-потоков: %d%s"
                % (len(targets), (" (%s)" % reason) if reason else "")
            )
        return len(targets)

    def stats(self) -> List[Dict[str, Any]]:
        return [
            {
                "sid": handle.sid,
                "fileId": handle.file_id,
                "name": handle.name,
                "start": handle.start,
                "copyVideo": handle.copy_video,
                "audio": handle.audio,
                "bytes": handle.bytes_sent,
                "age": max(0.0, time.time() - handle.started),
            }
            for handle in self.all()
        ]


async def stream_chunks(handle: StreamHandle, chunk_size: int = CHUNK_SIZE) -> Any:
    """Асинхронно отдаёт stdout ffmpeg и всегда завершает процесс в ``finally``.

    ``finally`` срабатывает и при штатном конце файла, и когда браузер
    закрыл соединение (перемотка, уход из кинозала): процесс не остаётся
    висеть в системе.
    """
    loop = asyncio.get_running_loop()
    proc = handle.proc
    stdout = proc.stdout
    if stdout is None:
        handle.close()
        return
    try:
        while True:
            chunk = await loop.run_in_executor(None, stdout.read, chunk_size)
            if not chunk:
                break
            handle.bytes_sent += len(chunk)
            yield chunk
    finally:
        await loop.run_in_executor(None, handle.close)

