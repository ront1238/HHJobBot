"""Тесты слоя Telegram: middleware, клавиатуры, обработчики (без реального Telegram)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.app import build_app_context
from bot.handlers import common as common_handlers
from bot.handlers import settings as settings_handlers
from bot.handlers import vacancies as vacancies_handlers
from bot.handlers.helpers import show_callback
from bot.middlewares.access import AccessMiddleware
from bot.middlewares.errors import ErrorsMiddleware
from bot.middlewares.inject import InjectMiddleware
from bot.keyboards import main as keyboards
from config.settings import EnvConfig
from engine.notifications import CollectingNotifier


class FakeState:
    def __init__(self):
        self.cleared = 0
        self.state = None
        self.data = {}

    async def clear(self):
        self.cleared += 1
        self.state = None
        self.data = {}

    async def set_state(self, state):
        self.state = state

    async def set_data(self, data):
        self.data = dict(data)

    async def get_data(self):
        return dict(self.data)


class FakeMessage:
    def __init__(self, text="", user_id=1001):
        self.text = text
        self.from_user = SimpleNamespace(id=user_id)
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append((text, kwargs))


class FakeCallback:
    def __init__(self, data="", user_id=1001):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock())
        self.bot = None
        self.answers = []

    async def answer(self, text=None, show_alert=False, **kwargs):
        self.answers.append((text, show_alert))


class StubScheduler:
    def __init__(self):
        self.running = False
        self.reschedule_calls = 0
        self.trigger_calls = 0

    def next_run_time(self):
        return None

    def reschedule(self):
        self.reschedule_calls += 1
        return None

    def trigger_now(self):
        self.trigger_calls += 1
        return True

    def shutdown(self, wait=False):
        return None


@pytest.fixture
def app(tmp_path):
    env = EnvConfig(
        telegram_bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
        telegram_owner_id=1001,
        database_path=tmp_path / "bot.db",
        logs_dir=tmp_path / "logs",
        env_path=tmp_path / ".env",
    )
    scheduler = StubScheduler()
    context = build_app_context(
        env,
        CollectingNotifier(),
        start_scheduler=False,
        scheduler=scheduler,
    )
    context.scheduler = scheduler  # StubScheduler
    return context


# ------------------------------------------------------------------ middleware
def test_access_middleware_allows_owner():
    calls = []

    async def handler(event, data):
        calls.append("called")
        return "ok"

    middleware = AccessMiddleware(1001)
    event = FakeMessage("hi", user_id=1001)
    result = asyncio.run(middleware(handler, event, {"event_from_user": event.from_user}))
    assert result == "ok"
    assert calls == ["called"]


def test_access_middleware_blocks_other_users():
    calls = []

    async def handler(event, data):
        calls.append("called")
        return "ok"

    middleware = AccessMiddleware(1001)
    event = FakeMessage("hi", user_id=999)
    result = asyncio.run(middleware(handler, event, {"event_from_user": event.from_user}))
    assert result is None
    assert calls == []
    assert event.answers
    assert "ограничен" in event.answers[0][0].lower()

    callback = FakeCallback("menu:main", user_id=999)
    asyncio.run(middleware(handler, callback, {"event_from_user": callback.from_user}))
    assert calls == []
    assert callback.answers == [("⛔ Доступ ограничен владельцем бота.", True)]


def test_access_middleware_blocks_missing_user():
    calls = []

    async def handler(event, data):
        calls.append("called")

    middleware = AccessMiddleware(1001)
    event = FakeMessage("hi")
    event.from_user = None
    asyncio.run(middleware(handler, event, {}))
    assert calls == []


def test_inject_middleware_adds_app():
    app_obj = object()
    received = {}

    async def handler(event, data):
        received["app"] = data.get("app")
        return 42

    middleware = InjectMiddleware(app_obj)
    result = asyncio.run(middleware(handler, FakeMessage(), {}))
    assert result == 42
    assert received["app"] is app_obj


def test_errors_middleware_catches_and_logs(app):
    async def failing_handler(event, data):
        raise RuntimeError("boom")

    middleware = ErrorsMiddleware()
    event = FakeMessage()
    result = asyncio.run(middleware(failing_handler, event, {"app": app}))
    assert result is None
    assert event.answers
    assert "ошибка" in event.answers[0][0].lower()
    logs = app.repo.list_logs(limit=5)
    assert any(log.event == "telegram_handler_error" and "boom" in log.message for log in logs)


def test_errors_middleware_passes_through_normal_result():
    async def ok_handler(event, data):
        return "fine"

    middleware = ErrorsMiddleware()
    assert asyncio.run(middleware(ok_handler, FakeMessage(), {})) == "fine"


# ------------------------------------------------------------------ keyboards
def _all_callback_data(markup):
    data = []
    for row in markup.inline_keyboard:
        for button in row:
            if button.callback_data:
                data.append(button.callback_data)
    return data


def test_keyboards_callback_data_fits_telegram_limit(make_vacancy, snapshot):
    vacancy = make_vacancy(hh_id="42")
    vacancy.id = 42
    evaluation = SimpleNamespace(decision="needs_review", score=75.0)
    application = SimpleNamespace(
        status="prepared", retryable=True, attempts=1, hh_negotiation_url=None
    )
    markups = [
        keyboards.main_menu_kb(),
        keyboards.back_kb("menu:suitable"),
        keyboards.cancel_kb(),
        keyboards.notification_vacancy_kb(vacancy),
        keyboards.vacancies_list_kb([(vacancy, evaluation)], "menu:main"),
        keyboards.vacancy_actions_kb(vacancy, evaluation, application, snapshot),
        keyboards.history_kb([(application, vacancy)]),
        keyboards.search_settings_kb(snapshot),
        keyboards.queries_kb(app_queries(snapshot)),
        keyboards.salary_kb(snapshot),
        keyboards.currency_kb("RUB"),
        keyboards.limit_kb(snapshot),
        keyboards.automation_kb(snapshot, {"ready_for_live": False}),
        keyboards.confirm_live_kb(),
        keyboards.not_ready_live_kb({"resume_id_set": False}),
        keyboards.oauth_kb(),
        keyboards.templates_kb(),
        keyboards.logs_kb(),
        keyboards.query_card_kb(SimpleNamespace(id=1, enabled=True)),
        keyboards.query_card_kb(SimpleNamespace(id=12345, enabled=False)),
    ]
    for markup in markups:
        values = _all_callback_data(markup)
        assert values, "клавиатура не должна быть пустой"
        for value in values:
            assert len(value.encode("utf-8")) <= 64, value


def app_queries(snapshot):
    from database.models import SearchQuery

    return [
        SearchQuery(id=1, direction="Специалист технической поддержки", query="поддержка", enabled=True),
        SearchQuery(id=2, direction="Модератор сообществ", query="модератор", enabled=False),
    ]


def test_main_menu_keyboard_has_all_sections():
    values = _all_callback_data(keyboards.main_menu_kb())
    for expected in (
        "menu:stats",
        "menu:new",
        "menu:suitable",
        "menu:history",
        "menu:search",
        "menu:salary",
        "menu:limit",
        "menu:automation",
        "menu:logs",
    ):
        assert expected in values


def test_vacancy_actions_keyboard_respects_statuses(make_vacancy, snapshot):
    vacancy = make_vacancy(hh_id="42")
    vacancy.id = 42

    def actions(evaluation, application):
        markup = keyboards.vacancy_actions_kb(vacancy, evaluation, application, snapshot)
        return _all_callback_data(markup)

    review = SimpleNamespace(decision="needs_review")
    assert "vac:approve:42" in actions(review, None)
    assert "vac:reject:42" in actions(review, None)

    suitable = SimpleNamespace(decision="suitable")
    assert "vac:prepare:42" in actions(suitable, None)
    prepared = SimpleNamespace(status="prepared", retryable=False, attempts=0, hh_negotiation_url=None)
    assert "vac:send:42" in actions(suitable, prepared)
    sent = SimpleNamespace(status="sent", retryable=False, attempts=0, hh_negotiation_url=None)
    values = actions(suitable, sent)
    assert "vac:send:42" not in values
    assert "vac:reject:42" not in values
    failed_retryable = SimpleNamespace(status="failed", retryable=True, attempts=1, hh_negotiation_url=None)
    assert "vac:send:42" in actions(suitable, failed_retryable)
    failed_exhausted = SimpleNamespace(status="failed", retryable=False, attempts=2, hh_negotiation_url=None)
    assert "vac:send:42" not in actions(suitable, failed_exhausted)
    manual = SimpleNamespace(
        status="manual_required", retryable=False, attempts=1, hh_negotiation_url="https://example.test/apply"
    )
    markup = keyboards.vacancy_actions_kb(vacancy, suitable, manual, snapshot)
    urls = [b.url for row in markup.inline_keyboard for b in row if b.url]
    assert urls == ["https://example.test/apply"]

    not_suitable = SimpleNamespace(decision="not_suitable")
    assert "vac:approve:42" not in actions(not_suitable, None)


# ------------------------------------------------------------------- handlers
def test_cmd_start_and_help(app):
    state = FakeState()
    message = FakeMessage("/start")
    asyncio.run(common_handlers.cmd_start(message, state, app))
    assert "HH Job Bot" in message.answers[0][0]
    assert state.cleared == 1
    help_msg = FakeMessage("/help")
    asyncio.run(common_handlers.cmd_help(help_msg, FakeState(), app))
    text = help_msg.answers[0][0]
    for command in ("/status", "/stats", "/vacancies", "/settings", "/pause", "/resume", "/help"):
        assert command in text


def test_cmd_pause_resume_and_status(app):
    state = FakeState()
    asyncio.run(common_handlers.cmd_pause(FakeMessage("/pause"), state, app))
    assert app.settings.snapshot().search_paused is True
    asyncio.run(common_handlers.cmd_resume(FakeMessage("/resume"), state, app))
    assert app.settings.snapshot().search_paused is False

    status_message = FakeMessage("/status")
    asyncio.run(common_handlers.cmd_status(status_message, FakeState(), app))
    text = status_message.answers[0][0]
    assert "Состояние HH Job Bot" in text
    assert "тестовый" in text
    assert "OAuth HH" in text


def test_cmd_stats_and_logs(app):
    status_message = FakeMessage("/stats")
    asyncio.run(common_handlers.cmd_stats(status_message, FakeState(), app))
    assert "Статистика" in status_message.answers[0][0]

    logs_message = FakeMessage("/logs")
    asyncio.run(common_handlers.cmd_logs(logs_message, FakeState(), app))
    assert "Логи и ошибки" in logs_message.answers[0][0]


def test_cmd_vacancies_empty_and_filled(app, make_vacancy, settings_service):
    message = FakeMessage("/vacancies")
    asyncio.run(vacancies_handlers.cmd_vacancies(message, FakeState(), app))
    assert "Пока нет" in message.answers[0][0] or "пока нет" in message.answers[0][0].lower()

    vacancy, _ = app.repo.insert_vacancy_if_new(make_vacancy(hh_id="101", title="Поддержка"))
    evaluation = evaluate(app, vacancy)
    app.repo.save_evaluation(evaluation)
    message2 = FakeMessage("/vacancies")
    asyncio.run(vacancies_handlers.cmd_vacancies(message2, FakeState(), app))
    text, kwargs = message2.answers[0]
    assert "Последние подходящие вакансии" in text
    assert "Поддержка" in text
    assert kwargs.get("reply_markup") is not None


def evaluate(app, vacancy):
    from engine.evaluator import evaluate_vacancy

    evaluation = evaluate_vacancy(vacancy, app.settings.snapshot())
    evaluation.vacancy_id = vacancy.id
    return evaluation


def test_callback_menu_automation_and_not_ready_live(app):
    callback = FakeCallback("menu:automation")
    state = FakeState()
    asyncio.run(settings_handlers.cb_menu_automation(callback, state, app))
    assert state.cleared == 1
    callback.message.edit_text.assert_awaited()
    text = callback.message.edit_text.await_args.kwargs["text"]
    assert "Автоматизация" in text

    live_callback = FakeCallback("auto:live")
    asyncio.run(settings_handlers.cb_auto_live(live_callback, FakeState(), app))
    text = live_callback.message.edit_text.await_args.kwargs["text"]
    assert "Реальный режим пока недоступен" in text


def test_callback_auto_run_and_pause_resume(app):
    callback = FakeCallback("auto:run")
    asyncio.run(settings_handlers.cb_auto_run(callback, FakeState(), app))
    assert app.scheduler.trigger_calls == 1
    assert callback.answers

    pause_callback = FakeCallback("auto:pause")
    asyncio.run(settings_handlers.cb_auto_pause(pause_callback, FakeState(), app))
    assert app.settings.snapshot().search_paused is True
    resume_callback = FakeCallback("auto:resume")
    asyncio.run(settings_handlers.cb_auto_resume(resume_callback, FakeState(), app))
    assert app.settings.snapshot().search_paused is False


def test_live_mode_requires_confirmation_through_handlers(app):
    # Без OAuth/резюме подтверждение отклоняется.
    confirm = FakeCallback("auto:live_confirm")
    asyncio.run(settings_handlers.cb_auto_live_confirm(confirm, FakeState(), app))
    assert app.settings.snapshot().is_live_active is False
    assert confirm.answers
    assert "OAuth" in confirm.answers[0][0] or "резюме" in confirm.answers[0][0]

    # Имитируем готовность OAuth (в тестах без сети) и включаем через подтверждение.
    app.application_manager.oauth = SimpleNamespace(
        configured=True,
        has_access_token=True,
        has_refresh_token=True,
        token_ready=True,
    )
    app.application_manager.sender = SimpleNamespace()
    app.settings.set_resume_id("resume-1")
    live_callback = FakeCallback("auto:live")
    asyncio.run(settings_handlers.cb_auto_live(live_callback, FakeState(), app))
    live_text = live_callback.message.edit_text.await_args.kwargs["text"]
    assert "Подтверждение реальной отправки" in live_text

    # До нажатия подтверждения режим остаётся тестовым.
    assert app.settings.snapshot().is_live_active is False

    confirm2 = FakeCallback("auto:live_confirm")
    asyncio.run(settings_handlers.cb_auto_live_confirm(confirm2, FakeState(), app))
    assert app.settings.snapshot().is_live_active is True

    test_callback = FakeCallback("auto:test")
    asyncio.run(settings_handlers.cb_auto_test(test_callback, FakeState(), app))
    assert app.settings.snapshot().is_live_active is False


def test_fsm_edit_min_salary_valid_and_invalid(app):
    state = FakeState()
    state.state = settings_handlers.EditSetting.waiting
    state.data = {"key": "min_salary"}

    bad = FakeMessage("abc")
    asyncio.run(settings_handlers.process_edit_input(bad, state, app))
    assert "❌" in bad.answers[0][0]
    assert state.cleared == 0  # состояние сохраняется для повторной попытки
    assert app.settings.snapshot().min_salary == 50000

    good = FakeMessage("65 000")
    asyncio.run(settings_handlers.process_edit_input(good, state, app))
    assert app.settings.snapshot().min_salary == 65000
    assert state.cleared == 1
    assert "Настройки зарплаты" in good.answers[0][0]


def test_fsm_edit_interval_reschedules_scheduler(app):
    state = FakeState()
    state.state = settings_handlers.EditSetting.waiting
    state.data = {"key": "interval"}
    message = FakeMessage("45")
    asyncio.run(settings_handlers.process_edit_input(message, state, app))
    assert app.settings.snapshot().search_interval_minutes == 45
    assert app.scheduler.reschedule_calls == 1
    assert "Настройки поиска" in message.answers[0][0]


def test_fsm_add_query_and_edit_query(app):
    state = FakeState()
    state.data = {"key": "add_query"}
    message = FakeMessage("Тестировщик ПО | тестировщик qa")
    asyncio.run(settings_handlers.process_edit_input(message, state, app))
    assert any(q.direction == "Тестировщик ПО" for q in app.repo.list_search_queries())
    assert state.cleared == 1
    assert "Поисковые запросы" in message.answers[0][0]

    state2 = FakeState()
    state2.data = {"key": "add_query"}
    bad = FakeMessage("без разделителя")
    asyncio.run(settings_handlers.process_edit_input(bad, state2, app))
    assert "❌" in bad.answers[0][0]
    assert state2.cleared == 0

    query = [q for q in app.repo.list_search_queries() if q.direction == "Тестировщик ПО"][0]
    state3 = FakeState()
    state3.data = {"key": f"query_{query.id}"}
    edit_msg = FakeMessage("qa engineer")
    asyncio.run(settings_handlers.process_edit_input(edit_msg, state3, app))
    assert app.repo.get_search_query(query.id).query == "qa engineer"


def test_fsm_edit_template_rejects_invalid_and_accepts_valid(app):
    state = FakeState()
    state.data = {"key": "template_ru"}
    bad = FakeMessage("Текст без плейсхолдеров")
    asyncio.run(settings_handlers.process_edit_input(bad, state, app))
    assert "❌" in bad.answers[0][0]
    assert state.cleared == 0

    good = FakeMessage("Здравствуйте!\n{intro}\n{skills}")
    asyncio.run(settings_handlers.process_edit_input(good, state, app))
    assert app.settings.snapshot().template_ru == "Здравствуйте!\n{intro}\n{skills}"
    assert state.cleared == 1
    assert "Шаблоны сопроводительных писем" in good.answers[0][0]


def test_fsm_resume_id_and_command_cancel(app):
    state = FakeState()
    state.data = {"key": "resume_id"}
    asyncio.run(settings_handlers.process_edit_input(FakeMessage("resume_123-abc"), state, app))
    assert app.settings.snapshot().hh_resume_id == "resume_123-abc"

    state2 = FakeState()
    state2.data = {"key": "resume_id"}
    asyncio.run(settings_handlers.process_edit_input(FakeMessage("-"), state2, app))
    assert app.settings.snapshot().hh_resume_id == ""

    state3 = FakeState()
    state3.data = {"key": "min_salary"}
    cancel_msg = FakeMessage("/cancel")
    asyncio.run(settings_handlers.process_edit_input(cancel_msg, state3, app))
    assert state3.cleared == 0
    assert "/cancel" in cancel_msg.answers[0][0]


def test_callback_salary_currency_and_queries(app):
    callback = FakeCallback("menu:salary")
    asyncio.run(settings_handlers.cb_menu_salary(callback, FakeState(), app))
    assert "Настройки зарплаты" in callback.message.edit_text.await_args.kwargs["text"]

    currency_cb = FakeCallback("set:currency:USD")
    asyncio.run(settings_handlers.cb_set_currency(currency_cb, FakeState(), app))
    assert app.settings.snapshot().currency == "USD"

    bad_currency = FakeCallback("set:currency:XXX")
    asyncio.run(settings_handlers.cb_set_currency(bad_currency, FakeState(), app))
    assert app.settings.snapshot().currency == "USD"
    assert bad_currency.answers

    queries_cb = FakeCallback("menu:queries")
    asyncio.run(settings_handlers.cb_menu_queries(queries_cb, FakeState(), app))
    assert app.settings.snapshot().currency == "USD"
    assert "Поисковые запросы" in queries_cb.message.edit_text.await_args.kwargs["text"]

    toggle_cb = FakeCallback("toggle:remote")
    asyncio.run(settings_handlers.cb_toggle_remote(toggle_cb, FakeState(), app))
    assert app.settings.snapshot().remote_enabled is False


def test_vacancy_callbacks_approve_prepare_reject(app, make_vacancy, settings_service):
    vacancy, _ = app.repo.insert_vacancy_if_new(
        make_vacancy(
            hh_id="202", title="Поддержка", salary=None,
            description="Техническая поддержка. Удалённо.",
        )
    )
    app.repo.update_vacancy_details(vacancy.id, _details())
    vacancy = app.repo.get_vacancy_by_id(vacancy.id)
    evaluation = evaluate(app, vacancy)
    assert evaluation.decision == "needs_review"  # зарплата не указана
    evaluation = app.repo.save_evaluation(evaluation)
    app.repo.mark_vacancy_processed(vacancy.id)

    view = FakeCallback(f"vac:view:{vacancy.id}")
    asyncio.run(vacancies_handlers.cb_vac_view(view, FakeState(), app))
    text = view.message.edit_text.await_args.kwargs["text"]
    assert "Поддержка" in text
    assert "требуется дополнительная проверка" in text

    approve = FakeCallback(f"vac:approve:{vacancy.id}")
    asyncio.run(vacancies_handlers.cb_vac_approve(approve, FakeState(), app))
    updated_eval = app.repo.get_evaluation_by_vacancy(vacancy.id)
    assert updated_eval.decision == "suitable"
    application = app.repo.get_application_by_vacancy(vacancy.id)
    assert application is not None
    assert application.status == "prepared"
    assert "Здравствуйте!" in application.cover_letter

    send_cb = FakeCallback(f"vac:send:{vacancy.id}")
    asyncio.run(vacancies_handlers.cb_vac_send(send_cb, FakeState(), app))
    assert send_cb.answers
    assert "отключены" in send_cb.answers[0][0].lower() or "реальный режим" in send_cb.answers[0][0].lower()

    reject = FakeCallback(f"vac:reject:{vacancy.id}")
    asyncio.run(vacancies_handlers.cb_vac_reject(reject, FakeState(), app))
    assert app.repo.get_evaluation_by_vacancy(vacancy.id).decision == "not_suitable"
    assert app.repo.get_application_by_vacancy(vacancy.id) is None


def _details():
    from database.models import Salary, VacancyDetails

    return VacancyDetails(
        title="Поддержка",
        employer="ООО Тест",
        region="Москва",
        area_id="1",
        country_code="RU",
        description="Техническая поддержка. Удалённо. Обучение.",
        description_html="<p>...</p>",
        salary=Salary(),
        work_formats=["REMOTE"],
        work_schedule="remote",
        key_skills=["Техническая поддержка"],
    )


def test_show_callback_falls_back_to_new_message():
    callback = FakeCallback("x")
    callback.message.edit_text = AsyncMock(side_effect=RuntimeError("cannot edit"))
    callback.message.answer = AsyncMock()
    asyncio.run(show_callback(callback, "text", None))
    callback.message.answer.assert_awaited_once()
