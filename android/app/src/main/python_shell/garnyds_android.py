"""Запуск локального сервера GarnyDS внутри APK (Chaquopy).

Оболочка Android вызывает :func:`start` из фонового потока: функция выставляет
переменные окружения (флаг Android, каталог данных и распакованную статику),
поднимает uvicorn в отдельном потоке и возвращает порт, на который нужно
открыть WebView. Пустой результат (0) означает ошибку — её текст отдаёт
:func:`last_error`.
"""

from __future__ import annotations

import os
import threading

# Один экземпляр сервера на процесс: повторный вызов start() только вернёт порт.
_lock = threading.Lock()
_state = {"port": 0, "error": ""}
# Первый свободный порт локального сервера; диапазон 8000–8019 проверяет main.py.
PREFERRED_PORT = 8000
PORT_ATTEMPTS = 20
# Сколько ждём, пока uvicorn начнёт принимать соединения (медленный телефон).
STARTUP_TIMEOUT = 30.0


def last_error() -> str:
    """Текст последней ошибки запуска (пустая строка, если всё хорошо)."""
    return _state["error"]


def port() -> int:
    """Порт работающего сервера или 0."""
    return _state["port"]


def start(data_dir: str, static_dir: str, preferred_port: int = PREFERRED_PORT) -> int:
    """Запускает сервер и возвращает порт либо 0 при ошибке.

    ``data_dir`` — внутренняя память приложения (журналы, настройки, загрузки),
    ``static_dir`` — распакованный оболочкой каталог с index.html/app.js.
    Переменные окружения выставляются до импорта main.py: он читает их на
    уровне модуля (IS_ANDROID, STATIC_DIR, каталог данных).
    """
    with _lock:
        if _state["port"]:
            return _state["port"]
        data_path = str(data_dir or "").strip()
        static_path = str(static_dir or "").strip()
        if not data_path or not static_path:
            _state["error"] = "не переданы каталоги данных и статики"
            return 0
        os.environ["GARNYDS_ANDROID"] = "1"
        os.environ["GARNYDS_DATA_DIR"] = data_path
        os.environ["GARNYDS_STATIC_DIR"] = static_path
        # На Android текущий каталог обычно только для чтения, а HOME указывает
        # на внутреннюю память приложения (её и используют временные файлы).
        os.environ.setdefault("HOME", data_path)
        os.environ.setdefault("TMPDIR", data_path)
        try:
            import main as app_main
        except Exception as exc:  # noqa: BLE001
            _state["error"] = "импорт main.py: %s" % (exc,)
            return 0
        try:
            chosen = app_main.find_free_port(int(preferred_port), PORT_ATTEMPTS)
        except Exception:  # noqa: BLE001
            chosen = int(preferred_port)

        def serve() -> None:
            try:
                # share_port=0: отдельный раздатчик файлов на телефоне не нужен,
                # ссылки на файлы идут через сервер комнаты.
                app_main.run_server_only(chosen)
            except Exception as exc:  # noqa: BLE001
                _state["error"] = "сервер остановлен: %s" % (exc,)

        thread = threading.Thread(target=serve, name="GarnyDS-Server", daemon=True)
        thread.start()
        if not app_main.wait_for_server(chosen, STARTUP_TIMEOUT):
            _state["error"] = "сервер не ответил на порту %s за %s с" % (
                chosen,
                int(STARTUP_TIMEOUT),
            )
            return 0
        _state["port"] = chosen
        return chosen
