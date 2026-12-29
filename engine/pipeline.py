"""Оркестратор цикла поиска вакансий.

Шаги цикла:
1. RSS-поиск по всем включённым направлениям (удалённо по России + офис в Нальчике);
2. дедупликация по HH ID (UNIQUE в SQLite) и сохранение новых вакансий;
3. загрузка описаний с публичных страниц (с лимитом на цикл и паузой при ограничениях);
4. жёсткие фильтры + оценка соответствия + сохранение оценки;
5. подготовка сопроводительных писем и откликов (в тестовом режиме — без отправки);
6. отправка подготовленных откликов только в подтверждённом реальном режиме;
7. уведомления в Telegram и запись итогов цикла.

Защита от одновременных циклов: неблокирующий ``threading.Lock`` + ограничение
``max_instances=1`` в APScheduler.
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from typing import Any, Callable

from config.defaults import NALCHIK_AREA_ID, RUSSIA_AREA_ID
from database.models import (
    DECISION_LABELS,
    ApplicationStatus,
    CycleStats,
    Decision,
    Evaluation,
    Vacancy,
    VacancyDetails,
)
from database.repository import Repository
from engine.application_manager import ApplicationManager
from engine.cover_letter import CoverLetterGenerator
from engine.evaluator import VacancyEvaluator
from engine.notifications import Notifier, NullNotifier
from engine.settings_service import SettingsService, SettingsSnapshot
from hh.rss_search import HHSearchError
from hh.vacancy_details import VacancyDetailsError
from utils.timeutil import now_iso, now_local

logger = logging.getLogger(__name__)


class SearchPipeline:
    """Полный цикл поиска, оценки и подготовки/отправки откликов."""

    def __init__(
        self,
        repo: Repository,
        settings_service: SettingsService,
        rss_client: Any,
        details_client: Any,
        *,
        evaluator: VacancyEvaluator | None = None,
        cover_letter: CoverLetterGenerator | None = None,
        application_manager: ApplicationManager | None = None,
        notifier: Notifier | None = None,
        clock: Callable[[], Any] = now_local,
        monotonic: Callable[[], float] = time.monotonic,
        lock: threading.Lock | None = None,
    ):
        self.repo = repo
        self.settings_service = settings_service
        self.rss_client = rss_client
        self.details_client = details_client
        self.evaluator = evaluator or VacancyEvaluator()
        self.cover_letter = cover_letter or CoverLetterGenerator(settings_service)
        self.application_manager = application_manager
        self.notifier = notifier or NullNotifier()
        self._clock = clock
        self._monotonic = monotonic
        self._lock = lock or threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _now(self) -> str:
        return now_iso(self._clock())

    def _log(
        self,
        level: str,
        event: str,
        message: str,
        *,
        vacancy_hh_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.repo.add_log(level, event, message, vacancy_hh_id=vacancy_hh_id, details=details)
        except Exception:  # pragma: no cover - журнал не должен ронять цикл
            logger.exception("Не удалось записать событие %s в БД", event)

    def _safe_notify_vacancy(
        self, vacancy: Vacancy, evaluation: Evaluation, application: Any | None
    ) -> None:
        try:
            self.notifier.notify_vacancy(vacancy, evaluation, application)
        except Exception as exc:
            logger.exception("Ошибка отправки уведомления о вакансии %s", vacancy.hh_id)
            self._log(
                "ERROR",
                "notify_error",
                f"Не удалось отправить уведомление о вакансии {vacancy.hh_id}: {type(exc).__name__}: {exc}",
                vacancy_hh_id=vacancy.hh_id,
            )

    def _safe_notify_error(self, message: str) -> None:
        try:
            self.notifier.notify_error(message)
        except Exception:
            logger.exception("Ошибка отправки уведомления об ошибке")

    # ---------------------------------------------------------------- main loop
    def run(self, trigger: str = "scheduler") -> CycleStats:
        stats = CycleStats(trigger=trigger, started_at=self._now())
        started_monotonic = self._monotonic()
        if not self._lock.acquire(blocking=False):
            stats.skipped_reason = "already_running"
            stats.status = "skipped"
            stats.finished_at = self._now()
            self._log(
                "WARNING",
                "cycle_skipped",
                "Цикл поиска пропущен: предыдущий цикл ещё выполняется",
                details={"trigger": trigger},
            )
            return stats
        try:
            return self._run_locked(stats, started_monotonic)
        finally:
            self._lock.release()

    def _run_locked(self, stats: CycleStats, started_monotonic: float) -> CycleStats:
        snapshot = self.settings_service.snapshot()
        # Настройка задержки между запросами применяется со следующего цикла.
        for client in (self.rss_client, self.details_client):
            if hasattr(client, "delay_seconds"):
                try:
                    client.delay_seconds = max(0.0, float(snapshot.request_delay_seconds))
                except (TypeError, ValueError):
                    pass
        if snapshot.search_paused and stats.trigger == "scheduler":
            stats.skipped_reason = "paused"
            stats.status = "skipped"
            stats.finished_at = self._now()
            stats.duration_seconds = max(0.0, self._monotonic() - started_monotonic)
            self._log(
                "INFO",
                "cycle_skipped",
                "Цикл поиска пропущен: поиск приостановлен (/pause)",
                details={"trigger": stats.trigger},
            )
            return stats

        self._log(
            "INFO",
            "cycle_started",
            f"Запущен цикл поиска ({stats.trigger})",
            details={"mode": snapshot.automation_mode, "live_confirmed": snapshot.live_mode_confirmed},
        )
        try:
            requeued = self.repo.requeue_stale_evaluations(self.evaluator.evaluator_name)
            if requeued:
                self._log(
                    "INFO",
                    "evaluations_requeued",
                    f"Переоценка: {len(requeued)} вакансий были оценены устаревшей версией "
                    f"оценщика и возвращены в очередь ({self.evaluator.evaluator_name})",
                    details={"count": len(requeued), "evaluator": self.evaluator.evaluator_name},
                )
            self._collect_vacancies(stats, snapshot)
            self._load_details(stats, snapshot)
            self._evaluate_and_prepare(stats, snapshot)
            self._send_applications(stats, snapshot)
        except Exception as exc:
            stats.status = "error"
            message = f"{type(exc).__name__}: {exc}"
            stats.errors.append(f"Критическая ошибка цикла: {message}")
            logger.exception("Критическая ошибка цикла поиска")
            self._log(
                "ERROR",
                "cycle_error",
                f"Критическая ошибка цикла поиска: {message}",
                details={"traceback": traceback.format_exc()[-3000:]},
            )
            self._safe_notify_error(f"⚠️ Ошибка цикла поиска: {message}")
        finally:
            stats.finished_at = self._now()
            stats.duration_seconds = max(0.0, self._monotonic() - started_monotonic)
            self._persist_cycle_stats(stats)
            level = "ERROR" if stats.status == "error" else "INFO"
            self._log(
                level,
                "cycle_finished",
                self.summary_line(stats),
                details=stats.as_summary_dict(),
            )
            try:
                self.notifier.notify_summary(stats, self.settings_service.snapshot())
            except Exception as exc:
                logger.exception("Ошибка отправки итогов цикла")
                self._log(
                    "ERROR",
                    "notify_error",
                    f"Не удалось отправить итоги цикла: {type(exc).__name__}: {exc}",
                )
        return stats

    # ------------------------------------------------------------------- steps
    def _collect_vacancies(self, stats: CycleStats, snapshot: SettingsSnapshot) -> None:
        queries = self.repo.list_search_queries(only_enabled=True)
        formats: list[tuple[str, str, bool]] = []
        if snapshot.remote_enabled:
            formats.append(("remote", RUSSIA_AREA_ID, True))
        if snapshot.office_nalchik_enabled:
            formats.append(("office_nalchik", NALCHIK_AREA_ID, False))
        if not formats:
            message = "Поиск не выполнен: оба формата работы отключены в настройках"
            stats.errors.append(message)
            self._log("WARNING", "search_no_formats", message)
            return

        for query in queries:
            for format_name, area, is_remote in formats:
                stats.queries_total += 1
                try:
                    items = self.rss_client.search(query.query, area, remote=is_remote)
                except HHSearchError as exc:
                    stats.queries_failed += 1
                    message = (
                        f"RSS-запрос «{query.direction}» ({format_name}) не выполнен: {exc}"
                    )
                    stats.errors.append(message)
                    self._log(
                        "ERROR",
                        "rss_error",
                        message,
                        details={
                            "direction": query.direction,
                            "query": query.query,
                            "format": format_name,
                            "code": getattr(exc, "code", None),
                            "status_code": getattr(exc, "status_code", None),
                        },
                    )
                    continue
                except Exception as exc:  # неожиданная ошибка клиента — не роняем весь цикл
                    stats.queries_failed += 1
                    message = (
                        f"RSS-запрос «{query.direction}» ({format_name}) завершился ошибкой: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    stats.errors.append(message)
                    self._log(
                        "ERROR",
                        "rss_error",
                        message,
                        details={"direction": query.direction, "format": format_name},
                    )
                    continue

                stats.queries_ok += 1
                for item in items:
                    stats.rss_items += 1
                    item.search_query = query.direction
                    item.source = item.source or "hh_rss"
                    if not item.found_at:
                        item.found_at = self._now()
                    try:
                        stored, created = self.repo.insert_vacancy_if_new(item)
                    except Exception as exc:
                        message = f"Не удалось сохранить вакансию {item.hh_id}: {type(exc).__name__}: {exc}"
                        stats.errors.append(message)
                        self._log("ERROR", "vacancy_save_error", message, vacancy_hh_id=item.hh_id)
                        continue
                    if created:
                        stats.new_vacancies += 1
                        self._log(
                            "INFO",
                            "vacancy_found",
                            f"Найдена вакансия: {stored.title} — {stored.employer or 'работодатель не указан'} "
                            f"({stored.region or 'регион не указан'})",
                            vacancy_hh_id=stored.hh_id,
                            details={"direction": query.direction, "format": format_name},
                        )
                    else:
                        stats.duplicates_skipped += 1

    def _load_details(self, stats: CycleStats, snapshot: SettingsSnapshot) -> None:
        pending = self.repo.get_vacancies_pending_details(
            limit=snapshot.max_details_per_cycle, retry_limit=snapshot.detail_retry_limit
        )
        stop_codes = {"captcha", "rate_limited", "forbidden"}
        for vacancy in pending:
            assert vacancy.id is not None
            try:
                details: VacancyDetails = self.details_client.fetch(vacancy.hh_id)
            except VacancyDetailsError as exc:
                attempts, status = self.repo.register_detail_failure(
                    vacancy.id, snapshot.detail_retry_limit
                )
                stats.details_failed += 1
                level = "WARNING" if attempts < snapshot.detail_retry_limit else "ERROR"
                self._log(
                    level,
                    "details_error",
                    f"Не удалось загрузить описание вакансии {vacancy.hh_id}: {exc}",
                    vacancy_hh_id=vacancy.hh_id,
                    details={
                        "code": exc.code,
                        "status_code": exc.status_code,
                        "attempts": attempts,
                        "vacancy_status": status,
                    },
                )
                if exc.code in stop_codes:
                    self._log(
                        "WARNING",
                        "details_paused",
                        "Загрузка описаний приостановлена до следующего цикла: HeadHunter ограничил доступ",
                        details={"reason_code": exc.code},
                    )
                    break
                continue
            except Exception as exc:
                attempts, status = self.repo.register_detail_failure(
                    vacancy.id, snapshot.detail_retry_limit
                )
                stats.details_failed += 1
                self._log(
                    "ERROR",
                    "details_error",
                    f"Неожиданная ошибка загрузки описания {vacancy.hh_id}: {type(exc).__name__}: {exc}",
                    vacancy_hh_id=vacancy.hh_id,
                    details={"attempts": attempts, "vacancy_status": status},
                )
                continue
            self.repo.update_vacancy_details(vacancy.id, details)
            stats.details_loaded += 1

    def _evaluate_and_prepare(self, stats: CycleStats, snapshot: SettingsSnapshot) -> None:
        vacancies = self.repo.get_vacancies_ready_for_evaluation(limit=500)
        for vacancy in vacancies:
            assert vacancy.id is not None
            try:
                self._process_vacancy(vacancy, stats, snapshot)
            except Exception as exc:
                message = (
                    f"Ошибка обработки вакансии {vacancy.hh_id}: {type(exc).__name__}: {exc}"
                )
                stats.errors.append(message)
                logger.exception("Ошибка обработки вакансии %s", vacancy.hh_id)
                self._log("ERROR", "vacancy_processing_error", message, vacancy_hh_id=vacancy.hh_id)

    def _process_vacancy(
        self, vacancy: Vacancy, stats: CycleStats, snapshot: SettingsSnapshot
    ) -> None:
        assert vacancy.id is not None
        evaluation = self.repo.get_evaluation_by_vacancy(vacancy.id)
        evaluation_created = False
        if evaluation is None:
            evaluation = self.evaluator.evaluate(vacancy, snapshot)
            evaluation.vacancy_id = vacancy.id
            evaluation = self.repo.save_evaluation(evaluation)
            evaluation_created = True
            stats.evaluated += 1
            if evaluation.decision == Decision.SUITABLE.value:
                stats.suitable += 1
            elif evaluation.decision == Decision.NEEDS_REVIEW.value:
                stats.needs_review += 1
            else:
                stats.not_suitable += 1
            decision_label = DECISION_LABELS.get(evaluation.decision, evaluation.decision)
            self._log(
                "INFO",
                "evaluation_done",
                f"Оценка {evaluation.score:g}% — {decision_label}: {vacancy.title} — "
                f"{vacancy.employer or 'работодатель не указан'}",
                vacancy_hh_id=vacancy.hh_id,
                details={
                    "score": evaluation.score,
                    "decision": evaluation.decision,
                    "hard_reject_reasons": evaluation.hard_reject_reasons,
                    "missing_skills": evaluation.missing_skills,
                },
            )

        application = self.repo.get_application_by_vacancy(vacancy.id)
        application_created = False
        decision = evaluation.decision
        if decision in (Decision.SUITABLE.value, Decision.NEEDS_REVIEW.value):
            if application is None:
                letter: str | None = None
                try:
                    letter = self.cover_letter.generate(vacancy, evaluation, snapshot=snapshot)
                except Exception as exc:
                    message = f"Не удалось подготовить письмо для {vacancy.hh_id}: {type(exc).__name__}: {exc}"
                    stats.errors.append(message)
                    self._log("ERROR", "cover_letter_error", message, vacancy_hh_id=vacancy.hh_id)
                if letter and self.application_manager is not None:
                    application, created = self.application_manager.prepare_application(
                        vacancy, evaluation, letter, snapshot=snapshot
                    )
                    application_created = created
                    if created:
                        stats.applications_prepared += 1
        elif application is not None and application.status == ApplicationStatus.PREPARED.value:
            # Решение изменилось на «не подходит» — подготовленный отклик удаляем.
            self.repo.delete_prepared_application(vacancy.id)
            application = None

        self.repo.mark_vacancy_processed(vacancy.id)

        if (evaluation_created or application_created) and decision in (
            Decision.SUITABLE.value,
            Decision.NEEDS_REVIEW.value,
        ):
            self._safe_notify_vacancy(vacancy, evaluation, application)

    def _send_applications(self, stats: CycleStats, snapshot: SettingsSnapshot) -> None:
        if not snapshot.is_live_active or self.application_manager is None:
            return
        try:
            batch = self.application_manager.send_prepared()
        except Exception as exc:
            message = f"Ошибка отправки откликов: {type(exc).__name__}: {exc}"
            stats.errors.append(message)
            logger.exception("Ошибка отправки откликов")
            self._log("ERROR", "sending_error", message)
            return
        stats.applications_sent += batch.sent
        stats.applications_failed += batch.failed
        stats.applications_manual += batch.manual_required
        if batch.daily_limit_reached:
            stats.daily_limit_reached = True
        if batch.error and batch.error not in ("not_live",):
            stats.errors.append(f"Отправка откликов недоступна: {batch.error}")

    # ------------------------------------------------------------- persistence
    def _persist_cycle_stats(self, stats: CycleStats) -> None:
        values = {
            "last_cycle_at": stats.finished_at or stats.started_at or self._now(),
            "last_cycle_status": stats.status,
            "last_cycle_trigger": stats.trigger,
            "last_cycle_duration_seconds": f"{stats.duration_seconds:.2f}",
            "last_cycle_error": (stats.errors[-1][:500] if stats.errors else ""),
            "last_cycle_new_vacancies": str(stats.new_vacancies),
            "last_cycle_evaluated": str(stats.evaluated),
            "last_cycle_suitable": str(stats.suitable),
            "last_cycle_needs_review": str(stats.needs_review),
            "last_cycle_not_suitable": str(stats.not_suitable),
            "last_cycle_prepared": str(stats.applications_prepared),
            "last_cycle_sent": str(stats.applications_sent),
            "last_cycle_skipped_reason": stats.skipped_reason or "",
        }
        try:
            for key, value in values.items():
                self.repo.set_setting(key, value)
        except Exception:  # pragma: no cover
            logger.exception("Не удалось сохранить итоги цикла")

    @staticmethod
    def summary_line(stats: CycleStats) -> str:
        if stats.skipped_reason == "already_running":
            return "Цикл поиска пропущен: предыдущий цикл ещё выполняется"
        if stats.skipped_reason == "paused":
            return "Цикл поиска пропущен: поиск приостановлен"
        return (
            f"Цикл поиска завершён ({stats.status}): запросов {stats.queries_ok}/{stats.queries_total}, "
            f"новых вакансий {stats.new_vacancies}, описаний загружено {stats.details_loaded} "
            f"(ошибок {stats.details_failed}), оценено {stats.evaluated}: "
            f"подходит {stats.suitable}, проверка {stats.needs_review}, не подходит {stats.not_suitable}; "
            f"подготовлено откликов {stats.applications_prepared}, отправлено {stats.applications_sent}"
            + (f", ошибок отправки {stats.applications_failed}" if stats.applications_failed else "")
            + (", требуется ручной отклик " + str(stats.applications_manual) if stats.applications_manual else "")
        )
