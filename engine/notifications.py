"""Интерфейс уведомлений (Telegram, консоль, тестовые заглушки-накопители)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from database.models import Application, CycleStats, Evaluation, Vacancy
from engine.settings_service import SettingsSnapshot


@runtime_checkable
class Notifier(Protocol):
    def notify_vacancy(
        self, vacancy: Vacancy, evaluation: Evaluation, application: Application | None
    ) -> None: ...

    def notify_summary(self, stats: CycleStats, settings: SettingsSnapshot) -> None: ...

    def notify_error(self, message: str) -> None: ...


class NullNotifier:
    """Уведомления отключены (например, при запуске без Telegram)."""

    def notify_vacancy(self, vacancy: Vacancy, evaluation: Evaluation, application: Application | None) -> None:
        return None

    def notify_summary(self, stats: CycleStats, settings: SettingsSnapshot) -> None:
        return None

    def notify_error(self, message: str) -> None:
        return None


class CollectingNotifier:
    """Накопитель уведомлений для тестов и диагностики."""

    def __init__(self) -> None:
        self.vacancies: list[tuple[Vacancy, Evaluation, Application | None]] = []
        self.summaries: list[tuple[CycleStats, SettingsSnapshot]] = []
        self.errors: list[str] = []
        self.fail_on_send: bool = False

    def notify_vacancy(self, vacancy: Vacancy, evaluation: Evaluation, application: Application | None) -> None:
        if self.fail_on_send:
            raise RuntimeError("notifier failure")
        self.vacancies.append((vacancy, evaluation, application))

    def notify_summary(self, stats: CycleStats, settings: SettingsSnapshot) -> None:
        if self.fail_on_send:
            raise RuntimeError("notifier failure")
        self.summaries.append((stats, settings))

    def notify_error(self, message: str) -> None:
        if self.fail_on_send:
            raise RuntimeError("notifier failure")
        self.errors.append(message)

    def as_dict(self) -> dict[str, Any]:
        return {
            "vacancies": [
                {"hh_id": v.hh_id, "score": e.score, "decision": e.decision}
                for v, e, _ in self.vacancies
            ],
            "summaries": [s.as_summary_dict() for s, _ in self.summaries],
            "errors": list(self.errors),
        }
