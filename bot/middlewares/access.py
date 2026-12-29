"""Ограничение управления ботом по Telegram ID владельца."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

logger = logging.getLogger(__name__)


def _is_callback_event(event: object) -> bool:
    """Отличить CallbackQuery от Message (в том числе в тестовых двойниках)."""
    return hasattr(event, "data") and hasattr(event, "message") and not hasattr(event, "text")


class AccessMiddleware(BaseMiddleware):
    """Пропускает только владельца (``TELEGRAM_OWNER_ID``), остальных игнорирует."""

    def __init__(self, owner_id: int, logger_: logging.Logger | None = None):
        self.owner_id = int(owner_id)
        self._logger = logger_ or logger

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user") or getattr(event, "from_user", None)
        user_id = getattr(user, "id", None) if user is not None else None
        try:
            allowed = user_id is not None and int(user_id) == self.owner_id
        except (TypeError, ValueError):
            allowed = False
        if not allowed:
            self._logger.warning("Отклонена попытка доступа к боту от Telegram ID %s", user_id)
            answer = getattr(event, "answer", None)
            if callable(answer):
                try:
                    if _is_callback_event(event):
                        await answer("⛔ Доступ ограничен владельцем бота.", show_alert=True)
                    else:
                        await answer("⛔ Доступ к боту ограничен владельцем.")
                except Exception:  # pragma: no cover - сеть/Telegram недоступны
                    pass
            return None
        return await handler(event, data)
