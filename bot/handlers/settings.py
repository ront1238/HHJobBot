"""Настройки через Telegram: поиск, зарплата, лимиты, автоматизация, OAuth, шаблоны."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.context import AppContext
from bot.formatting import (
    esc,
    format_automation,
    format_confirm_live,
    format_limit_settings,
    format_not_ready_live,
    format_oauth_info,
    format_queries,
    format_query_card,
    format_salary_settings,
    format_search_settings,
    format_templates_info,
    truncate,
)
from bot.handlers.helpers import answer_alert, show_callback
from bot.keyboards.main import (
    automation_kb,
    cancel_kb,
    confirm_live_kb,
    currency_kb,
    limit_kb,
    main_menu_kb,
    not_ready_live_kb,
    oauth_kb,
    query_card_kb,
    queries_kb,
    salary_kb,
    search_settings_kb,
    templates_kb,
)
from config.defaults import TEMPLATE_PLACEHOLDERS
from engine.settings_service import SettingsError

router = Router(name="settings")


class EditSetting(StatesGroup):
    waiting = State()


# --------------------------------------------------------------------- screens
def _search_screen(app: AppContext):
    snap = app.settings.snapshot()
    return format_search_settings(snap), search_settings_kb(snap)


def _salary_screen(app: AppContext):
    snap = app.settings.snapshot()
    return format_salary_settings(snap), salary_kb(snap)


def _limit_screen(app: AppContext):
    snap = app.settings.snapshot()
    return format_limit_settings(snap), limit_kb(snap)


def _queries_screen(app: AppContext):
    queries = app.repo.list_search_queries()
    return format_queries(queries), queries_kb(queries)


def _oauth_screen(app: AppContext):
    readiness = app.application_manager.readiness()
    return format_oauth_info(readiness, app.env.hh_user_agent), oauth_kb()


def _templates_screen(app: AppContext):
    return format_templates_info(app.settings.snapshot()), templates_kb()


def _automation_screen(app: AppContext):
    snapshot = app.settings.snapshot()
    readiness = app.application_manager.readiness()
    text = format_automation(
        snapshot,
        readiness,
        app.scheduler.running,
        app.scheduler.next_run_time(),
        app.last_cycle_info(),
    )
    return text, automation_kb(snapshot, readiness)


def _parse_id(data: str, prefix: str) -> int | None:
    raw = (data or "")[len(prefix):]
    return int(raw) if raw.isdigit() else None


_STATIC_PROMPTS: dict[str, tuple[str, str]] = {
    "interval": (
        "interval",
        "⏱ Введите интервал поиска в минутах (целое число от 5 до 1440).\nСейчас: {search_interval_minutes} мин.",
    ),
    "min_score": (
        "min_score",
        "🎯 Введите порог соответствия в процентах (от 0 до 100).\nСейчас: {min_match_score}%.",
    ),
    "max_details": (
        "max_details",
        "📄 Введите максимум загрузок описаний за один цикл (от 1 до 100).\nСейчас: {max_details_per_cycle}.",
    ),
    "delay": (
        "delay",
        "⏳ Введите задержку между запросами к HeadHunter в секундах (от 0 до 30, например 1.0).\nСейчас: {request_delay_seconds} с.",
    ),
    "min_salary": (
        "min_salary",
        "💰 Введите минимальную зарплату целым числом (в {currency}).\nСейчас: {min_salary}.",
    ),
    "daily_limit": (
        "daily_limit",
        "📨 Введите дневной лимит откликов (целое число от 1 до 100).\nСейчас: {daily_application_limit}.",
    ),
    "max_sends": (
        "max_sends",
        "📨 Введите максимум отправок за один цикл (от 1 до 50).\nСейчас: {max_sends_per_cycle}.",
    ),
    "resume_id": (
        "resume_id",
        "🔑 Введите ID резюме HeadHunter (латинские буквы, цифры, дефис или подчёркивание).\n"
        "Отправьте «-», чтобы очистить.\nСейчас: {resume}.",
    ),
    "candidate_name": (
        "candidate_name",
        "✍️ Введите подпись для сопроводительных писем (например, имя).\n"
        "Отправьте «-», чтобы убрать подпись.\nСейчас: {name}.",
    ),
}


async def _ask(callback: CallbackQuery, state: FSMContext, key: str, text: str) -> None:
    await state.set_state(EditSetting.waiting)
    await state.set_data({"key": key})
    await show_callback(callback, text, cancel_kb())
    await answer_alert(callback, "", show_alert=False)


# ---------------------------------------------------------------- commands
@router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snap = app.settings.snapshot()
    await message.answer(
        "⚙️ <b>Настройки</b>\n\n"
        f"🔍 Поиск: интервал {snap.search_interval_minutes} мин., порог {snap.min_match_score}%, "
        f"форматы: удалённо {'✅' if snap.remote_enabled else '⛔'}, офис Нальчик {'✅' if snap.office_nalchik_enabled else '⛔'}\n"
        f"💰 Минимум: {snap.min_salary} {snap.currency}\n"
        f"📨 Лимит: {snap.daily_application_limit} в сутки, {snap.max_sends_per_cycle} за цикл\n"
        f"⚙️ Режим: {'реальный (подтверждён)' if snap.is_live_active else 'тестовый'}\n\n"
        "Выберите раздел:",
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
    )


# --------------------------------------------------------- search settings
@router.callback_query(F.data == "menu:search")
async def cb_menu_search(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _search_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "toggle:remote")
async def cb_toggle_remote(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snap = app.settings.snapshot()
    app.settings.set_remote_enabled(not snap.remote_enabled)
    text, keyboard = _search_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(
        callback,
        "Удалённый поиск " + ("включён" if not snap.remote_enabled else "выключен"),
        show_alert=False,
    )


@router.callback_query(F.data == "toggle:office")
async def cb_toggle_office(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snap = app.settings.snapshot()
    app.settings.set_office_nalchik_enabled(not snap.office_nalchik_enabled)
    text, keyboard = _search_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(
        callback,
        "Поиск в Нальчике " + ("включён" if not snap.office_nalchik_enabled else "выключен"),
        show_alert=False,
    )


@router.callback_query(F.data == "menu:queries")
async def cb_menu_queries(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _queries_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("sq:view:"))
async def cb_sq_view(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    query_id = _parse_id(callback.data, "sq:view:")
    query = app.repo.get_search_query(query_id) if query_id is not None else None
    if query is None:
        await answer_alert(callback, "Направление не найдено.")
        return
    await show_callback(callback, format_query_card(query), query_card_kb(query))
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("sq:toggle:"))
async def cb_sq_toggle(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    query_id = _parse_id(callback.data, "sq:toggle:")
    query = app.repo.get_search_query(query_id) if query_id is not None else None
    if query is None:
        await answer_alert(callback, "Направление не найдено.")
        return
    updated = app.repo.update_search_query(query.id, enabled=not query.enabled)
    app.repo.add_log(
        "INFO",
        "settings_changed",
        f"Направление поиска «{query.direction}» " + ("включено" if updated.enabled else "выключено"),
        details={"key": "search_query", "id": query.id, "enabled": updated.enabled},
    )
    await show_callback(callback, format_query_card(updated), query_card_kb(updated))
    await answer_alert(
        callback,
        "Направление включено" if updated.enabled else "Направление выключено",
        show_alert=False,
    )


@router.callback_query(F.data.startswith("sq:delete:"))
async def cb_sq_delete(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    query_id = _parse_id(callback.data, "sq:delete:")
    query = app.repo.get_search_query(query_id) if query_id is not None else None
    if query is None:
        await answer_alert(callback, "Направление не найдено.")
        return
    app.repo.delete_search_query(query.id)
    app.repo.add_log(
        "INFO",
        "settings_changed",
        f"Направление поиска удалено: {query.direction}",
        details={"key": "search_query", "deleted": query.direction},
    )
    text, keyboard = _queries_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "Направление удалено.", show_alert=False)


@router.callback_query(F.data == "sq:reset")
async def cb_sq_reset(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.repo.reset_search_queries()
    app.repo.add_log(
        "INFO",
        "settings_changed",
        "Список поисковых направлений сброшен к стандартным (10 направлений)",
        details={"key": "search_queries"},
    )
    text, keyboard = _queries_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "Список направлений сброшен к стандартным.", show_alert=True)


@router.callback_query(F.data == "sq:add")
async def cb_sq_add(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await _ask(
        callback,
        state,
        "add_query",
        "➕ <b>Новое направление поиска</b>\n\n"
        "Отправьте название направления и поисковый запрос через символ <code>|</code>.\n"
        "Например: <code>Тестировщик ПО | тестировщик qa</code>",
    )


@router.callback_query(F.data.startswith("sq:edit:"))
async def cb_sq_edit(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    query_id = _parse_id(callback.data, "sq:edit:")
    query = app.repo.get_search_query(query_id) if query_id is not None else None
    if query is None:
        await answer_alert(callback, "Направление не найдено.")
        return
    await _ask(
        callback,
        state,
        f"query_{query.id}",
        f"✏️ <b>Изменение запроса</b>\n\nНаправление: <b>{esc(query.direction)}</b>\n"
        f"Текущий запрос: <code>{esc(query.query)}</code>\n\n"
        "Отправьте новый поисковый запрос (до 200 символов).",
    )


# ----------------------------------------------------------- salary settings
@router.callback_query(F.data == "menu:salary")
async def cb_menu_salary(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _salary_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "menu:currency")
async def cb_menu_currency(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snap = app.settings.snapshot()
    await show_callback(
        callback,
        "💱 <b>Валюта минимальной зарплаты</b>\n\n"
        f"Сейчас: <b>{snap.currency}</b>\n\n"
        "Зарплаты в других валютах не сравниваются автоматически и отправляются на дополнительную проверку.",
        currency_kb(snap.currency),
    )
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("set:currency:"))
async def cb_set_currency(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    code = (callback.data or "").split(":")[-1]
    try:
        app.settings.set_currency(code)
    except SettingsError as exc:
        await answer_alert(callback, f"❌ {exc}")
        return
    text, keyboard = _salary_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, f"Валюта изменена на {code.upper()}", show_alert=False)


# ------------------------------------------------------------ limit settings
@router.callback_query(F.data == "menu:limit")
async def cb_menu_limit(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _limit_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


# --------------------------------------------------------------- automation
@router.callback_query(F.data == "menu:automation")
async def cb_menu_automation(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _automation_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "auto:pause")
async def cb_auto_pause(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.settings.pause_search()
    text, keyboard = _automation_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "⏸ Поиск приостановлен", show_alert=False)


@router.callback_query(F.data == "auto:resume")
async def cb_auto_resume(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.settings.resume_search()
    text, keyboard = _automation_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "▶️ Поиск возобновлён", show_alert=False)


@router.callback_query(F.data == "auto:run")
async def cb_auto_run(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.scheduler.trigger_now()
    await answer_alert(
        callback,
        "▶️ Цикл поиска запущен в фоновом режиме. Итоги придут в уведомлении.",
        show_alert=True,
    )


@router.callback_query(F.data == "auto:test")
async def cb_auto_test(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.settings.set_test_mode()
    text, keyboard = _automation_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(
        callback,
        "🧪 Включён тестовый режим. Реальные отклики не отправляются.",
        show_alert=True,
    )


@router.callback_query(F.data == "auto:live")
async def cb_auto_live(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snapshot = app.settings.snapshot()
    readiness = app.application_manager.readiness()
    if snapshot.is_live_active:
        await answer_alert(callback, "Реальный режим уже включён.", show_alert=True)
        return
    if not readiness.get("ready_for_live"):
        await show_callback(
            callback,
            format_not_ready_live(readiness),
            not_ready_live_kb(readiness),
        )
        await answer_alert(callback, "", show_alert=False)
        return
    await show_callback(callback, format_confirm_live(snapshot, readiness), confirm_live_kb())
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "auto:live_confirm")
async def cb_auto_live_confirm(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    readiness = app.application_manager.readiness()
    try:
        app.settings.enable_live_mode(
            confirmed=True,
            oauth_ready=bool(readiness.get("ready_for_live")),
            resume_id=readiness.get("resume_id") or None,
        )
    except SettingsError as exc:
        await answer_alert(callback, f"❌ {exc}")
        text, keyboard = _automation_screen(app)
        await show_callback(callback, text, keyboard)
        return
    text, keyboard = _automation_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(
        callback,
        "🚀 Реальный режим включён. Отклики будут отправляться только в пределах дневного лимита "
        "и после всех проверок. Переключить обратно в тестовый режим можно здесь же.",
        show_alert=True,
    )


# ----------------------------------------------------------- OAuth / resume
@router.callback_query(F.data == "menu:oauth")
async def cb_menu_oauth(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _oauth_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


# ------------------------------------------------------------------ templates
@router.callback_query(F.data == "menu:templates")
async def cb_menu_templates(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _templates_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("tpl:edit:"))
async def cb_tpl_edit(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    lang = (callback.data or "").split(":")[-1]
    if lang not in ("ru", "en"):
        await answer_alert(callback, "Неизвестный язык шаблона.")
        return
    snap = app.settings.snapshot()
    current = snap.template_ru if lang == "ru" else snap.template_en
    placeholders = ", ".join("{" + p + "}" for p in TEMPLATE_PLACEHOLDERS)
    label = "RU" if lang == "ru" else "EN"
    text = (
        f"✉️ <b>Редактирование шаблона ({label})</b>\n\n"
        f"Отправьте новый текст шаблона одним сообщением. Допустимые плейсхолдеры: <code>{esc(placeholders)}</code>.\n"
        "Обязательно должен быть {intro} или {skills}.\n\n"
        f"Текущий шаблон:\n<pre>{esc(truncate(current, 1500))}</pre>"
    )
    await _ask(callback, state, f"template_{lang}", text)


@router.callback_query(F.data.startswith("tpl:reset:"))
async def cb_tpl_reset(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    lang = (callback.data or "").split(":")[-1]
    if lang not in ("ru", "en"):
        await answer_alert(callback, "Неизвестный язык шаблона.")
        return
    app.settings.reset_template(lang)
    text, keyboard = _templates_screen(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, f"♻️ Шаблон {lang.upper()} сброшен к стандартному.", show_alert=False)


# -------------------------------------------------------------- generic edit
@router.callback_query(F.data.startswith("edit:"))
async def cb_edit_setting(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    name = (callback.data or "").split(":", 1)[1] if ":" in (callback.data or "") else ""
    if name not in _STATIC_PROMPTS:
        await answer_alert(callback, "Неизвестная настройка.")
        return
    state_key, template = _STATIC_PROMPTS[name]
    snap = app.settings.snapshot()
    prompt = template.format(
        search_interval_minutes=snap.search_interval_minutes,
        min_match_score=snap.min_match_score,
        max_details_per_cycle=snap.max_details_per_cycle,
        request_delay_seconds=snap.request_delay_seconds,
        currency=snap.currency,
        min_salary=snap.min_salary,
        daily_application_limit=snap.daily_application_limit,
        max_sends_per_cycle=snap.max_sends_per_cycle,
        resume=snap.hh_resume_id or "не указан",
        name=snap.candidate_name or "не указана",
    )
    await _ask(callback, state, state_key, prompt)


# ------------------------------------------------------------ FSM text input
def _apply_edit(app: AppContext, key: str, text: str) -> tuple[str, object]:
    settings = app.settings
    if key == "add_query":
        parts = [part.strip() for part in text.split("|")]
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise SettingsError(
                "Укажите название направления и поисковый запрос через |. "
                "Например: Тестировщик ПО | тестировщик qa"
            )
        direction, query_text = parts
        if not (2 <= len(direction) <= 100):
            raise SettingsError("Название направления должно быть от 2 до 100 символов.")
        if not (2 <= len(query_text) <= 200):
            raise SettingsError("Поисковый запрос должен быть от 2 до 200 символов.")
        try:
            app.repo.add_search_query(direction, query_text)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        app.repo.add_log(
            "INFO",
            "settings_changed",
            f"Добавлено направление поиска: {direction}",
            details={"key": "search_query", "added": direction},
        )
        return _queries_screen(app)

    if key.startswith("query_"):
        raw_id = key.split("_", 1)[1]
        query_id = int(raw_id) if raw_id.isdigit() else None
        existing = app.repo.get_search_query(query_id) if query_id is not None else None
        if existing is None:
            raise SettingsError("Направление не найдено.")
        if not (2 <= len(text) <= 200):
            raise SettingsError("Поисковый запрос должен быть от 2 до 200 символов.")
        app.repo.update_search_query(existing.id, query=text)
        app.repo.add_log(
            "INFO",
            "settings_changed",
            f"Поисковый запрос направления «{existing.direction}» изменён",
            details={"key": "search_query", "id": existing.id, "query": text},
        )
        return _queries_screen(app)

    if key in ("template_ru", "template_en"):
        lang = "ru" if key == "template_ru" else "en"
        settings.set_template(lang, text)
        return _templates_screen(app)

    if key == "interval":
        settings.set_interval(text)
        app.scheduler.reschedule()
        return _search_screen(app)
    if key == "min_score":
        settings.set_min_score(text)
        return _search_screen(app)
    if key == "max_details":
        settings.set_max_details_per_cycle(text)
        return _search_screen(app)
    if key == "delay":
        settings.set_request_delay(text)
        return _search_screen(app)
    if key == "min_salary":
        settings.set_min_salary(text)
        return _salary_screen(app)
    if key == "daily_limit":
        settings.set_daily_limit(text)
        return _limit_screen(app)
    if key == "max_sends":
        settings.set_max_sends_per_cycle(text)
        return _limit_screen(app)
    if key == "resume_id":
        settings.set_resume_id("" if text == "-" else text)
        return _oauth_screen(app)
    if key == "candidate_name":
        settings.set_candidate_name("" if text == "-" else text)
        return _limit_screen(app)
    raise SettingsError("Неизвестная настройка. Откройте /settings заново.")


@router.message(StateFilter(EditSetting.waiting))
async def process_edit_input(message: Message, state: FSMContext, app: AppContext) -> None:
    text = (message.text or "").strip()
    if not text:
        await message.answer(
            "Отправьте текстовое значение или /cancel для отмены.",
            parse_mode=ParseMode.HTML,
        )
        return
    if text.startswith("/"):
        await message.answer(
            "Сейчас бот ожидает значение настройки. Введите значение или отправьте /cancel.",
            parse_mode=ParseMode.HTML,
        )
        return
    data = await state.get_data()
    key = data.get("key")
    if not key:
        await state.clear()
        await message.answer("Неизвестное состояние. Откройте /settings.", reply_markup=main_menu_kb())
        return
    try:
        screen_text, screen_keyboard = _apply_edit(app, str(key), text)
    except SettingsError as exc:
        await message.answer(
            f"❌ {esc(exc)}\n\nПопробуйте ещё раз или отправьте /cancel.",
            parse_mode=ParseMode.HTML,
        )
        return
    await state.clear()
    await message.answer(
        screen_text,
        reply_markup=screen_keyboard,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
