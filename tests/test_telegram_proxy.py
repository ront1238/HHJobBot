"""Тесты поддержки HTTP-прокси для Telegram Bot API (TELEGRAM_PROXY)."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import TCPConnector
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError

import main as main_module
from bot import app as bot_app
from bot.app import BotConnectionError, create_bot, create_bot_session
from config.logging_config import sanitize_text, setup_logging
from config.settings import (
    ConfigError,
    EnvConfig,
    collect_env_secrets,
    get_env_config,
    telegram_proxy_secrets,
    validate_telegram_proxy,
)

PROXY = "http://username:password@45.130.124.121:8000"
TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"


def _env(tmp_path, **overrides) -> EnvConfig:
    defaults = dict(
        telegram_bot_token=TOKEN,
        telegram_owner_id=1001,
        telegram_proxy=PROXY,
        database_path=tmp_path / "proxy.db",
        logs_dir=tmp_path / "logs",
        env_path=tmp_path / ".env",
    )
    defaults.update(overrides)
    return EnvConfig(**defaults)


def _close_bot(bot) -> None:
    asyncio.run(bot.session.close())


# --------------------------------------------------------------- config loading
def test_get_env_config_reads_telegram_proxy_from_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_OWNER_ID=1001\nTELEGRAM_PROXY={PROXY}\n",
        encoding="utf-8",
    )
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID", "TELEGRAM_PROXY"):
        monkeypatch.delenv(key, raising=False)
    env = get_env_config(env_file)
    assert env.telegram_proxy == PROXY
    assert env.telegram_ready is True


def test_get_env_config_empty_proxy_means_direct_connection(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("TELEGRAM_PROXY=\n", encoding="utf-8")
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    env = get_env_config(env_file)
    assert env.telegram_proxy == ""
    env.require_telegram()
    assert create_bot_session(env.telegram_proxy) is None


# ------------------------------------------------------------- proxy validation
@pytest.mark.parametrize(
    "value, expected",
    [
        (PROXY, PROXY),
        ("  http://username:password@45.130.124.121:8000  ", PROXY),
        ("http://proxy.example.com:8080", "http://proxy.example.com:8080"),
        ("http://proxy.example.com:8080/", "http://proxy.example.com:8080"),
        ("https://user:p%40ss@proxy.example.com:3128", "https://user:p%40ss@proxy.example.com:3128"),
        ("HTTP://user:pass@10.0.0.1:8000", "http://user:pass@10.0.0.1:8000"),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_validate_telegram_proxy_accepts_valid_values(value, expected):
    assert validate_telegram_proxy(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "ftp://secretuser:secretpass@10.20.30.40:21",
        "socks5://secretuser:secretpass@10.20.30.40:1080",
        "http://10.20.30.40",  # нет порта
        "http://10.20.30.40:99999",  # порт вне диапазона
        "http://10.20.30.40:abc",  # нечисловой порт
        "http://secretuser:secretpass@:8000",  # нет хоста
        "http://secretuser:secretpass@10.20.30.40:8000/path",  # путь
        "http://secretuser:secretpass@10.20.30.40:8000?x=1",  # query
        "http://secretuser:secretpass@10.20.30.40:8000#frag",  # fragment
        "http://secretuser:secret pass@10.20.30.40:8000",  # пробел
        "10.20.30.40:8000",  # без схемы
        "secretuser:secretpass@10.20.30.40:8000",
    ],
)
def test_validate_telegram_proxy_rejects_invalid_without_leaking_value(value):
    with pytest.raises(ConfigError) as exc_info:
        validate_telegram_proxy(value)
    message = str(exc_info.value)
    for secret in ("secretuser", "secretpass", "10.20.30.40"):
        assert secret not in message
    assert "TELEGRAM_PROXY" in message


def test_require_telegram_validates_proxy(tmp_path):
    bad = _env(tmp_path, telegram_proxy="ftp://secretuser:secretpass@10.20.30.40:8000")
    with pytest.raises(ConfigError) as exc_info:
        bad.require_telegram()
    message = str(exc_info.value)
    assert "TELEGRAM_PROXY" in message
    for secret in ("secretuser", "secretpass", "10.20.30.40"):
        assert secret not in message

    _env(tmp_path).require_telegram()  # корректный прокси не вызывает ошибок


# ------------------------------------------------------------------ create_bot
def test_create_bot_without_proxy_uses_direct_session(tmp_path):
    env = _env(tmp_path, telegram_proxy="")
    bot = create_bot(env)
    try:
        assert isinstance(bot.session, AiohttpSession)
        assert bot.session._proxy is None
        assert bot.session._connector_type is TCPConnector
        assert bot.session._connector_init.get("proxy_type") is None
    finally:
        _close_bot(bot)


def test_create_bot_passes_proxy_to_aiogram_aiohttp_session(tmp_path):
    env = _env(tmp_path)
    bot = create_bot(env)
    try:
        session = bot.session
        assert isinstance(session, AiohttpSession)
        assert session._proxy == PROXY
        init = session._connector_init
        assert init["host"] == "45.130.124.121"
        assert init["port"] == 8000
        assert init["username"] == "username"
        assert init["password"] == "password"
        assert str(init["proxy_type"]).lower().endswith("http.3") or "HTTP" in str(init["proxy_type"])
    finally:
        _close_bot(bot)


def test_create_bot_invalid_proxy_raises_safe_config_error(tmp_path):
    env = _env(tmp_path, telegram_proxy="ftp://secretuser:secretpass@10.20.30.40:8000")
    with pytest.raises(ConfigError) as exc_info:
        create_bot(env)
    message = str(exc_info.value)
    for secret in ("secretuser", "secretpass", "10.20.30.40"):
        assert secret not in message


def test_create_bot_session_wraps_initialization_error_without_leaking_proxy(tmp_path, monkeypatch, caplog):
    class BrokenSession:
        def __init__(self, proxy=None):
            raise RuntimeError(f"cannot init {proxy}")

    monkeypatch.setattr(bot_app, "AiohttpSession", BrokenSession)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ConfigError) as exc_info:
            create_bot_session(PROXY)
    message = str(exc_info.value)
    assert "aiohttp-socks" in message
    for secret in ("username", "password", "45.130.124.121", PROXY):
        assert secret not in message
        assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


# ------------------------------------------------------------- log redaction
def test_proxy_secrets_are_collected_and_redacted(tmp_path):
    secrets = telegram_proxy_secrets(PROXY)
    for expected in (PROXY, "45.130.124.121", "45.130.124.121:8000", "username", "password"):
        assert expected in secrets
    env = _env(tmp_path)
    env_secrets = collect_env_secrets(env)
    for expected in (TOKEN, PROXY, "username", "password", "45.130.124.121"):
        assert expected in env_secrets

    text = (
        f"proxy={PROXY}; host 45.130.124.121:8000; cannot connect to host 45.130.124.121; "
        "login username and password password"
    )
    cleaned = sanitize_text(text, env_secrets)
    for secret in ("45.130.124.121", "username", "password", PROXY):
        assert secret not in cleaned
    assert "***" in cleaned


def test_proxy_urls_are_redacted_by_pattern_without_secret_list():
    text = "failed via http://otheruser:otherpass@10.0.0.1:3128 and socks5://u:p@10.0.0.2:1080"
    cleaned = sanitize_text(text)
    for secret in ("otheruser", "otherpass", "10.0.0.1", "3128", "socks5://u:p@10.0.0.2", "10.0.0.2"):
        assert secret not in cleaned
    assert cleaned.count("***PROXY***") == 2
    assert sanitize_text("TELEGRAM_PROXY=http://u:p@10.0.0.3:8000") == "TELEGRAM_PROXY=***"


def test_setup_logging_file_has_no_proxy_data(tmp_path):
    env = _env(tmp_path)
    logger = setup_logging(
        "INFO", tmp_path / "logs", secrets=collect_env_secrets(env), logger_name="proxy_logging_test"
    )
    logger.info(
        "Подключение через %s; host=%s; user=%s; pass=%s; TELEGRAM_PROXY=%s",
        PROXY,
        "45.130.124.121:8000",
        "username",
        "password",
        PROXY,
    )
    for handler in logger.handlers:
        handler.flush()
    content = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")
    for secret in ("45.130.124.121", "username", "password", PROXY, "8000"):
        assert secret not in content
    assert "***" in content


# ------------------------------------------------------- connection errors
class FakeBot:
    def __init__(self, fail_on_commands: bool = False, exc: Exception | None = None):
        self.fail_on_commands = fail_on_commands
        self.exc = exc
        self.set_my_commands = AsyncMock(side_effect=self._maybe_fail)
        self.send_message = AsyncMock(return_value=None)
        self.session = SimpleNamespace(close=AsyncMock())

    async def _maybe_fail(self, *args, **kwargs):
        if self.fail_on_commands:
            raise self.exc or RuntimeError("network")
        return None


class FakeApp:
    def __init__(self, env):
        self.env = env
        self.closed = False
        self.settings = SimpleNamespace(snapshot=lambda: SimpleNamespace(automation_mode="test"))

    def close(self):
        self.closed = True


class FakeDispatcher:
    def __init__(self):
        self.start_polling = AsyncMock(return_value=None)
        self.resolve_used_update_types = lambda: ["message", "callback_query"]


def _network_error(message: str) -> TelegramNetworkError:
    return TelegramNetworkError(method=SimpleNamespace(__api_method__="setMyCommands"), message=message)


def test_run_bot_proxy_connection_error_is_safe(tmp_path, monkeypatch):
    env = _env(tmp_path)
    fake_bot = FakeBot(
        fail_on_commands=True,
        exc=_network_error(f"Proxy connection failed to 45.130.124.121:8000 for username:password"),
    )
    fake_app = FakeApp(env)
    fake_dispatcher = FakeDispatcher()
    monkeypatch.setattr(bot_app, "create_bot", lambda e: fake_bot)
    monkeypatch.setattr(bot_app, "build_app_context", lambda *a, **k: fake_app)
    monkeypatch.setattr(bot_app, "create_dispatcher", lambda a: fake_dispatcher)

    with pytest.raises(BotConnectionError) as exc_info:
        asyncio.run(bot_app.run_bot(env))

    message = str(exc_info.value)
    assert "TELEGRAM_PROXY" in message
    assert "прокси" in message.lower()
    assert exc_info.value.__cause__ is None
    for secret in ("username", "password", "45.130.124.121", "8000", PROXY, TOKEN):
        assert secret not in message
    assert fake_app.closed is True
    fake_bot.session.close.assert_awaited_once()
    fake_dispatcher.start_polling.assert_not_awaited()

    log_content = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")
    for secret in ("username", "password", "45.130.124.121", "8000", PROXY, TOKEN):
        assert secret not in log_content
    assert "Ошибка подключения к Telegram Bot API" in log_content


def test_run_bot_direct_connection_error_message(tmp_path, monkeypatch):
    env = _env(tmp_path, telegram_proxy="")
    fake_bot = FakeBot(
        fail_on_commands=True,
        exc=_network_error("Cannot connect to host api.telegram.org:443"),
    )
    fake_app = FakeApp(env)
    fake_dispatcher = FakeDispatcher()
    monkeypatch.setattr(bot_app, "create_bot", lambda e: fake_bot)
    monkeypatch.setattr(bot_app, "build_app_context", lambda *a, **k: fake_app)
    monkeypatch.setattr(bot_app, "create_dispatcher", lambda a: fake_dispatcher)

    with pytest.raises(BotConnectionError) as exc_info:
        asyncio.run(bot_app.run_bot(env))
    message = str(exc_info.value)
    assert "прокси" not in message.lower()
    assert "интернет" in message
    assert fake_app.closed is True
    fake_bot.session.close.assert_awaited_once()


def test_run_bot_success_path_starts_polling_and_closes_resources(tmp_path, monkeypatch):
    env = _env(tmp_path)
    fake_bot = FakeBot(fail_on_commands=False)
    fake_app = FakeApp(env)
    fake_dispatcher = FakeDispatcher()
    monkeypatch.setattr(bot_app, "create_bot", lambda e: fake_bot)
    monkeypatch.setattr(bot_app, "build_app_context", lambda *a, **k: fake_app)
    monkeypatch.setattr(bot_app, "create_dispatcher", lambda a: fake_dispatcher)

    asyncio.run(bot_app.run_bot(env))

    fake_bot.set_my_commands.assert_awaited_once()
    fake_bot.send_message.assert_awaited_once()
    fake_dispatcher.start_polling.assert_awaited_once()
    assert fake_app.closed is True
    fake_bot.session.close.assert_awaited_once()

    log_content = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")
    assert "Telegram-прокси: включён" in log_content
    for secret in ("username", "password", "45.130.124.121", PROXY, TOKEN):
        assert secret not in log_content


def test_run_bot_send_startup_message_failure_still_polls(tmp_path, monkeypatch):
    env = _env(tmp_path)
    fake_bot = FakeBot(fail_on_commands=False)
    fake_bot.send_message = AsyncMock(side_effect=RuntimeError("chat not found"))
    fake_app = FakeApp(env)
    fake_dispatcher = FakeDispatcher()
    monkeypatch.setattr(bot_app, "create_bot", lambda e: fake_bot)
    monkeypatch.setattr(bot_app, "build_app_context", lambda *a, **k: fake_app)
    monkeypatch.setattr(bot_app, "create_dispatcher", lambda a: fake_dispatcher)

    asyncio.run(bot_app.run_bot(env))
    fake_dispatcher.start_polling.assert_awaited_once()
    assert fake_app.closed is True


def test_run_bot_polling_network_error_converted(tmp_path, monkeypatch):
    env = _env(tmp_path)
    fake_bot = FakeBot(fail_on_commands=False)
    fake_app = FakeApp(env)
    fake_dispatcher = FakeDispatcher()
    fake_dispatcher.start_polling = AsyncMock(
        side_effect=_network_error("proxy 45.130.124.121:8000 unreachable")
    )
    monkeypatch.setattr(bot_app, "create_bot", lambda e: fake_bot)
    monkeypatch.setattr(bot_app, "build_app_context", lambda *a, **k: fake_app)
    monkeypatch.setattr(bot_app, "create_dispatcher", lambda a: fake_dispatcher)

    with pytest.raises(BotConnectionError) as exc_info:
        asyncio.run(bot_app.run_bot(env))
    for secret in ("username", "password", "45.130.124.121", "8000"):
        assert secret not in str(exc_info.value)
    assert fake_app.closed is True


# ------------------------------------------------------------------- CLI/main
def test_main_returns_connection_error_code_without_leaking_proxy(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path)
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)

    async def failing_run_bot(e):
        raise BotConnectionError(bot_app._telegram_connection_error_message(e))

    monkeypatch.setattr(main_module, "run_bot", failing_run_bot)
    code = main_module.main([])
    captured = capsys.readouterr()
    assert code == 3
    assert "Ошибка подключения" in captured.err
    assert "TELEGRAM_PROXY" in captured.err
    for secret in ("username", "password", "45.130.124.121", "8000", PROXY, TOKEN):
        assert secret not in captured.err
        assert secret not in captured.out


def test_main_check_reports_proxy_status_without_proxy_value(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path)
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)
    code = main_module.main(["--check"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Telegram-прокси (TELEGRAM_PROXY): ✅ задан (HTTP-прокси, формат корректен)" in out
    for secret in ("username", "password", "45.130.124.121", "8000", PROXY):
        assert secret not in out

    empty_env = _env(tmp_path, telegram_proxy="")
    monkeypatch.setattr(main_module, "get_env_config", lambda: empty_env)
    code2 = main_module.main(["--check"])
    out2 = capsys.readouterr().out
    assert code2 == 0
    assert "Telegram-прокси (TELEGRAM_PROXY): — не задан (прямое подключение)" in out2


def test_main_check_and_start_report_invalid_proxy_without_leaking(tmp_path, monkeypatch, capsys):
    bad_proxy = "ftp://secretuser:secretpass@10.20.30.40:21"
    env = _env(tmp_path, telegram_proxy=bad_proxy)
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)

    code = main_module.main(["--check"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Telegram-прокси (TELEGRAM_PROXY): ❌" in captured.out
    for secret in ("secretuser", "secretpass", "10.20.30.40"):
        assert secret not in captured.out

    code2 = main_module.main([])
    captured2 = capsys.readouterr()
    assert code2 == 2
    assert "Ошибка конфигурации" in captured2.err
    assert "TELEGRAM_PROXY" in captured2.err
    for secret in ("secretuser", "secretpass", "10.20.30.40"):
        assert secret not in captured2.err
