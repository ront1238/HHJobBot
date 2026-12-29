"""Контекст приложения, разделяемый обработчиками Telegram и планировщиком."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from config.settings import EnvConfig
from database.repository import Repository
from engine.application_manager import ApplicationManager
from engine.pipeline import SearchPipeline
from engine.scheduler import SchedulerService
from engine.settings_service import SettingsService
from hh.oauth import HHOAuthManager
from utils.timeutil import now_local


@dataclass
class AppContext:
    env: EnvConfig
    repo: Repository
    settings: SettingsService
    oauth: HHOAuthManager
    application_manager: ApplicationManager
    pipeline: SearchPipeline
    scheduler: SchedulerService
    notifier: Any
    clock: Callable[[], datetime] = now_local
    rss_client: Any = None
    details_client: Any = None
    sender: Any = None
    extras: dict[str, Any] = field(default_factory=dict)

    def last_cycle_info(self) -> dict[str, str]:
        keys = (
            "last_cycle_at",
            "last_cycle_status",
            "last_cycle_trigger",
            "last_cycle_duration_seconds",
            "last_cycle_error",
            "last_cycle_new_vacancies",
            "last_cycle_evaluated",
            "last_cycle_suitable",
            "last_cycle_needs_review",
            "last_cycle_not_suitable",
            "last_cycle_prepared",
            "last_cycle_sent",
            "last_cycle_skipped_reason",
        )
        return {key: self.repo.get_setting(key, "") or "" for key in keys}

    def close(self) -> None:
        """Остановить планировщик и закрыть HTTP-сессии."""
        try:
            self.scheduler.shutdown(wait=False)
        except Exception:
            pass
        for obj in (self.oauth, self.rss_client, self.details_client, self.sender):
            close = getattr(obj, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
