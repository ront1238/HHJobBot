"""Тесты репозитория: уникальность, история, оценки, отклики, логи, статистика."""

import json

from database.models import (
    ApplicationStatus,
    Decision,
    Evaluation,
    Salary,
    VacancyDetails,
)


def test_defaults_and_search_queries_seeded(repo):
    assert len(repo.list_search_queries()) == 10
    assert len(repo.list_search_queries(only_enabled=True)) == 10
    snap_settings = repo.get_all_settings()
    assert snap_settings["min_salary"] == "50000"
    assert snap_settings["search_interval_minutes"] == "30"
    assert snap_settings["daily_application_limit"] == "15"
    assert snap_settings["automation_mode"] == "test"
    assert snap_settings["live_mode_confirmed"] == "false"


def test_search_queries_crud(repo):
    queries = repo.list_search_queries()
    first = queries[0]
    updated = repo.update_search_query(first.id, query="новая поддержка", enabled=False)
    assert updated.query == "новая поддержка"
    assert updated.enabled is False
    assert repo.update_search_query(99999, query="x") is None

    added = repo.add_search_query("Тестировщик", "тестировщик")
    assert added.query == "тестировщик"
    assert len(repo.list_search_queries()) == 11
    try:
        repo.add_search_query("Тестировщик", "дубль")
        assert False, "ожидалась ошибка дубликата направления"
    except ValueError:
        pass
    assert repo.delete_search_query(added.id) is True
    assert repo.delete_search_query(added.id) is False
    repo.reset_search_queries()
    assert len(repo.list_search_queries()) == 10


def test_vacancy_unique_by_hh_id(repo, make_vacancy):
    vacancy = make_vacancy(hh_id="777", title="Первое название")
    stored, created = repo.insert_vacancy_if_new(vacancy)
    assert created is True
    assert stored.id is not None
    assert stored.salary.from_ == 60000
    assert stored.work_formats == ["REMOTE"]

    duplicate = make_vacancy(hh_id="777", title="Другое название")
    stored_again, created_again = repo.insert_vacancy_if_new(duplicate)
    assert created_again is False
    assert stored_again.id == stored.id
    assert stored_again.title == "Первое название"  # существующие данные не перезаписываются
    assert repo.count_vacancies() == 1


def test_update_vacancy_details_and_preserve_rss_salary(repo, make_vacancy):
    vacancy = make_vacancy(hh_id="778")
    stored, _ = repo.insert_vacancy_if_new(vacancy)
    details = VacancyDetails(
        title="Специалист поддержки (обновлено)",
        employer="Контур",
        region="Екатеринбург",
        area_id="3",
        country_code="RU",
        address="Екатеринбург, ул. Гоголя, 44",
        description="Полное описание вакансии",
        description_html="<p>Полное описание вакансии</p>",
        salary=Salary(),  # на странице зарплата не указана — сохраняем зарплату из RSS
        work_formats=["REMOTE"],
        work_schedule="remote",
        experience="noExperience",
        employment="FULL",
        key_skills=["Техническая поддержка"],
        response_letter_required=True,
    )
    updated = repo.update_vacancy_details(stored.id, details)
    assert updated.details_loaded is True
    assert updated.title == "Специалист поддержки (обновлено)"
    assert updated.employer == "Контур"
    assert updated.region == "Екатеринбург"
    assert updated.area_id == "3"
    assert updated.salary.from_ == 60000  # сохранено из RSS
    assert updated.description == "Полное описание вакансии"
    assert updated.work_formats == ["REMOTE"]
    assert updated.experience == "noExperience"
    assert updated.key_skills == ["Техническая поддержка"]
    assert updated.response_letter_required is True


def test_detail_failures_and_requeue(repo, make_vacancy):
    stored, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="779", details_loaded=False))
    assert len(repo.get_vacancies_pending_details(limit=10, retry_limit=3)) == 1
    attempts, status = repo.register_detail_failure(stored.id, retry_limit=3)
    assert (attempts, status) == (1, "new")
    assert len(repo.get_vacancies_pending_details(limit=10, retry_limit=3)) == 1
    attempts, status = repo.register_detail_failure(stored.id, retry_limit=3)
    assert (attempts, status) == (2, "new")
    attempts, status = repo.register_detail_failure(stored.id, retry_limit=3)
    assert (attempts, status) == (3, "details_failed")
    assert repo.get_vacancies_pending_details(limit=10, retry_limit=3) == []
    requeued = repo.requeue_vacancy(stored.id)
    assert requeued.detail_attempts == 0
    assert requeued.status == "new"
    assert len(repo.get_vacancies_pending_details(limit=10, retry_limit=3)) == 1


