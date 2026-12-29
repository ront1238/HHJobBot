"""Планировщик APScheduler: цикл каждые N минут, восстановление после перезапуска.

- job id фиксирован, ``replace_existing=True``;
- ``max_instances=1``, ``coalesce=True`` — защита от наложений;
- при старте учитывается ``last_cycle_at`` из БД: если цикл просрочен, он
  запускается вскоре после запуска (восстановление после перезапуска), иначе —
  в момент ``last_cycle_at + interval``;
- ручной запуск выполняется в отдельном daemon-потоке, а от одновременного
  выполнения защищает lock внутри ``SearchPipeline``.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from apscheduler.schedulers.background import BackgroundScheduler

from database.repository import Repository
from engine.settings_service import SettingsService
from utils.timeutil import now_local, parse_iso

logger = logging.getLogger(__name__)

JOB_ID = "hh_search_cycle"


class SchedulerService:
    def __init__(
        self,
        job_func: Callable[[], Any],
        repo: Repository,
        settings_service: SettingsService,
        *,
        timezone: str | None = "local",
        clock: Callable[[], datetime] = now_local,
        scheduler: Any | None = None,
        start_delay_seconds: float = 5.0,
        misfire_grace_time: int = 300,
        manual_job_func: Callable[[], Any] | None = None,
    ):
        self._job_func = job_func
        self._manual_job_func = manual_job_func
        self.repo = repo
        self.settings = settings_service
        self._clock = clock
        self.start_delay_seconds = max(0.0, float(start_delay_seconds))
        self.misfire_grace_time = misfire_grace_time
        if scheduler is not None:
            self._scheduler = scheduler
        elif timezone and timezone != "local":
            self._scheduler = BackgroundScheduler(timezone=timezone)
        else:
            self._scheduler = BackgroundScheduler()
        self._started = False
        self._lock = threading.Lock()

    @property
    def scheduler(self) -> Any:
        return self._scheduler

    @property
    def running(self) -> bool:
        return bool(self._started and getattr(self._scheduler, "running", False))

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            now = now.astimezone()
        return now

    def _interval_minutes(self) -> int:
        return max(1, int(self.settings.snapshot().search_interval_minutes))

    def compute_next_run(self, now: datetime | None = None) -> datetime:
        """Когда запускать следующий цикл с учётом последнего запуска из БД."""
        current = now or self._now()
        if current.tzinfo is None:
            current = current.astimezone()
        interval = timedelta(minutes=self._interval_minutes())
        delay = timedelta(seconds=self.start_delay_seconds)
        last = parse_iso(self.repo.get_setting("last_cycle_at"))
        if last is None:
            return current + delay
        if last.tzinfo is None:
            last = last.astimezone()
        candidate = last + interval
        if candidate <= current:
            return current + delay
        return candidate

    def _add_job(self, next_run: datetime) -> None:
        self._scheduler.add_job(
            self._job_func,
            trigger="interval",
            minutes=self._interval_minutes(),
            next_run_time=next_run,
            id=JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=self.misfire_grace_time,
        )

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            next_run = self.compute_next_run()
            self._add_job(next_run)
            self._scheduler.start()
            self._started = True
            logger.info(
                "Планировщик запущен: следующий цикл в %s (интервал %s мин.)",
                next_run.isoformat(timespec="seconds"),
                self._interval_minutes(),
            )

    def reschedule(self) -> datetime:
        """Пересчитать расписание после изменения интервала в настройках."""
        with self._lock:
            next_run = self.compute_next_run()
            if self._started:
                self._add_job(next_run)
            logger.info(
                "Расписание обновлено: интервал %s мин., следующий цикл %s",
                self._interval_minutes(),
                next_run.isoformat(timespec="seconds"),
            )
            return next_run

    def trigger_now(self) -> bool:
        """Запустить цикл немедленно в фоновом потоке (ручной запуск не блокируется паузой)."""
        thread = threading.Thread(
            target=self._run_job_safely, kwargs={"manual": True}, name="hh-jobbot-manual-cycle", daemon=True
        )
        thread.start()
        return True

    def _run_job_safely(self, manual: bool = False) -> None:
        try:
            func = self._manual_job_func if (manual and self._manual_job_func is not None) else self._job_func
            func()
        except Exception:  # pragma: no cover - pipeline сам обрабатывает ошибки
            logger.exception("Необработанная ошибка фонового задания поиска")

    def next_run_time(self) -> datetime | None:
        if not self._started:
            return None
        job = self._scheduler.get_job(JOB_ID)
        if job is None:
            return None
        return getattr(job, "next_run_time", None)

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            if not self._started:
                return
            try:
                self._scheduler.shutdown(wait=wait)
            finally:
                self._started = False
