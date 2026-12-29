"""Тесты менеджера откликов: тестовый режим, лимиты, повторы, безопасность."""

from datetime import datetime, timedelta, timezone

import pytest

from database.models import ApplicationStatus, Decision, Salary, format_salary_text
from engine.application_manager import (
    ApplicationError,
    ApplicationLimitError,
    ApplicationManager,
    ApplicationReadinessError,
    ApplicationSafetyError,
    MAX_SEND_ATTEMPTS,
)
from engine.cover_letter import generate_cover_letter
from engine.evaluator import evaluate_vacancy
from engine.settings_service import SettingsError
from hh.applications import SendResult

TZ = timezone(timedelta(hours=3))
DAY1 = datetime(2026, 12, 24, 10, 0, tzinfo=TZ)
DAY2 = datetime(2026, 12, 25, 10, 0, tzinfo=TZ)


class FakeOAuth:
    def __init__(self, configured=True, has_access_token=True, has_refresh_token=True):
        self.configured = configured
        self.has_access_token = has_access_token
        self.has_refresh_token = has_refresh_token
        self.refresh_calls = 0

    @property
    def token_ready(self) -> bool:
        return self.has_access_token or (self.has_refresh_token and self.configured)

    def refresh(self):
        self.refresh_calls += 1
        self.has_access_token = True


class FakeSender:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []

    def send(self, vacancy_id, resume_id, message):
        self.calls.append({"vacancy_id": vacancy_id, "resume_id": resume_id, "message": message})
        if self.results:
            return self.results.pop(0)
        return SendResult(
            outcome="success",
            status_code=201,
            negotiation_url=f"https://api.hh.ru/negotiations/{vacancy_id}",
        )


def _success():
    return SendResult(outcome="success", status_code=201, negotiation_url="https://api.hh.ru/negotiations/1")


def _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500001", title="Специалист поддержки", decision=None, salary=None):
    vacancy = make_vacancy(hh_id=hh_id, title=title, salary=salary if salary is not None else Salary(from_=60000, to=80000, currency="RUB", gross=False, period="MONTH"))
    stored, _ = repo.insert_vacancy_if_new(vacancy)
    snap = settings_service.snapshot()
    evaluation = evaluate_vacancy(stored, snap)
    if decision is not None:
        evaluation.decision = decision
        evaluation.requires_review = decision == Decision.NEEDS_REVIEW.value
    evaluation.vacancy_id = stored.id
    evaluation = repo.save_evaluation(evaluation)
    letter = generate_cover_letter(stored, evaluation, template_ru=snap.template_ru, template_en=snap.template_en)
    app, _ = repo.create_prepared_application(stored.id, stored.hh_id, letter, mode=snap.automation_mode)
    return stored, evaluation, app


def _make_live(settings_service, limit=15, max_per_cycle=5):
    settings_service.set_daily_limit(limit)
    settings_service.set_max_sends_per_cycle(max_per_cycle)
    settings_service.enable_live_mode(confirmed=True, oauth_ready=True, resume_id="resume-123")


def _manager(repo, settings_service, sender, oauth=None, clock=lambda: DAY1):
    return ApplicationManager(repo, settings_service, sender=sender, oauth=oauth if oauth is not None else FakeOAuth(), clock=clock)


def test_readiness_reports_missing_oauth_and_resume(repo, settings_service):
    manager = ApplicationManager(repo, settings_service, sender=None, oauth=None, clock=lambda: DAY1)
    readiness = manager.readiness()
    assert readiness["ready_for_live"] is False
    assert readiness["oauth_configured"] is False
    assert readiness["resume_id_set"] is False

    settings_service.set_resume_id("resume-1")
    manager2 = _manager(repo, settings_service, FakeSender())
    readiness2 = manager2.readiness()
    assert readiness2["ready_for_live"] is True
    assert readiness2["resume_id"] == "resume-1"


def test_test_mode_never_calls_sender(repo, settings_service, make_vacancy):
    vacancy, evaluation, app = _seed_vacancy(repo, make_vacancy, settings_service)
    sender = FakeSender()
    manager = _manager(repo, settings_service, sender)

    batch = manager.send_prepared()
    assert batch.error == "not_live"
    assert batch.sent == 0
    assert sender.calls == []

    with pytest.raises(ApplicationSafetyError):
        manager.send_application(vacancy.id, manual=True)
    assert sender.calls == []
    assert repo.get_application_by_vacancy(vacancy.id).status == ApplicationStatus.PREPARED.value


