"""Тесты цикла поиска: RSS -> детали -> фильтры -> оценка -> письма -> отклики."""

import copy
import threading
import time
from datetime import datetime, timedelta, timezone

from database.models import (
    ApplicationStatus,
    CycleStats,
    Decision,
    Evaluation,
    Salary,
    VacancyDetails,
)
from engine.application_manager import ApplicationManager
from engine.notifications import CollectingNotifier
from engine.pipeline import SearchPipeline
from hh.applications import SendResult
from hh.rss_search import HHSearchError
from hh.vacancy_details import VacancyDetailsError

TZ = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=TZ)


class FakeRSS:
    def __init__(self, responses=None, default=None):
        self.responses = dict(responses or {})
        self.default = default
        self.calls = []

    def search(self, query, area, remote=False):
        self.calls.append({"query": query, "area": area, "remote": remote})
        value = self.responses.get((query, area, remote), self.default)
        if value is None:
            return []
        if isinstance(value, Exception):
            raise value
        return [copy.deepcopy(item) for item in value]


class FakeDetails:
    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.calls = []

    def fetch(self, hh_id):
        self.calls.append(hh_id)
        value = self.pages.get(hh_id)
        if value is None:
            raise VacancyDetailsError("not found", status_code=404, code="not_found")
        if isinstance(value, Exception):
            raise value
        return value


class FakeOAuth:
    def __init__(self, configured=True, has_access_token=True, has_refresh_token=True):
        self.configured = configured
        self.has_access_token = has_access_token
        self.has_refresh_token = has_refresh_token

    @property
    def token_ready(self):
        return self.has_access_token or (self.has_refresh_token and self.configured)

    def refresh(self):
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
            outcome="success", status_code=201, negotiation_url=f"https://api.hh.ru/negotiations/{vacancy_id}"
        )


def _vacancy(hh_id, title, salary_from=60000, salary_to=80000, region="Москва", area_id="1"):
    from database.models import Vacancy

    return Vacancy(
        hh_id=hh_id,
        title=title,
        url=f"https://hh.ru/vacancy/{hh_id}",
        source="hh_rss",
        employer="ООО Тест",
        region=region,
        area_id=area_id,
        salary=Salary(from_=salary_from, to=salary_to, currency="RUB", gross=False, period="MONTH"),
        work_formats=[],
        details_loaded=False,
    )


def _support_details(**overrides):
    defaults = dict(
        title="Специалист технической поддержки",
        employer="ООО Тест",
        region="Москва",
        area_id="1",
        country_code="RU",
        address="Москва",
        description=(
            "Техническая поддержка пользователей: обработка обращений, консультации по телефону и в чатах. "
            "Работа удалённо. Обучение и наставник. Официальное трудоустройство."
        ),
        description_html="<p>...</p>",
        salary=Salary(from_=60000, to=80000, currency="RUB", gross=False, period="MONTH"),
        work_formats=["REMOTE"],
        work_schedule="remote",
        experience="noExperience",
        employment="FULL",
        key_skills=["Техническая поддержка", "Пользователь ПК"],
    )
    defaults.update(overrides)
    return VacancyDetails(**defaults)


def _moderation_details(**overrides):
    defaults = dict(
        title="Модератор сообществ",
        employer="ООО Чат",
        region="Санкт-Петербург",
        area_id="2",
        country_code="RU",
        description="Модерация Discord-сообществ, работа с жалобами и спамом. Удалённо, без опыта.",
        description_html="<p>...</p>",
        salary=Salary(from_=70000, to=90000, currency="RUB", gross=False, period="MONTH"),
        work_formats=["REMOTE"],
        work_schedule="remote",
        key_skills=["Discord", "Модерация"],
    )
    defaults.update(overrides)
    return VacancyDetails(**defaults)


def _build_pipeline(
    repo,
    settings_service,
    rss,
    details,
    *,
    notifier=None,
    sender=None,
    oauth=None,
    clock=lambda: NOW,
):
    manager = ApplicationManager(
        repo,
        settings_service,
        sender=sender if sender is not None else FakeSender(),
        oauth=oauth if oauth is not None else FakeOAuth(),
        clock=clock,
    )
    notifier = notifier or CollectingNotifier()
    pipeline = SearchPipeline(
        repo,
        settings_service,
        rss,
        details,
        application_manager=manager,
        notifier=notifier,
        clock=clock,
        monotonic=lambda: 0.0,
    )
    return pipeline, notifier


