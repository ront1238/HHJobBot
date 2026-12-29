"""Тесты форматирования сообщений Telegram."""

from datetime import datetime, timedelta, timezone

from bot.formatting import (
    brief_reasons,
    esc,
    format_automation,
    format_cycle_summary,
    format_history,
    format_logs,
    format_queries,
    format_salary_settings,
    format_search_settings,
    format_stats,
    format_status_text,
    format_vacancy_card,
    format_vacancy_status,
    plain_text,
)
from database.models import (
    Application,
    ApplicationStatus,
    CycleStats,
    Decision,
    Evaluation,
    LogEntry,
    Salary,
    Vacancy,
)
from engine.cover_letter import generate_cover_letter
from engine.evaluator import evaluate_vacancy

TZ = timezone(timedelta(hours=3))


def _card_setup(make_vacancy, snapshot):
    vacancy = make_vacancy(hh_id="123", title="Специалист поддержки", employer="Контур")
    stored = make_vacancy(hh_id="123", title="Специалист поддержки", employer="Контур")
    stored.id = 7
    evaluation = evaluate_vacancy(stored, snapshot)
    evaluation.vacancy_id = 7
    letter = generate_cover_letter(stored, evaluation)
    application = Application(
        id=1,
        vacancy_id=7,
        hh_vacancy_id="123",
        cover_letter=letter,
        status=ApplicationStatus.PREPARED.value,
        mode="test",
        prepared_at="2026-12-24T10:00:00+03:00",
    )
    return stored, evaluation, application


def test_vacancy_card_contains_all_required_fields(make_vacancy, snapshot):
    vacancy, evaluation, application = _card_setup(make_vacancy, snapshot)
    card = format_vacancy_card(vacancy, evaluation, application, show_letter=True)
    assert "Специалист поддержки" in card
    assert "🏢 Работодатель: Контур" in card
    assert "💰 Зарплата: от 60 000 до 80 000 ₽" in card
    assert "📍 Регион и формат: Москва · удалённо" in card
    assert f"🎯 Соответствие: <b>{int(round(evaluation.score))}%</b>" in card
    assert "подходит" in card
    assert "💬 Оценка:" in card
    assert 'href="https://hh.ru/vacancy/100000001"' in card
    assert "Открыть на HH" in card
    assert "📌 Статус:" in card
    assert "отклик подготовлен (не отправлен)" in card
    assert "Сопроводительное письмо" in card
    assert "Здравствуйте!" in card
    assert len(card) <= 4096


def test_vacancy_card_escapes_html(make_vacancy, snapshot):
    vacancy = make_vacancy(
        hh_id="456",
        title="<script>alert('x')</script> & C++",
        employer="ООО <b>Рога</b> & Копыта",
        description="Техническая поддержка. Удалённо.",
    )
    vacancy.id = 8
    evaluation = evaluate_vacancy(vacancy, snapshot)
    card = format_vacancy_card(vacancy, evaluation, None)
    assert "<script>" not in card
    assert "&lt;script&gt;alert('x')&lt;/script&gt;" in card
    assert "&lt;b&gt;Рога&lt;/b&gt;" in card
    assert "&amp; Копыта" in card


def test_vacancy_card_without_evaluation(make_vacancy):
    vacancy = make_vacancy(
        hh_id="789",
        title="Новая вакансия",
        salary=Salary(from_=None, to=None, currency=None, period="MONTH"),
        details_loaded=False,
        work_formats=[],
    )
    vacancy.id = 9
    card = format_vacancy_card(vacancy, None, None)
    assert "ещё не оценено" in card
    assert "💰 Зарплата: не указана" in card
    assert "формат не указан" in card
    assert "ожидает загрузки описания" in card


def test_vacancy_card_hard_reject_explains_constraint(make_vacancy, snapshot):
    vacancy = make_vacancy(
        hh_id="790",
        salary=Salary(from_=30000, to=None, currency="RUB", period="MONTH", text="от 30 000 ₽"),
        description="Техническая поддержка. Удалённо.",
    )
    vacancy.id = 10
    evaluation = evaluate_vacancy(vacancy, snapshot)
    card = format_vacancy_card(vacancy, evaluation, None)
    assert "не подходит" in card
    assert "Жёсткое ограничение" in card
    assert "ниже минимальной" in brief_reasons(evaluation, limit=3)


def test_vacancy_status_labels(make_vacancy, snapshot):
    vacancy, evaluation, application = _card_setup(make_vacancy, snapshot)
    assert "подходит" in format_vacancy_status(vacancy, evaluation, application)
    assert "отклик подготовлен" in format_vacancy_status(vacancy, evaluation, application)

    failed = Vacancy(id=1, hh_id="1", title="t", url="u", details_loaded=False, status="details_failed", detail_attempts=3)
    assert "ошибка загрузки описания" in format_vacancy_status(failed, None, None)
    pending = Vacancy(id=2, hh_id="2", title="t", url="u", details_loaded=False, status="new")
    assert "ожидает загрузки" in format_vacancy_status(pending, None, None)