def test_evaluation_upsert_and_manual_decision(repo, make_vacancy):
    stored, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="780"))
    evaluation = Evaluation(
        vacancy_id=stored.id,
        score=72.5,
        decision=Decision.NEEDS_REVIEW.value,
        reasons=["Причина 1"],
        matched_skills=["Навык A"],
        missing_skills=["Навык B"],
        hard_reject_reasons=[],
        requires_review=True,
        details={"components": {}},
    )
    saved = repo.save_evaluation(evaluation)
    assert saved.id is not None
    assert saved.score == 72.5
    assert saved.reasons == ["Причина 1"]
    assert saved.matched_skills == ["Навык A"]
    assert saved.missing_skills == ["Навык B"]

    loaded = repo.get_evaluation_by_vacancy(stored.id)
    assert loaded.decision == Decision.NEEDS_REVIEW.value
    assert loaded.requires_review is True

    updated = repo.update_evaluation_decision(
        stored.id, Decision.SUITABLE.value, "Одобрено владельцем вручную"
    )
    assert updated.decision == Decision.SUITABLE.value
    assert updated.requires_review is False
    assert "Одобрено владельцем вручную" in updated.reasons
    assert updated.details["manual_decision"]["decision"] == "suitable"

    # Повторное сохранение оценки обновляет ту же запись (UNIQUE vacancy_id).
    second = Evaluation(vacancy_id=stored.id, score=80.0, decision=Decision.SUITABLE.value)
    repo.save_evaluation(second)
    all_rows = repo.count_evaluations_by_decision()
    assert all_rows == {Decision.SUITABLE.value: 1}
    assert repo.get_evaluation_by_vacancy(stored.id).score == 80.0


def test_requeue_stale_evaluations_only_touches_safe_vacancies(repo, make_vacancy):
    v1, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="811"))
    repo.save_evaluation(
        Evaluation(vacancy_id=v1.id, score=72.5, decision=Decision.SUITABLE.value, evaluator="rule_based_v1")
    )
    repo.create_prepared_application(v1.id, "811", "Старое письмо", mode="test")
    repo.mark_vacancy_processed(v1.id)

    v2, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="812"))
    repo.save_evaluation(
        Evaluation(vacancy_id=v2.id, score=80.0, decision=Decision.SUITABLE.value, evaluator="rule_based_v1")
    )
    app2, _ = repo.create_prepared_application(v2.id, "812", "Отправленное письмо", mode="live")
    repo.mark_application_sent(app2.id, "2026-12-24T11:00:00+03:00", None)
    repo.mark_vacancy_processed(v2.id)

    v3, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="813"))
    repo.save_evaluation(
        Evaluation(vacancy_id=v3.id, score=75.0, decision=Decision.SUITABLE.value, evaluator="rule_based_v4")
    )
    repo.mark_vacancy_processed(v3.id)

    requeued = repo.requeue_stale_evaluations("rule_based_v4")
    assert requeued == [v1.id]

    v1_after = repo.get_vacancy_by_id(v1.id)
    assert v1_after.status == "new"
    assert repo.get_evaluation_by_vacancy(v1.id) is None
    assert repo.get_application_by_vacancy(v1.id) is None

    # Вакансия с отправленным откликом и вакансия с актуальной оценкой не тронуты.
    assert repo.get_vacancy_by_id(v2.id).status == "processed"
    assert repo.get_evaluation_by_vacancy(v2.id).evaluator == "rule_based_v1"
    assert repo.get_application_by_vacancy(v2.id).status == ApplicationStatus.SENT.value
    assert repo.get_vacancy_by_id(v3.id).status == "processed"
    assert repo.get_evaluation_by_vacancy(v3.id).score == 75.0
    assert repo.requeue_stale_evaluations("rule_based_v4") == []


def test_list_suitable_vacancies_excludes_not_suitable(repo, make_vacancy):
    for index, decision in enumerate(
        [Decision.SUITABLE.value, Decision.NEEDS_REVIEW.value, Decision.NOT_SUITABLE.value]
    ):
        vacancy, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id=f"78{index}", title=f"V{index}"))
        repo.save_evaluation(
            Evaluation(vacancy_id=vacancy.id, score=70.0 - index, decision=decision)
        )
    suitable = repo.list_suitable_vacancies(limit=10)
    assert {evaluation.decision for _, evaluation in suitable} == {
        Decision.SUITABLE.value,
        Decision.NEEDS_REVIEW.value,
    }
    assert len(suitable) == 2


