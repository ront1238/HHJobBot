"""Менеджер откликов: подготовка, дневной лимит, защита от повторов, отправка.

Безопасность:
- в тестовом режиме отклики только готовятся и сохраняются в БД;
- реальная отправка возможна только при ``automation_mode='live'`` И
  ``live_mode_confirmed='true'``, наличии OAuth-токена и ID резюме;
- один отклик на одну вакансию (UNIQUE по vacancy_id + проверка статуса);
- дневной лимит считается по подтверждённым отправкам (``status='sent'``);
- успехом считается только ответ HH ``201 Created``; ``303`` (прямой отклик)
  переводит заявку в ``manual_required``, ошибки — в ``failed``;
- при 401 выполняется одна попытка обновления токена по refresh_token.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from database.models import (
    DECISION_LABELS,
    Application,
    ApplicationStatus,
    AutomationMode,
    Decision,
    Evaluation,
    Vacancy,
)
from database.repository import Repository
from engine.settings_service import SettingsService, SettingsSnapshot
from hh.applications import SendResult
from utils.timeutil import now_iso, now_local, today_str

logger = logging.getLogger(__name__)

MAX_SEND_ATTEMPTS = 2


class ApplicationError(RuntimeError):
    """Базовая ошибка работы с откликом."""


class ApplicationSafetyError(ApplicationError):
    """Отправка запрещена настройками безопасности (тестовый режим и т.п.)."""


class ApplicationReadinessError(ApplicationError):
    """Не готовы OAuth-токен, отправитель или ID резюме."""


class ApplicationLimitError(ApplicationError):
    """Исчерпан дневной лимит откликов."""


@dataclass
class SendBatchResult:
    sent: int = 0
    failed: int = 0
    manual_required: int = 0
    skipped: int = 0
    processed: int = 0
    daily_limit_reached: bool = False
    error: str | None = None
    applications: list[Application] = field(default_factory=list)


class ApplicationManager:
    def __init__(
        self,
        repo: Repository,
        settings_service: SettingsService,
        *,
        sender: Any | None = None,
        oauth: Any | None = None,
        clock: Callable[[], datetime] = now_local,
    ):
        self.repo = repo
        self.settings = settings_service
        self.sender = sender
        self.oauth = oauth
        self._clock = clock

    # ------------------------------------------------------------- readiness
    def _now(self) -> str:
        return now_iso(self._clock())

    def _today(self) -> str:
        return today_str(self._clock())

    def _oauth_flags(self) -> tuple[bool, bool, bool, bool]:
        oauth = self.oauth
        if oauth is None:
            return False, False, False, False
        configured = bool(getattr(oauth, "configured", False))
        has_access = bool(getattr(oauth, "has_access_token", False))
        has_refresh = bool(getattr(oauth, "has_refresh_token", False))
        token_ready = bool(
            getattr(oauth, "token_ready", has_access or (has_refresh and configured))
        )
        return configured, has_access, has_refresh, token_ready

    def readiness(self) -> dict[str, Any]:
        snap = self.settings.snapshot()
        configured, has_access, has_refresh, token_ready = self._oauth_flags()
        sender_ready = self.sender is not None
        resume_id = snap.hh_resume_id
        ready_for_live = bool(sender_ready and token_ready and resume_id)
        return {
            "mode": snap.automation_mode,
            "live_confirmed": snap.live_mode_confirmed,
            "is_live_active": snap.is_live_active,
            "sender_ready": sender_ready,
            "oauth_configured": configured,
            "has_access_token": has_access,
            "has_refresh_token": has_refresh,
            "token_ready": token_ready,
            "resume_id_set": bool(resume_id),
            "resume_id": resume_id,
            "ready_for_live": ready_for_live,
        }

    # -------------------------------------------------------------- preparing
    def prepare_application(
        self,
        vacancy: Vacancy,
        evaluation: Evaluation,
        cover_letter: str,
        *,
        snapshot: SettingsSnapshot | None = None,
    ) -> tuple[Application, bool]:
        """Сохранить подготовленный отклик (идемпотентно)."""
        if vacancy.id is None:
            raise ApplicationError("Вакансия не сохранена в БД")
        snap = snapshot or self.settings.snapshot()
        mode = snap.automation_mode
        application, created = self.repo.create_prepared_application(
            vacancy.id,
            vacancy.hh_id,
            cover_letter,
            mode=mode,
            resume_id=snap.hh_resume_id or None,
        )
        if created:
            mode_note = (
                "тестовый режим — отклик не отправлен"
                if mode == AutomationMode.TEST.value
                else "реальный режим — отклик будет отправлен после проверки лимитов"
            )
            self.repo.add_log(
                "INFO",
                "application_prepared",
                f"Подготовлен отклик: {vacancy.title} — {vacancy.employer or 'работодатель не указан'} ({mode_note})",
                vacancy_hh_id=vacancy.hh_id,
                details={
                    "application_id": application.id,
                    "mode": mode,
                    "cover_letter_length": len(cover_letter),
                },
            )
        return application, created

    # ---------------------------------------------------------------- sending
    def _log_limit_reached(self, sent_today: int, limit: int) -> None:
        self.repo.add_log(
            "WARNING",
            "daily_limit_reached",
            f"Дневной лимит откликов исчерпан: {sent_today}/{limit} за {self._today()}",
            details={"sent_today": sent_today, "limit": limit},
        )

    def _attempt_send(
        self,
        application: Application,
        vacancy: Vacancy,
        snap: SettingsSnapshot,
        resume_id: str,
    ) -> tuple[Application | None, str]:
        assert application.id is not None
        result: SendResult
        try:
            result = self.sender.send(vacancy.hh_id, resume_id, application.cover_letter)
        except Exception as exc:  # pragma: no cover - защита от неожиданных ошибок отправителя
            logger.exception("Unexpected sender error for vacancy %s", vacancy.hh_id)
            result = SendResult(
                outcome="error",
                error_code="sender_exception",
                error_message=f"{type(exc).__name__}: {exc}"[:500],
                retryable=False,
            )

        if result.status_code == 401 and self.oauth is not None and getattr(
            self.oauth, "has_refresh_token", False
        ):
            # Одна попытка обновить токен и повторить запрос.
            try:
                self.oauth.refresh()
                result = self.sender.send(vacancy.hh_id, resume_id, application.cover_letter)
            except Exception as exc:
                result = SendResult(
                    outcome="error",
                    status_code=401,
                    error_code="auth_error",
                    error_message=f"Не удалось обновить OAuth-токен: {exc}"[:500],
                    retryable=False,
                )

        if result.outcome == "success":
            updated = self.repo.mark_application_sent(
                application.id, self._now(), result.negotiation_url
            )
            self.repo.add_log(
                "INFO",
                "application_sent",
                f"Отклик отправлен и подтверждён HH: {vacancy.title} — {vacancy.employer or 'работодатель не указан'}",
                vacancy_hh_id=vacancy.hh_id,
                details={
                    "application_id": application.id,
                    "status_code": result.status_code,
                    "negotiation_url": result.negotiation_url,
                },
            )
            return updated, "sent"

        if result.outcome == "direct":
            updated = self.repo.mark_application_manual_required(
                application.id,
                result.external_url,
                result.error_message or "Прямой отклик на сайте работодателя",
            )
            self.repo.add_log(
                "WARNING",
                "application_manual_required",
                f"Прямой отклик: {vacancy.title} — требуется откликнуться на сайте работодателя",
                vacancy_hh_id=vacancy.hh_id,
                details={
                    "application_id": application.id,
                    "external_url": result.external_url,
                },
            )
            return updated, "manual_required"

        error_text = f"{result.error_code or 'error'}: {result.error_message or 'неизвестная ошибка'}"
        updated = self.repo.mark_application_failed(
            application.id,
            error_text,
            error_code=result.error_code,
            retryable=result.retryable,
            max_attempts=MAX_SEND_ATTEMPTS,
        )
        self.repo.add_log(
            "WARNING",
            "application_failed",
            f"Не удалось отправить отклик: {vacancy.title} — {error_text}",
            vacancy_hh_id=vacancy.hh_id,
            details={
                "application_id": application.id,
                "status_code": result.status_code,
                "retryable": result.retryable,
                "attempts": updated.attempts if updated else None,
            },
        )
        return updated, "failed"

    def send_application(self, vacancy_id: int, *, manual: bool = False) -> Application:
        """Отправить один подготовленный отклик (ручное действие или вызов из цикла).

        Возвращает обновлённую заявку (статус ``sent`` / ``failed`` /
        ``manual_required``). Исключения — только для нарушений предусловий
        безопасности/лимитов/готовности.
        """
        vacancy = self.repo.get_vacancy_by_id(vacancy_id)
        if vacancy is None:
            raise ApplicationError("Вакансия не найдена")
        evaluation = self.repo.get_evaluation_by_vacancy(vacancy_id)
        if evaluation is None:
            raise ApplicationError("Оценка вакансии не найдена")
        application = self.repo.get_application_by_vacancy(vacancy_id)
        if application is None:
            raise ApplicationError("Отклик ещё не подготовлен")

        if application.status == ApplicationStatus.SENT.value:
            raise ApplicationError("Отклик уже отправлен — повторная отправка запрещена.")
        if application.status == ApplicationStatus.MANUAL_REQUIRED.value:
            raise ApplicationError(
                "По этой вакансии требуется отклик на сайте работодателя (прямой отклик)."
            )
        if application.attempts >= MAX_SEND_ATTEMPTS:
            raise ApplicationError(
                f"Исчерпан лимит попыток отправки ({MAX_SEND_ATTEMPTS}). Проверьте ошибку в истории."
            )

        snap = self.settings.snapshot()
        if not snap.is_live_active:
            raise ApplicationSafetyError(
                "Реальные отклики отключены. Включите реальный режим и подтвердите его в разделе «Автоматизация»."
            )
        if evaluation.decision != Decision.SUITABLE.value:
            label = DECISION_LABELS.get(evaluation.decision, evaluation.decision)
            raise ApplicationError(
                f"Вакансия не одобрена для отклика: решение «{label}». "
                "Для «требуется дополнительная проверка» сначала нажмите «Одобрить»."
            )
        readiness = self.readiness()
        if not readiness["ready_for_live"]:
            raise ApplicationReadinessError(
                "Отправка невозможна: не настроены OAuth-токен HeadHunter или ID резюме."
            )
        resume_id = snap.hh_resume_id or application.resume_id or ""
        if not resume_id:
            raise ApplicationReadinessError("Не указан ID резюме HeadHunter.")

        day = self._today()
        sent_today = self.repo.count_sent_on_date(day)
        if sent_today >= snap.daily_application_limit:
            self._log_limit_reached(sent_today, snap.daily_application_limit)
            raise ApplicationLimitError(
                f"Дневной лимит откликов исчерпан: {sent_today} из {snap.daily_application_limit}."
            )

        updated, outcome = self._attempt_send(application, vacancy, snap, resume_id)
        if updated is None:
            raise ApplicationError("Не удалось обновить заявку после отправки")
        return updated

    def send_prepared(self) -> SendBatchResult:
        """Отправить подготовленные отклики в реальном режиме (вызывается из цикла)."""
        batch = SendBatchResult()
        snap = self.settings.snapshot()
        if not snap.is_live_active:
            batch.error = "not_live"
            return batch
        readiness = self.readiness()
        if not readiness["ready_for_live"]:
            batch.error = "not_ready"
            self.repo.add_log(
                "ERROR",
                "sending_unavailable",
                "Реальный режим включён, но отправка невозможна: проверьте OAuth-токен и ID резюме",
                details={"readiness": {k: v for k, v in readiness.items() if k != "resume_id"}},
            )
            return batch

        candidates = self.repo.list_sendable_applications(
            limit=100, max_attempts=MAX_SEND_ATTEMPTS
        )
        if not candidates:
            return batch

        day = self._today()
        sent_today = self.repo.count_sent_on_date(day)
        max_batch = max(1, int(snap.max_sends_per_cycle))
        resume_id = snap.hh_resume_id
        for application, vacancy, evaluation in candidates:
            if batch.sent >= max_batch:
                break
            if sent_today >= snap.daily_application_limit:
                batch.daily_limit_reached = True
                self._log_limit_reached(sent_today, snap.daily_application_limit)
                break
            if (
                application.status == ApplicationStatus.SENT.value
                or application.attempts >= MAX_SEND_ATTEMPTS
                or evaluation.decision != Decision.SUITABLE.value
            ):
                batch.skipped += 1
                continue
            updated, outcome = self._attempt_send(application, vacancy, snap, resume_id)
            batch.processed += 1
            if updated is not None:
                batch.applications.append(updated)
            if outcome == "sent":
                batch.sent += 1
                sent_today += 1
            elif outcome == "manual_required":
                batch.manual_required += 1
            elif outcome == "failed":
                batch.failed += 1
        return batch
