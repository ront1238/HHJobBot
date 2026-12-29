"""Общие команды и главное меню."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.context import AppContext
from bot.formatting import (
    format_help,
    format_logs,
    format_main_menu,
    format_stats,
    format_status_text,
)
from bot.handlers.helpers import answer_alert, show_callback
from bot.keyboards.main import logs_kb, main_menu_kb

router = Router(name="common")


def _last_cycle(app: AppContext) -> dict[str, str]:
    return app.last_cycle_info()


def _stats_text(app: AppContext) -> str:
    return format_stats(app.repo.get_stats(), app.settings.snapshot(), _last_cycle(app))


def _status_text(app: AppContext) -> str:
    snapshot = app.settings.snapshot()
    stats = app.repo.get_stats()
    readiness = app.application_manager.readiness()
    return format_status_text(
        snapshot,
        stats,
        readiness,
        app.scheduler.running,
        app.scheduler.next_run_time(),
        _last_cycle(app),
    )


def _logs_view(app: AppContext) -> tuple[str, object]:
    return format_logs(app.repo.list_logs(limit=12)), logs_kb()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await message.answer(
        format_main_menu(app.settings.snapshot()),
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await message.answer(
        format_help(app.settings.snapshot()),
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.message(Command("status"))
async def cmd_status(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await message.answer(
        _status_text(app),
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await message.answer(
        _stats_text(app),
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.message(Command("pause"))
async def cmd_pause(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    snapshot = app.settings.pause_search()
    await message.answer(
        "⏸ Поиск приостановлен. Планировщик продолжит работу, но циклы будут пропускаться до /resume.\n"
        f"Текущий режим: {'реальный' if snapshot.is_live_active else 'тестовый'}.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("resume"))
async def cmd_resume(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    app.settings.resume_search()
    next_run = app.scheduler.next_run_time()
    await message.answer(
        "▶️ Поиск возобновлён. Следующий цикл: "
        + (next_run.strftime("%d.%m.%Y %H:%M") if next_run is not None else "по расписанию планировщика")
        + ". Запустить цикл сразу можно в разделе «Автоматизация».",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("logs"))
async def cmd_logs(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _logs_view(app)
    await message.answer(
        text, reply_markup=keyboard, parse_mode=ParseMode.HTML, disable_web_page_preview=True
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await message.answer(
        "Действие отменено.",
        reply_markup=main_menu_kb(),
        parse_mode=ParseMode.HTML,
    )


@router.callback_query(F.data == "menu:main")
async def cb_menu_main(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await show_callback(callback, format_main_menu(app.settings.snapshot()), main_menu_kb())
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "menu:stats")
async def cb_menu_stats(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await show_callback(callback, _stats_text(app), main_menu_kb())
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "menu:logs")
async def cb_menu_logs(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    text, keyboard = _logs_view(app)
    await show_callback(callback, text, keyboard)
    await answer_alert(callback, "", show_alert=False)


@router.callback_query(F.data == "cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext, app: AppContext) -> None:
    await state.clear()
    await show_callback(callback, format_main_menu(app.settings.snapshot()), main_menu_kb())
    await answer_alert(callback, "Действие отменено", show_alert=False)