def _standard_setup(repo, settings_service):
    # Оставляем включёнными два направления, чтобы не перечислять ответы для всех 10.
    queries = repo.list_search_queries()
    support = queries[0]
    moderation = [q for q in queries if q.direction == "Модератор сообществ"][0]
    for query in queries:
        repo.update_search_query(query.id, enabled=query.id in (support.id, moderation.id))
    return support, moderation


def _rss_for(setup, support_items, moderation_items, **extra):
    support, moderation = setup
    responses = {
        (support.query, "113", True): support_items,
        (support.query, "39", False): [],
        (moderation.query, "113", True): moderation_items,
        (moderation.query, "39", False): [],
    }
    responses.update(extra)
    return FakeRSS(responses)


def test_full_cycle_in_test_mode_prepares_but_does_not_send(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(
        setup,
        [_vacancy("9001", "Специалист технической поддержки")],
        [_vacancy("9002", "Модератор сообществ", salary_from=70000, salary_to=90000)],
    )
    details = FakeDetails({"9001": _support_details(), "9002": _moderation_details()})
    sender = FakeSender()
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details, sender=sender)

    stats = pipeline.run("manual")

    assert stats.status == "ok"
    assert stats.queries_total == 4  # 2 направления × 2 формата
    assert stats.queries_ok == 4
    assert stats.queries_failed == 0
    assert stats.new_vacancies == 2
    assert stats.details_loaded == 2
    assert stats.evaluated == 2
    assert stats.suitable == 2
    assert stats.needs_review == 0
    assert stats.not_suitable == 0
    assert stats.applications_prepared == 2
    assert stats.applications_sent == 0
    assert stats.duration_seconds == 0.0
    assert sender.calls == []  # тестовый режим: реальных отправок нет

    assert len(notifier.vacancies) == 2
    assert {v.hh_id for v, _, _ in notifier.vacancies} == {"9001", "9002"}
    assert all(app is not None and app.status == ApplicationStatus.PREPARED.value for _, _, app in notifier.vacancies)
    assert len(notifier.summaries) == 1
    assert notifier.summaries[0][0] is stats

    v1 = repo.get_vacancy_by_hh_id("9001")
    assert v1.details_loaded is True
    assert v1.status == "processed"
    e1 = repo.get_evaluation_by_vacancy(v1.id)
    assert e1.decision == Decision.SUITABLE.value
    assert e1.score >= 60
    app1 = repo.get_application_by_vacancy(v1.id)
    assert app1.status == ApplicationStatus.PREPARED.value
    assert app1.mode == "test"
    assert "Здравствуйте!" in app1.cover_letter
    assert "Яндекс Доставке" in app1.cover_letter

    assert repo.get_setting("last_cycle_status") == "ok"
    assert repo.get_setting("last_cycle_at") == "2026-12-24T10:00:00+03:00"
    assert repo.get_setting("last_cycle_new_vacancies") == "2"
    events = [log.event for log in repo.list_logs(limit=100)]
    for expected in ("cycle_started", "vacancy_found", "evaluation_done", "application_prepared", "cycle_finished"):
        assert expected in events
    prepared_logs = [log for log in repo.list_logs(limit=100) if log.event == "application_prepared"]
    assert len(prepared_logs) == 2
    assert all("тестовый режим" in log.message for log in prepared_logs)

    # Повторный цикл с теми же данными не создаёт дублей и не уведомляет повторно.
    second = pipeline.run("manual")
    assert second.new_vacancies == 0
    assert second.duplicates_skipped == 2  # два элемента RSS уже есть в БД
    assert second.details_loaded == 0
    assert second.evaluated == 0
    assert second.applications_prepared == 0
    assert sender.calls == []
    assert repo.count_vacancies() == 2
    assert len(notifier.vacancies) == 2
    assert len(notifier.summaries) == 2
    assert len(repo.list_applications_with_vacancies()) == 2


def test_duplicates_across_queries_are_skipped(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    support, moderation = setup
    duplicate_item = _vacancy("9100", "Специалист технической поддержки")
    rss = _rss_for(
        setup,
        [duplicate_item, _vacancy("9100", "Специалист технической поддержки")],
        [duplicate_item],
    )
    details = FakeDetails({"9100": _support_details()})
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details)

    stats = pipeline.run("manual")
    assert stats.new_vacancies == 1
    assert stats.duplicates_skipped == 2
    assert repo.count_vacancies() == 1
    assert len(notifier.vacancies) == 1


