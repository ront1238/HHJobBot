"""Тесты CLI main.py (без сети и без Telegram)."""

import pytest

import main
from config.settings import EnvConfig


def _make_env(tmp_path, **overrides):
    defaults = dict(
        telegram_bot_token="",
        telegram_owner_id=None,
        database_path=tmp_path / "cli.db",
        logs_dir=tmp_path / "logs",
        env_path=tmp_path / ".env",
        hh_user_agent="HHJobBot/1.0 (test)",
    )
    defaults.update(overrides)
    return EnvConfig(**defaults)


def _patch_env(monkeypatch, env):
    monkeypatch.setattr(main, "get_env_config", lambda: env)


def test_cli_init_db_creates_database_and_queries(tmp_path, monkeypatch, capsys):
    env = _make_env(tmp_path)
    _patch_env(monkeypatch, env)
    code = main.main(["--init-db"])
    out = capsys.readouterr().out
    assert code == 0
    assert "База данных готова" in out
    assert "Направлений поиска: 10" in out
    assert env.database_path.exists()

    code2 = main.main(["--init-db"])
    assert code2 == 0
    out2 = capsys.readouterr().out
    assert "Направлений поиска: 10" in out2


def test_cli_check_does_not_print_secrets(tmp_path, monkeypatch, capsys):
    env = _make_env(
        tmp_path,
        telegram_bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
        telegram_owner_id=123,
        hh_client_id="client-id",
        hh_client_secret="very-secret-client-value",
        hh_redirect_uri="https://example.test/oauth",
        hh_access_token="access-token-secret-123",
        hh_refresh_token="refresh-token-secret-456",
    )
    _patch_env(monkeypatch, env)
    code = main.main(["--check"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Проверка конфигурации" in captured.out
    for secret in (
        "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
        "very-secret-client-value",
        "access-token-secret-123",
        "refresh-token-secret-456",
    ):
        assert secret not in captured.out
        assert secret not in captured.err
    assert "Реальный режим возможен" in captured.out


def test_cli_without_telegram_config_returns_config_error(tmp_path, monkeypatch, capsys):
    _patch_env(monkeypatch, _make_env(tmp_path))
    code = main.main([])
    captured = capsys.readouterr()
    assert code == 2
    assert "Ошибка конфигурации" in captured.err
    assert "TELEGRAM_BOT_TOKEN" in captured.err


def test_cli_oauth_url_requires_configuration(tmp_path, monkeypatch, capsys):
    _patch_env(monkeypatch, _make_env(tmp_path))
    code = main.main(["--oauth-url"])
    out = capsys.readouterr().out
    assert code == 1
    assert "OAuth HeadHunter не настроен" in out


def test_cli_oauth_url_prints_url_without_secret(tmp_path, monkeypatch, capsys):
    env = _make_env(
        tmp_path,
        hh_client_id="client-id-123",
        hh_client_secret="super-secret-value",
        hh_redirect_uri="https://example.test/oauth",
    )
    _patch_env(monkeypatch, env)
    code = main.main(["--oauth-url"])
    out = capsys.readouterr().out
    assert code == 0
    assert "https://hh.ru/oauth/authorize?" in out
    assert "client_id=client-id-123" in out
    assert "super-secret-value" not in out
    assert "--oauth-exchange" in out


def test_build_parser_flags():
    parser = main.build_parser()
    args = parser.parse_args(["--run-once", "--check"])
    assert args.run_once is True and args.check is True
    assert args.oauth_exchange is None