def test_prepare_application_is_idempotent_and_logged(repo, settings_service, make_vacancy):
    vacancy = make_vacancy(hh_id="500010")
    stored, _ = repo.insert_vacancy_if_new(vacancy)
    evaluation = evaluate_vacancy(stored, settings_service.snapshot())
    evaluation.vacancy_id = stored.id
    evaluation = repo.save_evaluation(evaluation)
    manager = _manager(repo, settings_service, FakeSender())

    app1, created1 = manager.prepare_application(stored, evaluation, "Письмо 1")
    app2, created2 = manager.prepare_application(stored, evaluation, "Письмо 1")
    assert created1 is True
    assert created2 is False
    assert app1.id == app2.id
    assert app1.status == ApplicationStatus.PREPARED.value
    logs = [log for log in repo.list_logs(limit=10) if log.event == "application_prepared"]
    assert len(logs) == 1
    assert "тестовый режим" in logs[0].message


def test_live_mode_without_confirmation_does_not_send(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service)
    settings_service.repo.set_setting("automation_mode", "live")  # без live_mode_confirmed
    settings_service.set_resume_id("resume-123")
    sender = FakeSender()
    manager = _manager(repo, settings_service, sender)
    assert manager.send_prepared().error == "not_live"
    with pytest.raises(ApplicationSafetyError):
        manager.send_application(vacancy.id)
    assert sender.calls == []


def test_live_mode_requires_oauth_readiness(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service)
    with pytest.raises(SettingsError):
        settings_service.enable_live_mode(confirmed=True, oauth_ready=False, resume_id="resume-123")
    # Даже если флаг реального режима выставлен в БД вручную, без OAuth отправка не идёт.
    settings_service.repo.set_setting("automation_mode", "live")
    settings_service.repo.set_setting("live_mode_confirmed", "true")
    settings_service.set_resume_id("resume-123")
    sender = FakeSender()
    manager = ApplicationManager(repo, settings_service, sender=sender, oauth=None, clock=lambda: DAY1)
    batch = manager.send_prepared()
    assert batch.error == "not_ready"
    assert sender.calls == []
    with pytest.raises(ApplicationReadinessError):
        manager.send_application(vacancy.id)
    assert sender.calls == []


def test_send_prepared_success_confirmed_by_hh(repo, settings_service, make_vacancy):
    vacancy, _, app = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500100")
    _make_live(settings_service)
    sender = FakeSender([_success()])
    manager = _manager(repo, settings_service, sender)

    batch = manager.send_prepared()
    assert batch.sent == 1
    assert batch.failed == 0
    assert batch.error is None
    assert len(sender.calls) == 1
    call = sender.calls[0]
    assert call["vacancy_id"] == "500100"
    assert call["resume_id"] == "resume-123"
    assert call["message"] == app.cover_letter

    updated = repo.get_application_by_vacancy(vacancy.id)
    assert updated.status == ApplicationStatus.SENT.value
    assert updated.sent_at is not None and updated.sent_at.startswith("2026-12-24T10:00:00")
    assert updated.hh_negotiation_url == "https://api.hh.ru/negotiations/1"
    assert repo.count_sent_on_date("2026-12-24") == 1
    logs = [log for log in repo.list_logs(limit=10) if log.event == "application_sent"]
    assert len(logs) == 1
    assert "подтверждён HH" in logs[0].message


