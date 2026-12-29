"""Разделы «Новые вакансии», «Подходящие вакансии», карточка вакансии и действия."""

from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.context import AppContext
from bot.formatting import (
    format_history,
    format_vacancy_card,
    format_vacancy_list_item,
    truncate,
)
from bot.handlers.helpers import answer_alert, show_callback
from bot.keyboards.main import (
    history_kb,
    main_menu_kb,
    vacancy_actions_kb,
    vacancies_list_kb,
)
from database.models import ApplicationStatus, Decision
from engine.application_manager import ApplicationError
from engine.settings_service import SettingsError

router = Router(name="vacancies")


def _load_bundle(app: AppContext, vacancy_id: int):
    vacancy = app.repo.get_vacancy_by_id(vacancy_id)
    if vacancy is None:
        return None, None, None
    evaluation = app.repo.get_evaluation_by_vacancy(vacancy_id)
    application = app.repo.get_application_by_vacancy(vacancy_id)
    return vacancy, evaluation, application


def _back_target(evaluation) -> str:
    if evaluation is not None and evaluation.decision in (
        Decision.SUITABLE.value,
        Decision.NEEDS_REVIEW.value,
    ):
        return "menu:suitable"
    return "menu:new"


def _card_and_kb(app: AppContext, vacancy_id: int):
    vacancy, evaluation, application = _load_bundle(app, vacancy_id)
    if vacancy is None:
        return None
    text = format_vacancy_card(vacancy, evaluation, application, short=False, show_letter=True)
    keyboard = vacancy_actions_kb(
        vacancy,
        evaluation,
        application,
        app.settings.snapshot(),
        back_callback=_back_target(evaluation),
    )
    return text, keyboard, vacancy, evaluation, application


def _parse_id(data: str, prefix: str) -> int | None:
    raw = (data or "")[len(prefix):]
    return int(raw) if raw.isdigit() else None


