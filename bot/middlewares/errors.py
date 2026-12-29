"""Централизованная обработка ошибок обработчиков Telegram."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

logger = logging.getLogger(__name__)


class ErrorsMiddleware(BaseMiddleware):
    """Ловит исключения обработчиков, пишет их в лог и сообщает владельцу."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        try:
            return await handler(event, data)
        except Exception as exc:
            logger.exception("Ошибка при обработке обновления Telegram")
            app = data.get("app")
            if app is not None:
                try:
                    app.repo.add_log(
                        "ERROR",
                        "telegram_handler_error",
                        f"Ошибка обработчика Telegram: {type(exc).__name__}: {exc}",
                    )
                except Exception:  # pragma: no cover
                    pass
            answer = getattr(event, "answer", None)
            if callable(answer):
                try:
                    is_callback = (
                        hasattr(event, "data")
                        and hasattr(event, "message")
                        and not hasattr(event, "text")
                    )
                    if is_callback:
                        await answer("⚠️ Произошла ошибка. Подробности в разделе «Логи».",
                                     show_alert=True)
                    else:
                        await answer("⚠️ Произошла ошибка. Попробуйте ещё раз или откройте /logs.")
                except Exception:  # pragma: no cover
                    pass
            return None
