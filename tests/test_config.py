"""Тесты конфигурации окружения, обновления .env и редактирования секретов в логах."""

import logging

import pytest

from config.logging_config import RedactingFormatter, sanitize_text, setup_logging
from config.settings import (
    ConfigError,
    EnvConfig,
    get_env_config,
    update_env_file,
)


def test_env_config_reads_defaults(tmp_path, monkeypatch):
    for key in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID", "TELEGRAM_PROXY", "DATABASE_PATH", "LOGS_DIR", "LOG_LEVEL",
        "HH_USER_AGENT", "HH_CLIENT_ID", "HH_CLIENT_SECRET", "HH_REDIRECT_URI",
        "HH_ACCESS_TOKEN", "HH_REFRESH_TOKEN", "HH_TOKEN_EXPIRES_AT", "HH_RESUME_ID",
        "SCHEDULER_TIMEZONE", "REQUEST_TIMEOUT", "HH_REQUEST_DELAY_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    env = get_env_config(env_file)
    assert env.telegram_bot_token == ""
    assert env.telegram_owner_id is None
    assert env.telegram_proxy == ""
    assert env.telegram_ready is False
    assert env.log_level == "INFO"
    assert env.request_timeout == 30.0
    with pytest.raises(ConfigError):
        env.require_telegram()


def test_env_config_reads_values(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "TELEGRAM_BOT_TOKEN=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
                "TELEGRAM_OWNER_ID=123456789",
                "TELEGRAM_PROXY=http://username:password@45.130.124.121:8000",
                "HH_CLIENT_ID=cid",
                "HH_CLIENT_SECRET=csecret",
                "HH_REDIRECT_URI=https://example.test/oauth",
                "HH_ACCESS_TOKEN=access-token-123456",
                "HH_REFRESH_TOKEN=refresh-token-123456",
                "HH_TOKEN_EXPIRES_AT=1798000000.0",
                "HH_RESUME_ID=resume-abc",
                "REQUEST_TIMEOUT=12.5",
                "LOG_LEVEL=debug",
            ]
        ),
        encoding="utf-8",
    )
    for key in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID", "TELEGRAM_PROXY", "HH_CLIENT_ID", "HH_CLIENT_SECRET",
        "HH_REDIRECT_URI", "HH_ACCESS_TOKEN", "HH_REFRESH_TOKEN", "HH_TOKEN_EXPIRES_AT",
        "HH_RESUME_ID", "REQUEST_TIMEOUT", "LOG_LEVEL",
    ):
        monkeypatch.delenv(key, raising=False)
    env = get_env_config(env_file)
    assert env.telegram_ready is True
    assert env.telegram_owner_id == 123456789
    assert env.telegram_proxy == "http://username:password@45.130.124.121:8000"
    assert env.oauth_configured is True
    assert env.hh_access_token == "access-token-123456"
    assert env.hh_token_expires_at == 1798000000.0
    assert env.hh_resume_id == "resume-abc"
    assert env.request_timeout == 12.5
    assert env.log_level == "DEBUG"
    env.require_telegram()  # не бросает исключение


def test_update_env_file_preserves_comments_and_appends_new_keys(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Комментарий\nTELEGRAM_OWNER_ID=42\nHH_ACCESS_TOKEN=old\nOTHER=value\n",
        encoding="utf-8",
    )
    update_env_file(
        {
            "HH_ACCESS_TOKEN": "new-access-token",
            "HH_REFRESH_TOKEN": "new refresh token",
            "HH_TOKEN_EXPIRES_AT": "1798000000",
        },
        env_file,
    )
    content = env_file.read_text(encoding="utf-8")
    assert "# Комментарий" in content
    assert "TELEGRAM_OWNER_ID=42" in content
    assert "OTHER=value" in content
    assert "HH_ACCESS_TOKEN=new-access-token" in content
    assert 'HH_REFRESH_TOKEN="new refresh token"' in content
    assert "HH_TOKEN_EXPIRES_AT=1798000000" in content
    # Значение с пробелом читается python-dotenv корректно.
    from dotenv import dotenv_values

    values = dotenv_values(env_file)
    assert values["HH_REFRESH_TOKEN"] == "new refresh token"
    assert values["HH_ACCESS_TOKEN"] == "new-access-token"


def test_update_env_file_creates_missing_file(tmp_path):
    env_file = tmp_path / "nested" / ".env"
    update_env_file({"HH_ACCESS_TOKEN": "token-1"}, env_file)
    assert env_file.read_text(encoding="utf-8") == "HH_ACCESS_TOKEN=token-1\n"


def test_sanitize_text_redacts_tokens():
    bot_token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"
    access_token = "access-token-secret-123456"
    client_secret = "client-secret-value-789"
    text = (
        f"bot={bot_token}; HH_ACCESS_TOKEN={access_token}; Authorization: Bearer {access_token}; "
        f"HH_CLIENT_SECRET={client_secret}; HH_REFRESH_TOKEN=refresh-secret-1"
    )
    cleaned = sanitize_text(text)
    for secret in (bot_token, access_token, client_secret, "refresh-secret-1"):
        assert secret not in cleaned
    assert "***" in cleaned

    # Явно переданные секреты без шаблона тоже вырезаются.
    custom = sanitize_text("value is super-hidden-value here", ["super-hidden-value"])
    assert "super-hidden-value" not in custom
    assert "***" in custom


def test_redacting_formatter_hides_secrets_in_traceback():
    formatter = RedactingFormatter("%(levelname)s %(message)s", secrets=["my-secret-token-123"])
    try:
        raise RuntimeError("failure with my-secret-token-123 inside")
    except RuntimeError:
        import sys

        exc_info = sys.exc_info()
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1, "token=%s", ("my-secret-token-123",), exc_info
    )
    formatted = formatter.format(record)
    assert "my-secret-token-123" not in formatted
    assert "***" in formatted


def test_setup_logging_writes_file_without_tokens(tmp_path):
    bot_token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"
    secret = "hh-secret-token-abcdef-123456"
    logger = setup_logging("INFO", tmp_path, secrets=[bot_token, secret], logger_name="hhjobbot_test_logger")
    logger.info("Старт с токеном %s и секретом %s", bot_token, secret)
    for handler in logger.handlers:
        handler.flush()
    log_file = tmp_path / "bot.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "Старт с токеном" in content
    assert bot_token not in content
    assert secret not in content
    assert "***" in content