def test_paused_scheduler_cycle_skips_but_manual_runs(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(setup, [], [])
    details = FakeDetails({})
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details)
    settings_service.pause_search()

    skipped = pipeline.run("scheduler")
    assert skipped.skipped_reason == "paused"
    assert skipped.status == "skipped"
    assert rss.calls == []
    assert notifier.summaries == []
    assert any(log.event == "cycle_skipped" for log in repo.list_logs(limit=10))

    manual = pipeline.run("manual")
    assert manual.status == "ok"
    assert len(rss.calls) == 4
    assert len(notifier.summaries) == 1


def test_concurrent_cycle_is_skipped_by_lock(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    started = threading.Event()
    release = threading.Event()

    class BlockingRSS(FakeRSS):
        def search(self, query, area, remote=False):
            started.set()
            assert release.wait(timeout=5), "тестовый поток не дождался освобождения"
            return []

    rss = BlockingRSS()
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, FakeDetails({}))
    results = {}

    def run_first():
        results["first"] = pipeline.run("manual")

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(timeout=5), "первый цикл не начался"

    second = pipeline.run("scheduler")
    assert second.skipped_reason == "already_running"
    assert second.status == "skipped"
    logs = repo.list_logs(limit=20)
    assert any(log.event == "cycle_skipped" and "ещё выполняется" in log.message for log in logs)

    release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert results["first"].status == "ok"
    assert len(notifier.summaries) == 1

    # После завершения первого цикла блокировка освобождена.
    third = pipeline.run("manual")
    assert third.status == "ok"
    assert third.skipped_reason is None


def test_details_failure_and_captcha_stops_detail_loading_for_cycle(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(
        setup,
        [
            _vacancy("9201", "Специалист технической поддержки"),
            _vacancy("9202", "Специалист технической поддержки 2"),
        ],
        [],
    )
    details = FakeDetails(
        {
            "9201": VacancyDetailsError("captcha", status_code=200, code="captcha"),
            "9202": _support_details(),
        }
    )
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details)

    stats = pipeline.run("manual")
    assert stats.status == "ok"
    assert stats.details_loaded == 0
    assert stats.details_failed == 1
    assert stats.evaluated == 0
    assert details.calls == ["9201"]  # после captcha загрузка остановлена
    v1 = repo.get_vacancy_by_hh_id("9201")
    assert v1.details_loaded is False
    assert v1.detail_attempts == 1
    assert notifier.vacancies == []
    logs = repo.list_logs(limit=20)
    assert any(log.event == "details_error" for log in logs)
    assert any(log.event == "details_paused" for log in logs)

    # В следующем цикле описания успешно загружаются и вакансии обрабатываются.
    details.pages["9201"] = _support_details()
    second = pipeline.run("manual")
    assert second.details_loaded == 2
    assert second.evaluated == 2
    assert second.suitable == 2
    assert repo.get_vacancy_by_hh_id("9201").details_loaded is True