def test_applications_unique_per_vacancy(repo, make_vacancy):
    vacancy, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="790"))
    app, created = repo.create_prepared_application(vacancy.id, "790", "Письмо 1", mode="test")
    assert created is True
    assert app.status == ApplicationStatus.PREPARED.value
    assert app.cover_letter == "Письмо 1"

    same, created_again = repo.create_prepared_application(vacancy.id, "790", "Письмо 1", mode="test")
    assert created_again is False
    assert same.id == app.id

    updated, created_third = repo.create_prepared_application(vacancy.id, "790", "Письмо 2", mode="live", resume_id="r1")
    assert created_third is False
    assert updated.id == app.id
    assert updated.cover_letter == "Письмо 2"
    assert updated.mode == "live"
    assert repo.get_application_by_hh_id("790").id == app.id
    assert len(repo.list_applications_with_vacancies()) == 1


def test_sent_application_cannot_be_overwritten_or_deleted(repo, make_vacancy):
    vacancy, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="791"))
    app, _ = repo.create_prepared_application(vacancy.id, "791", "Письмо")
    sent = repo.mark_application_sent(app.id, "2026-12-24T11:00:00+03:00", "https://api.hh.ru/negotiations/1")
    assert sent.status == ApplicationStatus.SENT.value
    assert sent.sent_at == "2026-12-24T11:00:00+03:00"
    assert repo.count_sent_on_date("2026-12-24") == 1
    assert repo.count_sent_on_date("2026-12-25") == 0

    again, created = repo.create_prepared_application(vacancy.id, "791", "Другое письмо")
    assert created is False
    assert again.status == ApplicationStatus.SENT.value
    assert again.cover_letter == "Письмо"
    assert repo.delete_prepared_application(vacancy.id) is False
    assert repo.get_application_by_vacancy(vacancy.id).status == ApplicationStatus.SENT.value


def test_application_failure_retry_flags(repo, make_vacancy):
    vacancy, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="792"))
    app, _ = repo.create_prepared_application(vacancy.id, "792", "Письмо")
    failed = repo.mark_application_failed(app.id, "network_error: timeout", error_code="network_error", retryable=True, max_attempts=2)
    assert failed.status == ApplicationStatus.FAILED.value
    assert failed.attempts == 1
    assert failed.retryable is True
    failed_again = repo.mark_application_failed(app.id, "timeout again", error_code="network_error", retryable=True, max_attempts=2)
    assert failed_again.attempts == 2
    assert failed_again.retryable is False  # попытки исчерпаны


def test_logs_are_sanitized_and_filtered(repo):
    repo.add_log("INFO", "event_one", "Первое событие")
    repo.add_log(
        "ERROR",
        "event_two",
        "Ошибка с деталями",
        vacancy_hh_id="123",
        details={"access_token": "secret-token-value", "nested": {"password": "pwd", "ok": 1}},
    )
    logs = repo.list_logs(limit=10)
    assert len(logs) == 2
    assert logs[0].event == "event_two"
    assert logs[0].details["access_token"] == "***"
    assert logs[0].details["nested"]["password"] == "***"
    assert logs[0].details["nested"]["ok"] == 1
    errors = repo.list_logs(errors_only=True)
    assert len(errors) == 1
    assert repo.count_logs("ERROR") == 1
    assert repo.count_logs() == 2


def test_stats(repo, make_vacancy):
    v1, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="801", found_at="2026-12-24T09:00:00+03:00"))
    v2, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="802", found_at="2026-12-24T09:10:00+03:00"))
    repo.save_evaluation(Evaluation(vacancy_id=v1.id, score=80.0, decision=Decision.SUITABLE.value))
    repo.save_evaluation(Evaluation(vacancy_id=v2.id, score=40.0, decision=Decision.NOT_SUITABLE.value))
    app, _ = repo.create_prepared_application(v1.id, "801", "Письмо")
    repo.mark_application_sent(app.id, "2026-12-24T11:00:00+03:00", None)
    repo.mark_vacancy_processed(v1.id)
    repo.add_log("ERROR", "err", "Ошибка")

    stats = repo.get_stats(day="2026-12-24")
    assert stats["vacancies_total"] == 2
    assert stats["vacancies_processed"] == 1
    assert stats["evaluations_total"] == 2
    assert stats["suitable"] == 1
    assert stats["not_suitable"] == 1
    assert stats["suitable_today"] == 1
    assert stats["applications_sent_today"] == 1
    assert stats["applications_sent_total"] == 1
    assert stats["logs_errors"] == 1
    assert stats["today"] == "2026-12-24"
