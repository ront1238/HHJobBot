"""Настройки окружения и безопасное обновление ``.env``."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = BASE_DIR / ".env"
LOGS_DIR = BASE_DIR / "logs"
DATABASE_DIR = BASE_DIR / "database"
DEFAULT_DATABASE_PATH = DATABASE_DIR / "hh_job_bot.db"

DEFAULT_USER_AGENT = "HHJobBot/1.0 (personal job search bot)"
DEFAULT_SCHEDULER_TIMEZONE = "local"

TOKEN_ENV_KEYS = ("HH_ACCESS_TOKEN", "HH_REFRESH_TOKEN", "HH_TOKEN_EXPIRES_AT")
PROXY_SCHEMES = ("http", "https")


class ConfigError(RuntimeError):
    """Ошибка конфигурации."""


def validate_telegram_proxy(value: str | None) -> str | None:
    """Проверить и нормализовать ``TELEGRAM_PROXY``.

    Пустое значение означает работу без прокси (``None``). Поддерживается
    HTTP-прокси формата ``http://[username:password@]host:port`` (также ``https``).
    Текст ошибки никогда не содержит сам адрес прокси, логин или пароль.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if any(ch.isspace() for ch in text):
        raise ConfigError(
            "Некорректный TELEGRAM_PROXY: пробелы не допускаются. "
            "Ожидается формат http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ."
        )
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        raise ConfigError(
            "Некорректный TELEGRAM_PROXY: неверный адрес или порт. "
            "Ожидается формат http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ."
        ) from None
    scheme = (parsed.scheme or "").lower()
    if scheme not in PROXY_SCHEMES:
        raise ConfigError(
            "Некорректный TELEGRAM_PROXY: поддерживается только HTTP-прокси "
            "(http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ)."
        )
    host = parsed.hostname
    if not host or port is None or not (1 <= port <= 65535):
        raise ConfigError(
            "Некорректный TELEGRAM_PROXY: укажите хост и порт "
            "(http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ)."
        )
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ConfigError(
            "Некорректный TELEGRAM_PROXY: путь, query и fragment не допускаются. "
            "Ожидается формат http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ."
        )
    return urlunsplit((scheme, parsed.netloc, "", "", ""))


def telegram_proxy_secrets(proxy: str | None) -> tuple[str, ...]:
    """Вернуть значения прокси, которые нельзя показывать в логах.

    Включает полный URL, netloc, хост, ``host:port``, логин и пароль
    (в исходном и URL-декодированном виде), чтобы редактор логов скрывал их
    даже в сообщениях сетевых ошибок.
    """
    text = (proxy or "").strip()
    if not text:
        return ()
    secrets: list[str] = [text]
    try:
        parsed = urlsplit(text)
    except ValueError:
        return tuple(secrets)
    host = parsed.hostname
    port = parsed.port
    if host:
        secrets.append(host)
    if host and port:
        secrets.append(f"{host}:{port}")
    if parsed.netloc:
        secrets.append(parsed.netloc)
    for part in (parsed.username, parsed.password):
        if part:
            secrets.append(part)
            decoded = unquote(part)
            if decoded != part:
                secrets.append(decoded)
    # Убираем пустые и дубликаты, сохраняя порядок.
    return tuple(dict.fromkeys(secret for secret in secrets if secret))


@dataclass(frozen=True)
class EnvConfig:
    telegram_bot_token: str = ""
    telegram_owner_id: int | None = None
    telegram_proxy: str = ""
    database_path: Path = DEFAULT_DATABASE_PATH
    logs_dir: Path = LOGS_DIR
    log_level: str = "INFO"
    hh_user_agent: str = DEFAULT_USER_AGENT
    hh_client_id: str = ""
    hh_client_secret: str = ""
    hh_redirect_uri: str = ""
    hh_access_token: str = ""
    hh_refresh_token: str = ""
    hh_token_expires_at: float = 0.0
    hh_resume_id: str = ""
    scheduler_timezone: str = DEFAULT_SCHEDULER_TIMEZONE
    request_timeout: float = 30.0
    hh_request_delay_seconds: float = 1.0
    env_path: Path = DEFAULT_ENV_PATH

    @property
    def telegram_ready(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_owner_id)

    def require_telegram(self) -> None:
        if not self.telegram_bot_token:
            raise ConfigError(
                "Не задан TELEGRAM_BOT_TOKEN. Скопируйте .env.example в .env и заполните токен бота."
            )
        if not self.telegram_owner_id:
            raise ConfigError(
                "Не задан TELEGRAM_OWNER_ID (числовой Telegram ID владельца). "
                "Управление ботом ограничено владельцем."
            )
        # Проверяем формат прокси до запуска (пустое значение допустимо).
        validate_telegram_proxy(self.telegram_proxy)

    @property
    def oauth_configured(self) -> bool:
        return bool(self.hh_client_id and self.hh_client_secret and self.hh_redirect_uri)


