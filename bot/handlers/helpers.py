"""Вспомогательные функции обработчиков Telegram."""

from __future__ import annotations

import logging

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest

logger = logging.getLogger(__name__)


async def show_callback(callback, text: str, reply_markup=None) -> None:
    """Обновить сообщение, к которому привязана inline-кнопка."""
    message = getattr(callback, "message", None)
    if message is not None:
        try:
            await message.edit_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
        except Exception:
            logger.exception("Не удалось отредактировать сообщение, отправляю новое")
        try:
            await message.answer(
                text=text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
        except Exception:
            logger.exception("Не удалось отправить новое сообщение через callback.message")
    bot = getattr(callback, "bot", None)
    user = getattr(callback, "from_user", None)
    chat_id = getattr(user, "id", None) if user is not None else None
    if bot is not None and chat_id is not None:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("Не удалось отправить сообщение через callback.bot")


async def answer_alert(callback, text: str, show_alert: bool = True) -> None:
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except Exception:
        logger.warning("Не удалось ответить на callback: %s", text)
