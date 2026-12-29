"""Точка входа HH Job Bot.

Команды:
    python main.py                     — запуск Telegram-бота и планировщика
    python main.py --run-once          — один цикл поиска без Telegram (консольный вывод)
    python main.py --init-db           — создать/обновить базу и значения по умолчанию
    python main.py --oauth-url         — получить ссылку авторизации HeadHunter (OAuth)
    python main.py --oauth-exchange КОД — обменять код на токены и сохранить в .env
    python main.py --check             — проверить конфигурацию без вывода секретов
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Sequence

from bot.app import BotConnectionError, build_app_context, run_bot
from bot.notifier import ConsoleNotifier
from config.defaults import DEFAULT_SEARCH_DIRECTIONS, DEFAULT_SETTINGS
from config.logging_config import setup_logging
from config.settings import (
    ConfigError,
    EnvConfig,
    collect_env_secrets,
    get_env_config,
    validate_telegram_proxy,
)
from database.db import Database
from database.repository import Repository
from engine.settings_service import SettingsService
from hh.oauth import HHOAuthManager, OAuthError


def _secrets(env: EnvConfig) -> tuple[str, ...]:
    return collect_env_secrets(env)


def _init_db(env: EnvConfig) -> int:
    database = Database(env.database_path)
    database.initialize()
    repo = Repository(database)
    repo.ensure_default_settings(DEFAULT_SETTINGS)
    repo.seed_search_queries(DEFAULT_SEARCH_DIRECTIONS)
    print(f"База данных готова: {env.database_path}")
    print(f"Направлений поиска: {len(repo.list_search_queries())}, вакансий в базе: {repo.count_vacancies()}")
    return 0


def _oauth_manager(env: EnvConfig) -> HHOAuthManager:
    return HHOAuthManager(
        client_id=env.hh_client_id,
        client_secret=env.hh_client_secret,
        redirect_uri=env.hh_redirect_uri,
        access_token=env.hh_access_token,
        refresh_token=env.hh_refresh_token,
        expires_at=env.hh_token_expires_at,
        env_path=env.env_path,
        user_agent=env.hh_user_agent,
        timeout=env.request_timeout,
    )


def _oauth_url(env: EnvConfig) -> int:
    manager = _oauth_manager(env)
    try:
        url = manager.build_authorize_url()
    except OAuthError as exc:
        print(f"Ошибка OAuth: {exc}")
        return 1
    finally:
        manager.close()
    print("Откройте ссылку в браузере и войдите в аккаунт HeadHunter:")
    print(url)
    print("\nПосле входа скопируйте параметр code из адресной строки и выполните:")
    print("  python main.py --oauth-exchange ВАШ_КОД")
    return 0


def _oauth_exchange(env: EnvConfig, code: str) -> int:
    manager = _oauth_manager(env)
    try:
        pair = manager.exchange_code(code)
    except OAuthError as exc:
        print(f"Ошибка OAuth: {exc}")
        return 1
    finally:
        manager.close()
    days = pair.expires_in / 86400 if pair.expires_in else 0
    print(f"OAuth-токены HeadHunter сохранены в {env.env_path}.")
    print(f"Срок действия access_token: примерно {days:.1f} дн. (refresh_token сохранён для автообновления).")
    print("Перезапустите бота, если он уже запущен, чтобы он подхватил новые токены.")
    return 0


def _run_once(env: EnvConfig) -> int:
    notifier = ConsoleNotifier()
    context = build_app_context(env, notifier, start_scheduler=False)
    try:
        stats = context.pipeline.run("manual")
        print("\nИтог цикла:", context.pipeline.summary_line(stats))
        if stats.errors:
            print("Ошибки:")
            for error in stats.errors:
                print(" -", error)
        return 0 if stats.status != "error" else 1
    finally:
        context.close()


def _check(env: EnvConfig) -> int:
    print("=== Проверка конфигурации HH Job Bot ===")
    print(f"Папка проекта: {Path(__file__).resolve().parent}")
    print(f"База данных: {env.database_path} (существует: {env.database_path.exists()})")
    print(f"Telegram-бот: токен {'✅ задан' if env.telegram_bot_token else '❌ не задан'}, "
          f"владелец {'✅ ' + str(env.telegram_owner_id) if env.telegram_owner_id else '❌ не задан'}")
    try:
        validate_telegram_proxy(env.telegram_proxy)
        proxy_status = (
            "✅ задан (HTTP-прокси, формат корректен)"
            if env.telegram_proxy
            else "— не задан (прямое подключение)"
        )
    except ConfigError as exc:
        proxy_status = f"❌ {exc}"
    print(f"Telegram-прокси (TELEGRAM_PROXY): {proxy_status}")
    print(f"OAuth HH: приложение {'✅ настроено' if env.oauth_configured else '❌ не настроено'}, "
          f"access-токен {'✅ есть' if env.hh_access_token else '❌ нет'}, "
          f"refresh-токен {'✅ есть' if env.hh_refresh_token else '❌ нет'}")
    print(f"ID резюме в .env: {'✅ задан' if env.hh_resume_id else '— не задан'}")
    print(f"User-Agent HH: {env.hh_user_agent}")

    database = Database(env.database_path)
    database.initialize()
    repo = Repository(database)
    repo.ensure_default_settings(DEFAULT_SETTINGS)
    repo.seed_search_queries(DEFAULT_SEARCH_DIRECTIONS)
    snap = SettingsService(repo).snapshot()
    oauth_ready = env.oauth_configured and bool(env.hh_access_token or env.hh_refresh_token)
    resume_ready = bool(snap.hh_resume_id or env.hh_resume_id)
    print(
        f"Настройки: режим={snap.automation_mode}, подтверждение={snap.live_mode_confirmed}, "
        f"пауза={snap.search_paused}, минимум={snap.min_salary} {snap.currency}, "
        f"интервал={snap.search_interval_minutes} мин., лимит={snap.daily_application_limit}/сутки"
    )
    print(f"Реальный режим возможен: {'✅ да' if (oauth_ready and resume_ready) else '❌ нет (нужны OAuth-токен и ID резюме)'}")
    print(f"Направлений поиска: {len(repo.list_search_queries())}, вакансий: {repo.count_vacancies()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HH Job Bot — поиск вакансий HeadHunter и подготовка откликов")
    parser.add_argument("--run-once", action="store_true", help="выполнить один цикл поиска и выйти (без Telegram)")
    parser.add_argument("--init-db", action="store_true", help="инициализировать базу данных и настройки")
    parser.add_argument("--oauth-url", action="store_true", help="вывести ссылку OAuth-авторизации HeadHunter")
    parser.add_argument("--oauth-exchange", metavar="CODE", help="обменять код авторизации на токены")
    parser.add_argument("--check", action="store_true", help="проверить конфигурацию (без вывода секретов)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env = get_env_config()
    setup_logging(env.log_level, env.logs_dir, secrets=_secrets(env))

    try:
        if args.init_db:
            return _init_db(env)
        if args.oauth_url:
            return _oauth_url(env)
        if args.oauth_exchange:
            return _oauth_exchange(env, args.oauth_exchange)
        if args.check:
            return _check(env)
        if args.run_once:
            return _run_once(env)
        env.require_telegram()
        asyncio.run(run_bot(env))
        return 0
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    except BotConnectionError as exc:
        print(f"Ошибка подключения: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("Остановлено пользователем.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