def test_details_retry_limit_marks_vacancy_failed(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(setup, [_vacancy("9301", "Специалист технической поддержки")], [])
    error = VacancyDetailsError("timeout", code="network_error", retryable=True)
    details = FakeDetails({"9301": error})
    pipeline, _ = _build_pipeline(repo, settings_service, rss, details)

    for attempt in (1, 2, 3):
        stats = pipeline.run("manual")
        assert stats.details_failed == 1
        assert stats.details_loaded == 0
        vacancy = repo.get_vacancy_by_hh_id("9301")
        assert vacancy.detail_attempts == attempt
        assert vacancy.status == ("details_failed" if attempt == 3 else "new")

    fourth = pipeline.run("manual")
    assert fourth.details_failed == 0
    assert repo.get_vacancy_by_hh_id("9301").detail_attempts == 3
    error_logs = [log for log in repo.list_logs(limit=100) if log.event == "details_error"]
    assert any(log.level == "ERROR" for log in error_logs)


def test_rss_error_does_not_abort_cycle(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    support, moderation = setup
    rss = FakeRSS(
        {
            (support.query, "113", True): HHSearchError("forbidden", status_code=403, code="forbidden"),
            (support.query, "39", False): [],
            (moderation.query, "113", True): [_vacancy("9401", "Модератор сообществ")],
            (moderation.query, "39", False): [],
        }
    )
    details = FakeDetails({"9401": _moderation_details()})
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details)

    stats = pipeline.run("manual")
    assert stats.status == "ok"
    assert stats.queries_total == 4
    assert stats.queries_failed == 1
    assert stats.queries_ok == 3
    assert stats.new_vacancies == 1
    assert stats.suitable == 1
    assert any("RSS-запрос" in error for error in stats.errors)
    assert any(log.event == "rss_error" and log.level == "ERROR" for log in repo.list_logs(limit=50))
    assert len(notifier.vacancies) == 1


def test_max_details_per_cycle_limits_loading(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    settings_service.set_max_details_per_cycle(1)
    rss = _rss_for(
        setup,
        [
            _vacancy("9501", "Специалист технической поддержки"),
            _vacancy("9502", "Специалист технической поддержки 2"),
        ],
        [],
    )
    details = FakeDetails({"9501": _support_details(), "9502": _support_details()})
    pipeline, _ = _build_pipeline(repo, settings_service, rss, details)

    first = pipeline.run("manual")
    assert first.new_vacancies == 2
    assert first.details_loaded == 1
    assert first.evaluated == 1
    assert first.applications_prepared == 1
    assert repo.get_vacancy_by_hh_id("9502").details_loaded is False

    second = pipeline.run("manual")
    assert second.new_vacancies == 0
    assert second.details_loaded == 1
    assert second.evaluated == 1
    assert second.applications_prepared == 1
    assert repo.get_vacancy_by_hh_id("9502").details_loaded is True


def test_live_mode_sends_only_after_explicit_confirmation(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(setup, [_vacancy("9601", "Специалист технической поддержки")], [])
    details = FakeDetails({"9601": _support_details()})
    sender = FakeSender()
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details, sender=sender)

    test_cycle = pipeline.run("manual")
    assert test_cycle.suitable == 1
    assert test_cycle.applications_prepared == 1
    assert test_cycle.applications_sent == 0
    assert sender.calls == []

    # Включаем реальный режим с явным подтверждением и ID резюме.
    settings_service.enable_live_mode(confirmed=True, oauth_ready=True, resume_id="resume-777")
    live_cycle = pipeline.run("manual")
    assert live_cycle.applications_sent == 1
    assert len(sender.calls) == 1
    assert sender.calls[0]["vacancy_id"] == "9601"
    assert sender.calls[0]["resume_id"] == "resume-777"
    assert repo.get_application_by_vacancy(repo.get_vacancy_by_hh_id("9601").id).status == ApplicationStatus.SENT.value
    assert len(notifier.summaries) == 2

    # Следующий цикл не отправляет повторно.
    third_cycle = pipeline.run("manual")
    assert third_cycle.applications_sent == 0
    assert len(sender.calls) == 1


def test_needs_review_is_prepared_notified_but_not_auto_sent(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(
        setup,
        [_vacancy("9701", "Специалист технической поддержки", salary_from=None, salary_to=None)],
        [],
    )
    details = FakeDetails(
        {
            "9701": _support_details(
                salary=Salary(from_=None, to=None, currency=None, period="MONTH"),
                description="Техническая поддержка пользователей. Удалённо. Обучение.",
            )
        }
    )
    settings_service.enable_live_mode(confirmed=True, oauth_ready=True, resume_id="resume-1")
    sender = FakeSender()
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details, sender=sender)

    stats = pipeline.run("manual")
    assert stats.evaluated == 1
    assert stats.needs_review == 1
    assert stats.suitable == 0
    assert stats.applications_prepared == 1
    assert stats.applications_sent == 0
    assert sender.calls == []
    assert len(notifier.vacancies) == 1
    _, evaluation, application = notifier.vacancies[0]
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert application is not None and application.status == ApplicationStatus.PREPARED.value


def test_not_suitable_vacancy_is_not_prepared_or_notified(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(setup, [_vacancy("9801", "Специалист технической поддержки", salary_from=30000, salary_to=None)], [])
    details = FakeDetails(
        {
            "9801": _support_details(
                salary=Salary(from_=30000, to=None, currency="RUB", period="MONTH"),
                description="Техническая поддержка пользователей. Удалённо.",
            )
        }
    )
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, details)

    stats = pipeline.run("manual")
    assert stats.evaluated == 1
    assert stats.not_suitable == 1
    assert stats.applications_prepared == 0
    assert notifier.vacancies == []
    vacancy = repo.get_vacancy_by_hh_id("9801")
    evaluation = repo.get_evaluation_by_vacancy(vacancy.id)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.hard_reject_reasons
    assert repo.get_application_by_vacancy(vacancy.id) is None
    assert vacancy.status == "processed"


def test_notifier_failure_does_not_break_cycle(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    rss = _rss_for(setup, [_vacancy("9901", "Специалист технической поддержки")], [])
    details = FakeDetails({"9901": _support_details()})
    notifier = CollectingNotifier()
    notifier.fail_on_send = True
    pipeline, _ = _build_pipeline(repo, settings_service, rss, details, notifier=notifier)

    stats = pipeline.run("manual")
    assert stats.status == "ok"
    assert stats.suitable == 1
    assert repo.get_vacancy_by_hh_id("9901").status == "processed"
    logs = repo.list_logs(limit=30)
    assert any(log.event == "notify_error" for log in logs)


def test_no_formats_enabled_reports_error(repo, settings_service):
    _standard_setup(repo, settings_service)
    settings_service.set_remote_enabled(False)
    settings_service.set_office_nalchik_enabled(False)
    rss = FakeRSS()
    pipeline, notifier = _build_pipeline(repo, settings_service, rss, FakeDetails({}))

    stats = pipeline.run("manual")
    assert stats.status == "ok"
    assert stats.queries_total == 0
    assert rss.calls == []
    assert any("оба формата" in error for error in stats.errors)
    assert any(log.event == "search_no_formats" for log in repo.list_logs(limit=10))


def test_disabled_direction_is_not_requested(repo, settings_service):
    support, moderation = _standard_setup(repo, settings_service)
    repo.update_search_query(moderation.id, enabled=False)
    rss = FakeRSS(default=[])
    pipeline, _ = _build_pipeline(repo, settings_service, rss, FakeDetails({}))

    stats = pipeline.run("manual")
    assert stats.queries_total == 2
    assert {call["query"] for call in rss.calls} == {support.query}
    assert all(call["query"] != moderation.query for call in rss.calls)
    # Проверяем, что удалённый формат идёт с schedule=remote (area=113), а офис — area=39.
    assert {(call["area"], call["remote"]) for call in rss.calls} == {("113", True), ("39", False)}


def test_manual_trigger_runs_even_if_paused(repo, settings_service):
    setup = _standard_setup(repo, settings_service)
    settings_service.pause_search()
    rss = _rss_for(setup, [], [])
    pipeline, _ = _build_pipeline(repo, settings_service, rss, FakeDetails({}))
    stats = pipeline.run("manual")
    assert stats.status == "ok"
    assert stats.skipped_reason is None
    assert len(rss.calls) == 4


def test_stale_v1_evaluation_of_programmer_ai_is_re_evaluated(repo, settings_service):
    from tests.test_evaluator import PROGRAMMER_AI_DESCRIPTION

    vacancy = _vacancy(
        "141057111",
        "Программист со знаниями ИИ",
        salary_from=180000,
        salary_to=None,
        region="Нальчик",
        area_id="39",
    )
    vacancy.employer = "Архитектурно-строительная компания"
    vacancy.description = PROGRAMMER_AI_DESCRIPTION
    vacancy.work_formats = ["ON_SITE"]
    vacancy.details_loaded = True
    vacancy.key_skills = []
    stored, _ = repo.insert_vacancy_if_new(vacancy)

    # Имитируем запись, созданную старой версией оценщика (rule_based_v1): 72.5% «подходит».
    repo.save_evaluation(
        Evaluation(
            vacancy_id=stored.id,
            score=72.5,
            decision=Decision.SUITABLE.value,
            reasons=["старая оценка"],
            matched_skills=["интерес к AI-инструментам (без подтверждённого опыта работы)"],
            missing_skills=[],
            evaluator="rule_based_v1",
        )
    )
    repo.create_prepared_application(stored.id, stored.hh_id, "Старое письмо", mode="test")
    repo.mark_vacancy_processed(stored.id)

    pipeline, notifier = _build_pipeline(
        repo, settings_service, FakeRSS(default=[]), FakeDetails({})
    )
    stats = pipeline.run("manual")

    assert stats.status == "ok"
    assert stats.evaluated == 1
    assert stats.not_suitable == 1
    assert stats.suitable == 0
    assert stats.applications_prepared == 0
    assert notifier.vacancies == []

    new_eval = repo.get_evaluation_by_vacancy(stored.id)
    assert new_eval.evaluator == "rule_based_v4"
    assert new_eval.score == 38.0
    assert new_eval.decision == Decision.NOT_SUITABLE.value
    assert new_eval.matched_skills == []
    assert new_eval.details["profession"]["key"] == "dev"
    assert "Программирование (Python/JS и др.)" in new_eval.missing_skills
    assert "AI-инструменты" in new_eval.details["interest_skills"]
    assert repo.get_application_by_vacancy(stored.id) is None
    assert repo.get_vacancy_by_id(stored.id).status == "processed"
    logs = repo.list_logs(limit=50)
    assert any(log.event == "evaluations_requeued" for log in logs)
    assert any(
        log.event == "evaluation_done" and "38%" in log.message and "не подходит" in log.message
        for log in logs
    )
