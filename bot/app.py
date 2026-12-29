"""Сборка приложения: сервисы, Telegram-бот, диспетчер и polling."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from bot.context import AppContext
from bot.handlers import common as common_handlers
from bot.handlers import settings as settings_handlers
from bot.handlers import vacancies as vacancies_handlers
from bot.middlewares.access import AccessMiddleware
from bot.middlewares.errors import ErrorsMiddleware
from bot.middlewares.inject import InjectMiddleware
from bot.notifier import TelegramNotifier
from config.defaults import DEFAULT_SEARCH_DIRECTIONS, DEFAULT_SETTINGS
from config.logging_config import setup_logging
from config.settings import (
    ConfigError,
    EnvConfig,
    collect_env_secrets,
    validate_telegram_proxy,
)
from database.db import Database
from database.repository import Repository
from engine.application_manager import ApplicationManager
from engine.cover_letter import CoverLetterGenerator
from engine.evaluator import VacancyEvaluator
from engine.pipeline import SearchPipeline
from engine.scheduler import SchedulerService
from engine.settings_service import SettingsService
from hh.applications import OfficialHHApplicationSender
from hh.oauth import HHOAuthManager
from hh.rss_search import HHRSSClient
from hh.vacancy_details import HHVacancyDetailsClient
from utils.timeutil import now_local

logger = logging.getLogger(__name__)


class BotConnectionError(RuntimeError):
    """Не удалось подключиться к Telegram Bot API (в том числе через прокси).

    Текст ошибки безопасен для вывода: не содержит адрес прокси, логин, пароль
    или токен бота.
    """


def _telegram_connection_error_message(env: EnvConfig) -> str:
    if env.telegram_proxy:
        return (
            "Не удалось подключиться к Telegram Bot API через прокси (TELEGRAM_PROXY). "
            "Проверьте доступность прокси, логин, пароль и подключение к интернету."
        )
    return (
        "Не удалось подключиться к Telegram Bot API. "
        "Проверьте подключение к интернету и токен бота."
    )


def create_bot_session(proxy: str | None) -> AiohttpSession | None:
    """Создать aiohttp-сессию aiogram, передав в неё HTTP-прокси (если задан).

    При пустом ``proxy`` возвращает ``None`` — aiogram создаст обычную сессию
    без прокси. Адрес прокси и его учётные данные не логируются.
    """
    normalized = validate_telegram_proxy(proxy)
    if not normalized:
        return None
    try:
        return AiohttpSession(proxy=normalized)
    except Exception as exc:
        # Не выводим ни значение прокси, ни исходное исключение (может содержать URL).
        logger.error(
            "Не удалось инициализировать HTTP-сессию Telegram с прокси (%s)",
            type(exc).__name__,
        )
        raise ConfigError(
            "Не удалось инициализировать TELEGRAM_PROXY для Telegram Bot API. "
            "Проверьте формат http://ЛОГИН:ПАРОЛЬ@ХОСТ:ПОРТ и установите зависимости: "
            "pip install -r requirements.txt (нужен пакет aiohttp-socks)."
        ) from None


def build_app_context(
    env: EnvConfig,
    notifier: Any,
    *,
    start_scheduler: bool = False,
    sender: Any | None = None,
    rss_client: Any | None = None,
    details_client: Any | None = None,
    scheduler: Any | None = None,
    clock: Callable[..., Any] = now_local,
) -> AppContext:
    """Инициализировать БД, сервисы, пайплайн и планировщик."""
    database = Database(env.database_path)
    database.initialize()
    repo = Repository(database)
    repo.ensure_default_settings(DEFAULT_SETTINGS)
    repo.seed_search_queries(DEFAULT_SEARCH_DIRECTIONS)

    if env.hh_resume_id and not repo.get_setting("hh_resume_id"):
        repo.set_setting("hh_resume_id", env.hh_resume_id)
    if (
        env.hh_request_delay_seconds != 1.0
        and repo.get_setting("request_delay_seconds") in (None, "1.0")
    ):
        repo.set_setting("request_delay_seconds", str(env.hh_request_delay_seconds))

    settings_service = SettingsService(repo)
    snapshot = settings_service.snapshot()

    oauth = HHOAuthManager(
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
    if sender is None and oauth.token_ready:
        sender = OfficialHHApplicationSender(
            token_provider=oauth.get_access_token,
            user_agent=env.hh_user_agent,
            timeout=env.request_timeout,
        )

    application_manager = ApplicationManager(
        repo,
        settings_service,
        sender=sender,
        oauth=oauth,
        clock=clock,
    )
    effective_rss = rss_client or HHRSSClient(
        env.hh_user_agent,
        timeout=env.request_timeout,
        delay_seconds=snapshot.request_delay_seconds,
    )
    effective_details = details_client or HHVacancyDetailsClient(
        env.hh_user_agent,
        timeout=env.request_timeout,
        delay_seconds=snapshot.request_delay_seconds,
    )
    pipeline = SearchPipeline(
        repo,
        settings_service,
        effective_rss,
        effective_details,
        evaluator=VacancyEvaluator(),
        cover_letter=CoverLetterGenerator(settings_service),
        application_manager=application_manager,
        notifier=notifier,
        clock=clock,
    )
    scheduler_service = scheduler or SchedulerService(
        pipeline.run,
        repo,
        settings_service,
        timezone=env.scheduler_timezone,
        clock=clock,
        manual_job_func=lambda: pipeline.run("manual"),
    )
    context = AppContext(
        env=env,
        repo=repo,
        settings=settings_service,
        oauth=oauth,
        application_manager=application_manager,
        pipeline=pipeline,
        scheduler=scheduler_service,
        notifier=notifier,
        clock=clock,
        rss_client=effective_rss,
        details_client=effective_details,
        sender=sender,
    )
    if start_scheduler:
        scheduler_service.start()
    return context


def create_bot(env: EnvConfig) -> Bot:
    session = create_bot_session(env.telegram_proxy)
    return Bot(
        token=env.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(app: AppContext) -> Dispatcher:
    if app.env.telegram_owner_id is None:
        raise ValueError("TELEGRAM_OWNER_ID не задан — управление ботом невозможно ограничить владельцем.")
    dispatcher = Dispatcher(storage=MemoryStorage())
    for observer in (dispatcher.message, dispatcher.callback_query):
        observer.outer_middleware(ErrorsMiddleware())
        observer.outer_middleware(AccessMiddleware(app.env.telegram_owner_id))
        observer.outer_middleware(InjectMiddleware(app))
    dispatcher.include_routers(
        common_handlers.router,
        vacancies_handlers.router,
        settings_handlers.router,
    )
    return dispatcher


async def set_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Запуск и главное меню"),
            BotCommand(command="status", description="Состояние бота"),
            BotCommand(command="stats", description="Статистика"),
            BotCommand(command="vacancies", description="Последние подходящие вакансии"),
            BotCommand(command="settings", description="Настройки"),
            BotCommand(command="pause", description="Приостановить поиск"),
            BotCommand(command="resume", description="Возобновить поиск"),
            BotCommand(command="logs", description="Логи и ошибки"),
            BotCommand(command="cancel", description="Отменить ввод"),
            BotCommand(command="help", description="Справка"),
        ]
    )


async def run_bot(env: EnvConfig) -> None:
    """Запустить Telegram-бота и планировщик (блокирующая функция до остановки)."""
    env.require_telegram()
    setup_logging(
        env.log_level,
        env.logs_dir,
        secrets=collect_env_secrets(env),
    )
    loop = asyncio.get_running_loop()
    bot = create_bot(env)
    app: AppContext | None = None
    logger.info(
        "HH Job Bot запускается (Telegram-прокси: %s)",
        "включён" if env.telegram_proxy else "не используется",
    )
    try:
        notifier = TelegramNotifier(bot, env.telegram_owner_id, loop)
        app = build_app_context(env, notifier, start_scheduler=True)
        dispatcher = create_dispatcher(app)
        logger.info("Режим отправки откликов: %s", app.settings.snapshot().automation_mode)
        try:
            await set_bot_commands(bot)
            try:
                await bot.send_message(
                    chat_id=env.telegram_owner_id,
                    text=(
                        "🤖 <b>HH Job Bot запущен.</b>\n"
                        "Откройте /start для управления. По умолчанию активен тестовый режим: "
                        "отклики готовятся, но не отправляются."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except TelegramNetworkError:
                raise
            except Exception as exc:
                logger.warning(
                    "Не удалось отправить стартовое сообщение владельцу (%s). "
                    "Убедитесь, что вы нажали /start в боте.",
                    type(exc).__name__,
                )
            await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
        except TelegramNetworkError as exc:
            # Исходное исключение может содержать адрес прокси — не логируем и не прицепляем его.
            logger.error("Ошибка подключения к Telegram Bot API (%s)", type(exc).__name__)
            raise BotConnectionError(_telegram_connection_error_message(env)) from None
    finally:
        if app is not None:
            app.close()
        try:
            await bot.session.close()
        except Exception:
            pass
        logger.info("HH Job Bot остановлен")