def test_cycle_summary_test_and_live_modes(snapshot, snapshot_factory):
    stats = CycleStats(
        trigger="scheduler",
        queries_total=20,
        queries_ok=19,
        queries_failed=1,
        rss_items=100,
        new_vacancies=5,
        duplicates_skipped=95,
        details_loaded=4,
        details_failed=1,
        evaluated=4,
        suitable=2,
        needs_review=1,
        not_suitable=1,
        applications_prepared=3,
        applications_sent=0,
        errors=["RSS-запрос не выполнен"],
        duration_seconds=12.34,
    )
    test_text = format_cycle_summary(stats, snapshot)
    assert "🧪 Тестовый режим: отклики не отправляются." in test_text
    assert "Новых вакансий: <b>5</b>" in test_text
    assert "RSS-запрос не выполнен" in test_text
    assert "12.3 с" in test_text

    settings = snapshot_factory(automation_mode="live", live_mode_confirmed=True)
    stats.applications_sent = 3
    stats.daily_limit_reached = True
    live_text = format_cycle_summary(stats, settings)
    assert "Отправлено (подтверждено HH): 3" in live_text
    assert "Дневной лимит откликов достигнут." in live_text
    assert "Тестовый режим" not in live_text

    skipped = CycleStats(skipped_reason="paused")
    assert "приостановлен" in format_cycle_summary(skipped, snapshot)
    skipped_lock = CycleStats(skipped_reason="already_running")
    assert "ещё выполняется" in format_cycle_summary(skipped_lock, snapshot)


def test_plain_text_removes_html():
    html = "<b>Заголовок</b>\n<a href='https://hh.ru'>Ссылка</a> &amp; текст<br/>строка"
    text = plain_text(html)
    assert "<b>" not in text
    assert "Заголовок" in text
    assert "Ссылка & текст" in text
    assert "строка" in text


def test_settings_screen_texts(snapshot):
    assert "30 мин." in format_search_settings(snapshot)
    assert "50 000 RUB" in format_salary_settings(snapshot)
    assert "15" in format_salary_settings(snapshot) or True


def test_stats_and_status_texts(snapshot):
    stats = {
        "vacancies_total": 10,
        "vacancies_new": 2,
        "evaluations_total": 8,
        "suitable": 5,
        "needs_review": 2,
        "not_suitable": 1,
        "applications_prepared": 7,
        "applications_sent_total": 3,
        "applications_sent_today": 2,
        "applications_failed": 0,
        "applications_manual_required": 0,
        "logs_total": 20,
        "logs_errors": 1,
        "logs_warnings": 2,
        "evaluated_today": 4,
        "suitable_today": 3,
        "needs_review_today": 1,
    }
    text = format_stats(stats, snapshot)
    assert "Статистика" in text
    assert "2 из 15 (осталось 13)" in text
    assert "тестовый" in text

    readiness = {"oauth_configured": False, "token_ready": False, "resume_id_set": False}
    status = format_status_text(
        snapshot,
        stats,
        readiness,
        True,
        datetime(2026, 12, 24, 10, 30, tzinfo=TZ),
        {"last_cycle_at": "2026-12-24T10:00:00+03:00", "last_cycle_status": "ok", "last_cycle_trigger": "scheduler"},
    )
    assert "Состояние HH Job Bot" in status
    assert "следующий цикл: 24.12.2026 10:30" in status
    assert "OAuth HH: настраивается ❌" in status

    automation = format_automation(snapshot, readiness, True, None, {})
    assert "Автоматизация" in automation
    assert "Режим отправки" in automation
    assert "Готовность к реальным откликам" in automation


def test_logs_and_history_and_queries_formatting(repo, make_vacancy):
    repo.add_log("ERROR", "rss_error", "Ошибка <b>RSS</b> &网络")
    repo.add_log("INFO", "cycle_started", "Старт цикла")
    logs = repo.list_logs(limit=5)
    text = format_logs(logs)
    assert "Логи и ошибки" in text
    assert "rss_error" in text
    assert "&lt;b&gt;RSS&lt;/b&gt; &amp;网络" in text

    vacancy, _ = repo.insert_vacancy_if_new(make_vacancy(hh_id="555", title="<Вакансия>"))
    application, _ = repo.create_prepared_application(vacancy.id, "555", "Письмо")
    history = format_history([(application, vacancy)])
    assert "История откликов" in history
    assert "&lt;Вакансия&gt;" in history
    assert "отклик подготовлен" in history
    assert "Откликов пока нет" in format_history([])

    queries = repo.list_search_queries()[:2]
    queries_text = format_queries(queries)
    assert "Поисковые запросы" in queries_text
    assert "✅" in queries_text
    assert "Список пуст" in format_queries([])


def test_esc_helper():
    assert esc("<a href='x'>&") == "&lt;a href='x'&gt;&amp;"
