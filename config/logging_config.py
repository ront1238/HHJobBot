"""Настройка логирования с редактированием секретов."""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable

# Шаблоны секретов: токены Telegram, Bearer-токены, значения переменных окружения.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(HH_ACCESS_TOKEN|HH_REFRESH_TOKEN|HH_CLIENT_SECRET|TELEGRAM_BOT_TOKEN|"
            r"TELEGRAM_PROXY|HH_TOKEN_EXPIRES_AT|access_token|refresh_token|client_secret|"
            r"password|token|proxy)"
            r"(\s*[=:]\s*)(['\"]?)([^\s'\",;]+)"
        ),
        r"\1\2***",
    ),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{25,}\b"), "***TELEGRAM_TOKEN***"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)(\S+)"), r"\1***"),
    (re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{16,})"), r"\1***"),
    # URL прокси с логином/паролем: http://user:pass@host:port и socks-варианты.
    (
        re.compile(
            r"(?i)\b(?:https?|socks[45]?)://[^\s/@:'\"]+(?::[^\s/@'\"]*)?@[^\s/:@'\"]+(?::\d+)?"
        ),
        "***PROXY***",
    ),
)


def sanitize_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Удалить из текста известные секреты и токеноподобные строки."""
    result = text
    # Сначала заменяем более длинные значения (host:port раньше host, полный URL раньше частей).
    ordered = sorted({str(s) for s in secrets if s and len(str(s)) >= 2}, key=len, reverse=True)
    for secret in ordered:
        result = result.replace(secret, "***")
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


class RedactingFormatter(logging.Formatter):
    """Форматтер, который очищает итоговую строку (включая traceback) от секретов."""

    def __init__(self, fmt: str, datefmt: str | None = None, secrets: Iterable[str] = ()):
        super().__init__(fmt, datefmt)
        self._secrets = tuple(secrets)

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return sanitize_text(formatted, self._secrets)


def setup_logging(
    level: str = "INFO",
    logs_dir: Path | None = None,
    secrets: Iterable[str] = (),
    logger_name: str | None = None,
) -> logging.Logger:
    """Настроить файловый и консольный обработчики.

    Возвращает корневой логгер (или логгер с указанным именем). Повторный вызов
    пересоздаёт обработчики, чтобы избежать дублирования строк.
    """
    numeric_level = getattr(logging, str(level).upper(), logging.INFO)
    secrets_tuple = tuple(s for s in secrets if s)
    formatter = RedactingFormatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        secrets=secrets_tuple,
    )

    target_logger = logging.getLogger(logger_name) if logger_name else logging.getLogger()
    target_logger.setLevel(numeric_level)
    for handler in list(target_logger.handlers):
        target_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover - защита при закрытии
            pass

    console_handler = logging.StreamHandler(stream=sys.stdout)
    console_handler.setLevel(numeric_level)
    console_handler.setFormatter(formatter)
    target_logger.addHandler(console_handler)

    if logs_dir is not None:
        logs_dir = Path(logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            logs_dir / "bot.log",
            maxBytes=2_000_000,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        target_logger.addHandler(file_handler)

    # Сторонние библиотеки не должны засорять лог отладочными деталями HTTP-запросов.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    return target_logger