def collect_env_secrets(env: EnvConfig) -> tuple[str, ...]:
    """Все секреты окружения для редактора логов (включая данные прокси)."""
    values: list[str] = [
        env.telegram_bot_token,
        env.hh_client_secret,
        env.hh_access_token,
        env.hh_refresh_token,
        *telegram_proxy_secrets(env.telegram_proxy),
    ]
    return tuple(dict.fromkeys(value for value in values if value))


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip().replace(",", "."))
    except ValueError:
        return default


def _parse_path(value: str | None, default: Path) -> Path:
    if not value or not value.strip():
        return default
    path = Path(value.strip())
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def load_env(env_path: Path | None = None) -> None:
    """Загрузить переменные из ``.env`` (не перезаписывая уже заданные)."""
    path = Path(env_path) if env_path else DEFAULT_ENV_PATH
    if path.exists():
        load_dotenv(path, override=False)


def get_env_config(env_path: Path | None = None) -> EnvConfig:
    """Прочитать конфигурацию окружения. Токены никогда не логируются."""
    path = Path(env_path) if env_path else DEFAULT_ENV_PATH
    load_env(path)
    return EnvConfig(
        telegram_bot_token=(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip(),
        telegram_owner_id=_parse_int(os.getenv("TELEGRAM_OWNER_ID")),
        telegram_proxy=(os.getenv("TELEGRAM_PROXY") or "").strip(),
        database_path=_parse_path(os.getenv("DATABASE_PATH"), DEFAULT_DATABASE_PATH),
        logs_dir=_parse_path(os.getenv("LOGS_DIR"), LOGS_DIR),
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        hh_user_agent=(os.getenv("HH_USER_AGENT") or DEFAULT_USER_AGENT).strip(),
        hh_client_id=(os.getenv("HH_CLIENT_ID") or "").strip(),
        hh_client_secret=(os.getenv("HH_CLIENT_SECRET") or "").strip(),
        hh_redirect_uri=(os.getenv("HH_REDIRECT_URI") or "").strip(),
        hh_access_token=(os.getenv("HH_ACCESS_TOKEN") or "").strip(),
        hh_refresh_token=(os.getenv("HH_REFRESH_TOKEN") or "").strip(),
        hh_token_expires_at=_parse_float(os.getenv("HH_TOKEN_EXPIRES_AT"), 0.0),
        hh_resume_id=(os.getenv("HH_RESUME_ID") or "").strip(),
        scheduler_timezone=(os.getenv("SCHEDULER_TIMEZONE") or DEFAULT_SCHEDULER_TIMEZONE).strip(),
        request_timeout=_parse_float(os.getenv("REQUEST_TIMEOUT"), 30.0),
        hh_request_delay_seconds=_parse_float(os.getenv("HH_REQUEST_DELAY_SECONDS"), 1.0),
        env_path=path,
    )


def _format_env_value(value: str) -> str:
    text = str(value)
    if text == "":
        return ""
    if any(ch in text for ch in (" ", "\t", "\n", "#", '"')):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return text


def update_env_file(updates: dict[str, str], env_path: Path | None = None) -> Path:
    """Атомарно обновить значения в ``.env``, сохранив остальные строки.

    Используется для сохранения OAuth-токенов. Значения не логируются.
    """
    path = Path(env_path) if env_path else DEFAULT_ENV_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={_format_env_value(remaining.pop(key))}")
                continue
        new_lines.append(line)
    for key, value in remaining.items():
        new_lines.append(f"{key}={_format_env_value(value)}")

    content = "\n".join(new_lines).rstrip("\n") + "\n"
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    return path
