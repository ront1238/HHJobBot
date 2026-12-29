"""Уведомления: Telegram (из потока планировщика) и консоль (для --run-once)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.formatting import (
    esc,
    format_cycle_summary,
    format_vacancy_card,
    plain_text,
    truncate,
)
from bot.keyboards.main import notification_vacancy_kb
from database.models import Application, CycleStats, Evaluation, Vacancy
from engine.settings_service import SettingsSnapshot

logger = logging.getLogger(__name__)


def _summary_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="menu:stats"),
                InlineKeyboardButton(text="⚙️ Автоматизация", callback_data="menu:automation"),
            ]
        ]
    )


class TelegramNotifier:
    """Отправляет уведомления владельцу в Telegram.

    Методы вызываются из потока планировщика (``BackgroundScheduler``), поэтому
    отправка выполняется через ``asyncio.run_coroutine_threadsafe`` в event loop
    aiogram. Токены и содержимое переписки не логируются.
    """

    def __init__(self, bot: Any, owner_id: int, loop: asyncio.AbstractEventLoop):
        self.bot = bot
        self.owner_id = int(owner_id)
        self.loop = loop

    async def _send(
        self, text: str, reply_markup: Any | None = None
    ) -> None:
        await self.bot.send_message(
            chat_id=self.owner_id,
            text=truncate(text, 4000),
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )

    def _dispatch(self, text: str, reply_markup: Any | None = None) -> None:
        coroutine = self._send(text, reply_markup)
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is self.loop:
            self.loop.create_task(coroutine)
            return
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        future.result(timeout=30)

    def notify_vacancy(
        self, vacancy: Vacancy, evaluation: Evaluation, application: Application | None
    ) -> None:
        text = format_vacancy_card(vacancy, evaluation, application, short=False, show_letter=False)
        keyboard = notification_vacancy_kb(vacancy)
        self._dispatch(text, keyboard)

    def notify_summary(self, stats: CycleStats, settings: SettingsSnapshot) -> None:
        text = format_cycle_summary(stats, settings)
        self._dispatch(text, _summary_kb())

    def notify_error(self, message: str) -> None:
        self._dispatch(f"⚠️ <b>Ошибка HH Job Bot</b>\n{esc(message)}")


class ConsoleNotifier:
    """Печатает уведомления в консоль (используется при ``--run-once``)."""

    def notify_vacancy(
        self, vacancy: Vacancy, evaluation: Evaluation, application: Application | None
    ) -> None:
        print("\n" + plain_text(format_vacancy_card(vacancy, evaluation, application)))

    def notify_summary(self, stats: CycleStats, settings: SettingsSnapshot) -> None:
        print("\n" + plain_text(format_cycle_summary(stats, settings)))

    def notify_error(self, message: str) -> None:
        print(f"\n[ОШИБКА] {message}")