def test_sent_application_is_never_sent_again(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500101")
    _make_live(settings_service)
    sender = FakeSender([_success()])
    manager = _manager(repo, settings_service, sender)

    assert manager.send_prepared().sent == 1
    second_batch = manager.send_prepared()
    assert second_batch.processed == 0
    assert second_batch.sent == 0
    assert len(sender.calls) == 1

    with pytest.raises(ApplicationError) as exc_info:
        manager.send_application(vacancy.id, manual=True)
    assert "уже отправлен" in str(exc_info.value).lower()
    assert len(sender.calls) == 1


def test_daily_limit_counts_only_confirmed_sends(repo, settings_service, make_vacancy):
    _, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500201")
    _, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500202")
    _make_live(settings_service, limit=1, max_per_cycle=5)
    sender = FakeSender([_success(), _success()])
    clock = {"now": DAY1}
    manager = _manager(repo, settings_service, sender, clock=lambda: clock["now"])

    batch = manager.send_prepared()
    assert batch.sent == 1
    assert batch.daily_limit_reached is True
    assert len(sender.calls) == 1
    assert repo.count_sent_on_date("2026-12-24") == 1
    logs = [log for log in repo.list_logs(limit=20) if log.event == "daily_limit_reached"]
    assert logs

    # Ручная отправка в тот же день тоже упирается в лимит.
    second_vacancy = repo.get_vacancy_by_hh_id("500202")
    with pytest.raises(ApplicationLimitError):
        manager.send_application(second_vacancy.id, manual=True)
    assert len(sender.calls) == 1

    # На следующий день лимит снова доступен.
    clock["now"] = DAY2
    next_day_batch = manager.send_prepared()
    assert next_day_batch.sent == 1
    assert len(sender.calls) == 2
    assert repo.count_sent_on_date("2026-12-25") == 1


def test_failed_attempt_does_not_count_toward_daily_limit(repo, settings_service, make_vacancy):
    _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500301")
    _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500302")
    _make_live(settings_service, limit=1, max_per_cycle=5)
    sender = FakeSender(
        [
            SendResult(outcome="error", status_code=503, error_code="http_error", error_message="unavailable", retryable=True),
            _success(),
        ]
    )
    manager = _manager(repo, settings_service, sender)
    batch = manager.send_prepared()
    # Первая попытка не удалась (не считается отправкой), вторая в том же цикле успешна.
    assert batch.failed == 1
    assert batch.sent == 1
    assert batch.daily_limit_reached is False
    assert repo.count_sent_on_date("2026-12-24") == 1


def test_max_sends_per_cycle_limits_batch(repo, settings_service, make_vacancy):
    for index in range(3):
        _seed_vacancy(repo, make_vacancy, settings_service, hh_id=f"50040{index}")
    _make_live(settings_service, limit=15, max_per_cycle=2)
    sender = FakeSender([_success(), _success(), _success()])
    manager = _manager(repo, settings_service, sender)

    first = manager.send_prepared()
    assert first.sent == 2
    assert len(sender.calls) == 2
    second = manager.send_prepared()
    assert second.sent == 1
    assert len(sender.calls) == 3


def test_retryable_failure_is_retried_once_then_stops(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500501")
    _make_live(settings_service)
    error = SendResult(outcome="error", status_code=503, error_code="http_error", error_message="temporary", retryable=True)
    sender = FakeSender([error, error, _success()])
    manager = _manager(repo, settings_service, sender)

    first = manager.send_prepared()
    assert first.failed == 1
    app = repo.get_application_by_vacancy(vacancy.id)
    assert app.status == ApplicationStatus.FAILED.value
    assert app.attempts == 1
    assert app.retryable is True
    assert "temporary" in app.last_error

    second = manager.send_prepared()
    assert second.failed == 1
    app = repo.get_application_by_vacancy(vacancy.id)
    assert app.attempts == MAX_SEND_ATTEMPTS
    assert app.retryable is False

    third = manager.send_prepared()
    assert third.processed == 0
    assert len(sender.calls) == 2  # третьей попытки нет
    with pytest.raises(ApplicationError):
        manager.send_application(vacancy.id, manual=True)


def test_retryable_failure_then_success_on_next_cycle(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500502")
    _make_live(settings_service)
    sender = FakeSender(
        [
            SendResult(outcome="error", status_code=429, error_code="rate_limited", error_message="slow down", retryable=True),
            _success(),
        ]
    )
    manager = _manager(repo, settings_service, sender)
    assert manager.send_prepared().failed == 1
    assert manager.send_prepared().sent == 1
    assert repo.get_application_by_vacancy(vacancy.id).status == ApplicationStatus.SENT.value
    assert len(sender.calls) == 2


def test_non_retryable_failure_is_not_retried(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500503")
    _make_live(settings_service)
    sender = FakeSender(
        [
            SendResult(outcome="error", status_code=403, error_code="already_responded", error_message="Вы уже откликались", retryable=False),
            _success(),
        ]
    )
    manager = _manager(repo, settings_service, sender)
    assert manager.send_prepared().failed == 1
    app = repo.get_application_by_vacancy(vacancy.id)
    assert app.status == ApplicationStatus.FAILED.value
    assert app.retryable is False
    assert app.last_error_code == "already_responded"
    assert manager.send_prepared().processed == 0
    assert len(sender.calls) == 1
    logs = [log for log in repo.list_logs(limit=20) if log.event == "application_failed"]
    assert logs and "already_responded" in logs[0].message


def test_direct_response_303_requires_manual_action_and_is_not_sent(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500601")
    _make_live(settings_service)
    sender = FakeSender(
        [
            SendResult(
                outcome="direct",
                status_code=303,
                external_url="https://employer.example/respond/1",
                error_code="direct_response",
                error_message="Прямой отклик",
            )
        ]
    )
    manager = _manager(repo, settings_service, sender)
    batch = manager.send_prepared()
    assert batch.manual_required == 1
    assert batch.sent == 0
    app = repo.get_application_by_vacancy(vacancy.id)
    assert app.status == ApplicationStatus.MANUAL_REQUIRED.value
    assert app.hh_negotiation_url == "https://employer.example/respond/1"
    assert app.sent_at is None
    assert repo.count_sent_on_date("2026-12-24") == 0
    assert manager.send_prepared().processed == 0
    with pytest.raises(ApplicationError) as exc_info:
        manager.send_application(vacancy.id, manual=True)
    assert "сайте работодателя" in str(exc_info.value)
    assert len(sender.calls) == 1


def test_unauthorized_triggers_refresh_and_single_retry(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500701")
    _make_live(settings_service)
    oauth = FakeOAuth()
    sender = FakeSender(
        [
            SendResult(outcome="error", status_code=401, error_code="unauthorized", error_message="token expired", retryable=False),
            _success(),
        ]
    )
    manager = _manager(repo, settings_service, sender, oauth=oauth)
    batch = manager.send_prepared()
    assert oauth.refresh_calls == 1
    assert len(sender.calls) == 2
    assert batch.sent == 1
    assert repo.get_application_by_vacancy(vacancy.id).status == ApplicationStatus.SENT.value


def test_unauthorized_without_refresh_token_is_failure(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500702")
    _make_live(settings_service)
    oauth = FakeOAuth(has_refresh_token=False)
    sender = FakeSender(
        [SendResult(outcome="error", status_code=401, error_code="unauthorized", error_message="token expired", retryable=False)]
    )
    manager = _manager(repo, settings_service, sender, oauth=oauth)
    batch = manager.send_prepared()
    assert oauth.refresh_calls == 0
    assert batch.failed == 1
    assert len(sender.calls) == 1


def test_needs_review_and_not_suitable_are_not_auto_sent(repo, settings_service, make_vacancy):
    review_vacancy, _, _ = _seed_vacancy(
        repo, make_vacancy, settings_service, hh_id="500801", decision=Decision.NEEDS_REVIEW.value
    )
    bad_vacancy, _, _ = _seed_vacancy(
        repo, make_vacancy, settings_service, hh_id="500802", decision=Decision.NOT_SUITABLE.value
    )
    _make_live(settings_service)
    sender = FakeSender()
    manager = _manager(repo, settings_service, sender)
    batch = manager.send_prepared()
    assert batch.processed == 0
    assert sender.calls == []

    with pytest.raises(ApplicationError) as exc_info:
        manager.send_application(review_vacancy.id, manual=True)
    assert "не одобрена" in str(exc_info.value)
    with pytest.raises(ApplicationError):
        manager.send_application(bad_vacancy.id, manual=True)
    assert sender.calls == []

    # После ручного одобрения владельцем отклик можно отправить.
    repo.update_evaluation_decision(review_vacancy.id, Decision.SUITABLE.value, "Одобрено")
    updated = manager.send_application(review_vacancy.id, manual=True)
    assert updated.status == ApplicationStatus.SENT.value
    assert len(sender.calls) == 1


def test_manual_send_uses_current_resume_id(repo, settings_service, make_vacancy):
    vacancy, _, _ = _seed_vacancy(repo, make_vacancy, settings_service, hh_id="500901")
    _make_live(settings_service)
    sender = FakeSender([_success()])
    manager = _manager(repo, settings_service, sender)
    updated = manager.send_application(vacancy.id, manual=True)
    assert updated.status == ApplicationStatus.SENT.value
    assert sender.calls[0]["resume_id"] == "resume-123"