@router.message(Command("vacancies"))
async def cmd_vacancies(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    pairs = app.repo.list_suitable_vacancies(limit=7)
    if not pairs:
        await message.answer(
            "✅ Подходящих вакансий пока нет. Бот проверит новые вакансии в ближайший цикл поиска.",
            reply_markup=main_menu_kb(),
            parse_mode=ParseMode.HTML,
        )
        return
    lines = ["✅ <b>Последние подходящие вакансии</b>", ""]
    items: list[tuple] = []
    for vacancy, evaluation in pairs:
        application = app.repo.get_application_by_vacancy(vacancy.id)
        lines.append(format_vacancy_list_item(vacancy, evaluation, application))
        lines.append("")
        items.append((vacancy, evaluation))
    lines.append("Нажмите на вакансию, чтобы открыть карточку.")
    await message.answer(
        truncate("\n".join(lines)),
        reply_markup=vacancies_list_kb(items, "menu:main"),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "menu:new")
async def cb_menu_new(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancies = app.repo.list_recent_vacancies(limit=10)
    if not vacancies:
        await show_callback(
            callback,
            "🆕 <b>Новые вакансии</b>\n\nВакансий пока нет. Первый цикл поиска скоро наполнит базу.",
            main_menu_kb(),
        )
        await answer_alert(callback, "", show_alert=False)
        return
    items: list[tuple] = []
    lines = ["🆕 <b>Новые вакансии</b> (последние найденные)", ""]
    for vacancy in vacancies:
        evaluation = app.repo.get_evaluation_by_vacancy(vacancy.id)
        application = app.repo.get_application_by_vacancy(vacancy.id)
        lines.append(format_vacancy_list_item(vacancy, evaluation, application))
        lines.append("")
        items.append((vacancy, evaluation))
    await show_callback(
        callback,
        truncate("\n".join(lines)),
        vacancies_list_kb(items, "menu:main"),
    )
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "menu:suitable")
async def cb_menu_suitable(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    pairs = app.repo.list_suitable_vacancies(limit=10)
    if not pairs:
        await show_callback(
            callback,
            "✅ <b>Подходящие вакансии</b>\n\nПока пусто. Новые подходящие вакансии появятся после цикла поиска.",
            main_menu_kb(),
        )
        await answer_alert(callback, "", show_alert=False)
        return
    items: list[tuple] = []
    lines = ["✅ <b>Подходящие вакансии</b> (подходит / требуется проверка)", ""]
    for vacancy, evaluation in pairs:
        application = app.repo.get_application_by_vacancy(vacancy.id)
        lines.append(format_vacancy_list_item(vacancy, evaluation, application))
        lines.append("")
        items.append((vacancy, evaluation))
    lines.append("Нажмите на вакансию, чтобы открыть карточку и действия.")
    await show_callback(callback, truncate("\n".join(lines)), vacancies_list_kb(items, "menu:main"))
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "menu:history")
async def cb_menu_history(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    rows = app.repo.list_applications_with_vacancies(limit=12)
    await show_callback(callback, format_history(rows), history_kb(rows))
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("vac:view:"))
async def cb_vac_view(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:view:")
    data = _card_and_kb(app, vacancy_id) if vacancy_id is not None else None
    if data is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    text, keyboard, *_ = data
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data.startswith("vac:approve:"))
async def cb_vac_approve(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:approve:")
    data = _card_and_kb(app, vacancy_id) if vacancy_id is not None else None
    if data is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    _, _, vacancy, evaluation, application = data
    if evaluation is None:
        await answer_alert(callback, "Оценка ещё не готова.")
        return
    if evaluation.decision == Decision.SUITABLE.value:
        await answer_alert(callback, "Вакансия уже одобрена.")
        return
    if evaluation.decision != Decision.NEEDS_REVIEW.value:
        await answer_alert(
            callback,
            "Одобрить вручную можно только вакансию, требующую дополнительной проверки. "
            "Вакансии с отказом (жёсткие ограничения или низкое соответствие) не одобряются.",
        )
        return

    updated_eval = app.repo.update_evaluation_decision(
        vacancy.id, Decision.SUITABLE.value, "Одобрено владельцем вручную"
    )
    app.repo.add_log(
        "INFO",
        "vacancy_approved",
        f"Вакансия одобрена владельцем: {vacancy.title} — {vacancy.employer or 'работодатель не указан'}",
        vacancy_hh_id=vacancy.hh_id,
        details={"score": updated_eval.score if updated_eval else None},
    )
    snapshot = app.settings.snapshot()
    if application is None and updated_eval is not None:
        try:
            letter = app.pipeline.cover_letter.generate(vacancy, updated_eval, snapshot=snapshot)
            application, _ = app.application_manager.prepare_application(
                vacancy, updated_eval, letter, snapshot=snapshot
            )
        except Exception as exc:
            app.repo.add_log(
                "ERROR",
                "cover_letter_error",
                f"Не удалось подготовить письмо после одобрения {vacancy.hh_id}: {type(exc).__name__}: {exc}",
                vacancy_hh_id=vacancy.hh_id,
            )
            await answer_alert(callback, f"Вакансия одобрена, но письмо не подготовлено: {exc}")
            refreshed = _card_and_kb(app, vacancy.id)
            if refreshed:
                await show_callback(callback, refreshed[0], refreshed[1])
            return

    note = (
        "Реальный режим включён: отклик будет отправлен в следующем цикле или по кнопке «Отправить отклик»."
        if snapshot.is_live_active
        else "Тестовый режим: отклик подготовлен, но не отправлен."
    )
    await answer_alert(callback, f"✅ Вакансия одобрена. {note}")
    refreshed = _card_and_kb(app, vacancy.id)
    if refreshed:
        await show_callback(callback, refreshed[0], refreshed[1])


@router.callback_query(F.data.startswith("vac:reject:"))
async def cb_vac_reject(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:reject:")
    data = _card_and_kb(app, vacancy_id) if vacancy_id is not None else None
    if data is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    _, _, vacancy, evaluation, application = data
    if application is not None and application.status == ApplicationStatus.SENT.value:
        await answer_alert(callback, "Отклик уже отправлен — изменить решение нельзя.")
        return
    if evaluation is None:
        await answer_alert(callback, "Оценка ещё не готова.")
        return
    app.repo.update_evaluation_decision(
        vacancy.id, Decision.NOT_SUITABLE.value, "Отклонено владельцем вручную"
    )
    if application is not None and application.status == ApplicationStatus.PREPARED.value:
        app.repo.delete_prepared_application(vacancy.id)
    app.repo.add_log(
        "INFO",
        "vacancy_rejected",
        f"Вакансия отклонена владельцем: {vacancy.title} — {vacancy.employer or 'работодатель не указан'}",
        vacancy_hh_id=vacancy.hh_id,
    )
    await answer_alert(callback, "❌ Вакансия отклонена.")
    refreshed = _card_and_kb(app, vacancy.id)
    if refreshed:
        await show_callback(callback, refreshed[0], refreshed[1])


@router.callback_query(F.data.startswith("vac:prepare:"))
async def cb_vac_prepare(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:prepare:")
    data = _card_and_kb(app, vacancy_id) if vacancy_id is not None else None
    if data is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    _, _, vacancy, evaluation, application = data
    if evaluation is None:
        await answer_alert(callback, "Оценка ещё не готова.")
        return
    if application is not None:
        await answer_alert(callback, "Отклик для этой вакансии уже подготовлен.")
        return
    if evaluation.decision != Decision.SUITABLE.value:
        if evaluation.decision == Decision.NEEDS_REVIEW.value:
            await answer_alert(callback, "Сначала одобрите вакансию кнопкой «Одобрить».")
        else:
            await answer_alert(callback, "Вакансия не подходит для отклика.")
        return
    snapshot = app.settings.snapshot()
    try:
        letter = app.pipeline.cover_letter.generate(vacancy, evaluation, snapshot=snapshot)
        app.application_manager.prepare_application(vacancy, evaluation, letter, snapshot=snapshot)
    except Exception as exc:
        app.repo.add_log(
            "ERROR",
            "cover_letter_error",
            f"Не удалось подготовить отклик для {vacancy.hh_id}: {type(exc).__name__}: {exc}",
            vacancy_hh_id=vacancy.hh_id,
        )
        await answer_alert(callback, f"Не удалось подготовить отклик: {exc}")
        return
    await answer_alert(
        callback,
        "📝 Отклик и письмо подготовлены и сохранены. "
        + ("Реальный режим включён — можно отправить." if snapshot.is_live_active else "Тестовый режим: отправка не выполняется."),
    )
    refreshed = _card_and_kb(app, vacancy.id)
    if refreshed:
        await show_callback(callback, refreshed[0], refreshed[1])


@router.callback_query(F.data.startswith("vac:send:"))
async def cb_vac_send(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:send:")
    data = _card_and_kb(app, vacancy_id) if vacancy_id is not None else None
    if data is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    _, _, vacancy, _, _ = data
    snapshot = app.settings.snapshot()
    if not snapshot.is_live_active:
        await answer_alert(
            callback,
            "🧪 Реальные отклики отключены. Включите реальный режим в разделе «Автоматизация» "
            "и подтвердите его — только после этого станет доступна отправка.",
        )
        return
    try:
        updated = await asyncio.to_thread(app.application_manager.send_application, vacancy.id, manual=True)
    except (ApplicationError, SettingsError) as exc:
        await answer_alert(callback, f"❌ {exc}")
        refreshed = _card_and_kb(app, vacancy.id)
        if refreshed:
            await show_callback(callback, refreshed[0], refreshed[1])
        return
    except Exception as exc:
        app.repo.add_log(
            "ERROR",
            "application_send_error",
            f"Неожиданная ошибка отправки отклика {vacancy.hh_id}: {type(exc).__name__}: {exc}",
            vacancy_hh_id=vacancy.hh_id,
        )
        await answer_alert(callback, f"❌ Неожиданная ошибка отправки: {type(exc).__name__}")
        refreshed = _card_and_kb(app, vacancy.id)
        if refreshed:
            await show_callback(callback, refreshed[0], refreshed[1])
        return

    if updated.status == ApplicationStatus.SENT.value:
        message = "✅ Отклик отправлен и подтверждён HeadHunter."
    elif updated.status == ApplicationStatus.MANUAL_REQUIRED.value:
        message = "🌐 Это вакансия с прямым откликом: откликнитесь на сайте работодателя (кнопка в карточке)."
    elif updated.status == ApplicationStatus.FAILED.value:
        message = f"❌ HeadHunter не принял отклик: {updated.last_error or 'неизвестная ошибка'}"
    else:
        message = f"Статус отклика: {updated.status}"
    await answer_alert(callback, truncate(message, 190))
    refreshed = _card_and_kb(app, vacancy.id)
    if refreshed:
        await show_callback(callback, refreshed[0], refreshed[1])


@router.callback_query(F.data.startswith("vac:retry:"))
async def cb_vac_retry(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    vacancy_id = _parse_id(callback.data, "vac:retry:")
    vacancy = app.repo.get_vacancy_by_id(vacancy_id) if vacancy_id is not None else None
    if vacancy is None:
        await answer_alert(callback, "Вакансия не найдена.")
        return
    if vacancy.details_loaded:
        await answer_alert(callback, "Описание уже загружено.")
        return
    app.repo.requeue_vacancy(vacancy.id)
    app.repo.add_log(
        "INFO",
        "vacancy_requeued",
        f"Вакансия поставлена в очередь на повторную загрузку описания: {vacancy.title}",
        vacancy_hh_id=vacancy.hh_id,
    )
    await answer_alert(callback, "🔄 Вакансия поставлена в очередь: описание загрузится в следующем цикле.")
    refreshed = _card_and_kb(app, vacancy.id)
    if refreshed:
        await show_callback(callback, refreshed[0], refreshed[1])
