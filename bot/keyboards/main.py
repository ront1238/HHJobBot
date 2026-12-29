"""Inline-клавиатуры для всех разделов бота."""

from __future__ import annotations

from config.defaults import ALLOWED_CURRENCIES
from database.models import (
    Application,
    ApplicationStatus,
    Decision,
    Evaluation,
    SearchQuery,
    Vacancy,
)
from engine.settings_service import SettingsSnapshot
from bot.formatting import DECISION_ICONS, truncate


def _btn(text: str, callback_data: str):
    from aiogram.types import InlineKeyboardButton

    return InlineKeyboardButton(text=text, callback_data=callback_data)


def _url_btn(text: str, url: str):
    from aiogram.types import InlineKeyboardButton

    return InlineKeyboardButton(text=text, url=url)


def _kb(rows: list[list]):
    from aiogram.types import InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_kb(target: str = "menu:main", label: str = "⬅️ Назад"):
    return _kb([[_btn(label, target)]])


def cancel_kb():
    return _kb([[_btn("❌ Отмена", "cancel")]])


def main_menu_kb():
    return _kb(
        [
            [_btn("📊 Статистика", "menu:stats"), _btn("🆕 Новые вакансии", "menu:new")],
            [_btn("✅ Подходящие", "menu:suitable"), _btn("📜 История откликов", "menu:history")],
            [_btn("🔍 Настройки поиска", "menu:search"), _btn("💰 Зарплата", "menu:salary")],
            [_btn("📨 Лимит откликов", "menu:limit"), _btn("⚙️ Автоматизация", "menu:automation")],
            [_btn("📋 Логи и ошибки", "menu:logs")],
        ]
    )


# ------------------------------------------------------------------ vacancies
def notification_vacancy_kb(vacancy: Vacancy):
    rows: list[list] = []
    if vacancy.url:
        if vacancy.id is not None:
            rows.append(
                [
                    _url_btn("🔗 Открыть на HH", vacancy.url),
                    _btn("📄 Подробнее", f"vac:view:{vacancy.id}"),
                ]
            )
        else:
            rows.append([_url_btn("🔗 Открыть на HH", vacancy.url)])
    elif vacancy.id is not None:
        rows.append([_btn("📄 Подробнее", f"vac:view:{vacancy.id}")])
    return _kb(rows) if rows else None


def vacancies_list_kb(
    items: list[tuple[Vacancy, Evaluation | None]],
    back_callback: str = "menu:main",
):
    rows: list[list] = []
    for vacancy, evaluation in items:
        if vacancy.id is None:
            continue
        icon = DECISION_ICONS.get(evaluation.decision, "🆕") if evaluation is not None else "🆕"
        score = f"{int(round(evaluation.score))}% " if evaluation is not None else ""
        rows.append([_btn(f"{icon} {score}{truncate(vacancy.title, 36)}", f"vac:view:{vacancy.id}")])
    rows.append([_btn("⬅️ Назад", back_callback)])
    return _kb(rows)


def vacancy_actions_kb(
    vacancy: Vacancy,
    evaluation: Evaluation | None,
    application: Application | None,
    snapshot: SettingsSnapshot,
    back_callback: str = "menu:suitable",
):
    rows: list[list] = []
    vacancy_id = vacancy.id
    if vacancy_id is not None:
        if not vacancy.details_loaded and vacancy.status == "details_failed":
            rows.append([_btn("🔄 Повторить загрузку описания", f"vac:retry:{vacancy_id}")])

        if evaluation is not None:
            decision = evaluation.decision
            if decision == Decision.NEEDS_REVIEW.value:
                rows.append(
                    [
                        _btn("✅ Одобрить", f"vac:approve:{vacancy_id}"),
                        _btn("❌ Отклонить", f"vac:reject:{vacancy_id}"),
                    ]
                )
            elif decision == Decision.SUITABLE.value:
                if application is None:
                    rows.append([_btn("📝 Подготовить отклик", f"vac:prepare:{vacancy_id}")])
                elif application.status == ApplicationStatus.PREPARED.value:
                    rows.append([_btn("🚀 Отправить отклик", f"vac:send:{vacancy_id}")])
                elif (
                    application.status == ApplicationStatus.FAILED.value
                    and application.retryable
                    and application.attempts < 2
                ):
                    rows.append([_btn("🔁 Повторить отправку", f"vac:send:{vacancy_id}")])
                elif (
                    application.status == ApplicationStatus.MANUAL_REQUIRED.value
                    and application.hh_negotiation_url
                ):
                    rows.append(
                        [_url_btn("🌐 Открыть сайт работодателя", application.hh_negotiation_url)]
                    )
                if application is not None and application.status in (
                    ApplicationStatus.PREPARED.value,
                    ApplicationStatus.FAILED.value,
                ):
                    rows.append([_btn("❌ Отклонить вакансию", f"vac:reject:{vacancy_id}")])
            elif decision == Decision.NOT_SUITABLE.value:
                if (
                    application is not None
                    and application.status == ApplicationStatus.MANUAL_REQUIRED.value
                    and application.hh_negotiation_url
                ):
                    rows.append(
                        [_url_btn("🌐 Открыть сайт работодателя", application.hh_negotiation_url)]
                    )

        rows.append(
            [
                _btn("🔄 Обновить", f"vac:view:{vacancy_id}"),
                _btn("⬅️ Назад", back_callback),
            ]
        )
    else:
        rows.append([_btn("⬅️ Назад", back_callback)])
    return _kb(rows)


def history_kb(rows: list[tuple[Application, Vacancy]]):
    buttons: list[list] = []
    for application, vacancy in rows[:8]:
        if vacancy.id is None:
            continue
        icon = {
            ApplicationStatus.SENT.value: "🚀",
            ApplicationStatus.PREPARED.value: "✉️",
            ApplicationStatus.FAILED.value: "❗",
            ApplicationStatus.MANUAL_REQUIRED.value: "🌐",
        }.get(application.status, "•")
        buttons.append([_btn(f"{icon} {truncate(vacancy.title, 36)}", f"vac:view:{vacancy.id}")])
    buttons.append([_btn("⬅️ Назад", "menu:main")])
    return _kb(buttons)


# ------------------------------------------------------------------- settings
def search_settings_kb(snapshot: SettingsSnapshot):
    return _kb(
        [
            [_btn(f"⏱ Интервал: {snapshot.search_interval_minutes} мин.", "edit:interval")],
            [_btn(f"🎯 Порог соответствия: {snapshot.min_match_score}%", "edit:min_score")],
            [_btn(f"📄 Описаний за цикл: {snapshot.max_details_per_cycle}", "edit:max_details")],
            [_btn(f"⏳ Задержка запросов: {snapshot.request_delay_seconds} с", "edit:delay")],
            [
                _btn(
                    f"{'✅' if snapshot.remote_enabled else '⛔'} Удалённо по России",
                    "toggle:remote",
                ),
                _btn(
                    f"{'✅' if snapshot.office_nalchik_enabled else '⛔'} Офис в Нальчике",
                    "toggle:office",
                ),
            ],
            [_btn("📝 Поисковые запросы", "menu:queries")],
            [_btn("⬅️ Назад", "menu:main")],
        ]
    )


def queries_kb(queries: list[SearchQuery]):
    rows: list[list] = []
    for index, query in enumerate(queries, start=1):
        icon = "✅" if query.enabled else "⛔"
        rows.append([_btn(f"{icon} {index}. {truncate(query.direction, 36)}", f"sq:view:{query.id}")])
    rows.append([_btn("➕ Добавить направление", "sq:add")])
    rows.append([_btn("♻️ Сбросить к стандартным", "sq:reset")])
    rows.append([_btn("⬅️ Назад", "menu:search")])
    return _kb(rows)


def query_card_kb(query: SearchQuery):
    return _kb(
        [
            [
                _btn("✏️ Изменить запрос", f"sq:edit:{query.id}"),
                _btn("⏸ Выключить" if query.enabled else "▶️ Включить", f"sq:toggle:{query.id}"),
            ],
            [_btn("🗑 Удалить направление", f"sq:delete:{query.id}")],
            [_btn("⬅️ К списку", "menu:queries")],
        ]
    )


def salary_kb(snapshot: SettingsSnapshot):
    return _kb(
        [
            [_btn(f"✏️ Минимальная зарплата ({snapshot.min_salary} {snapshot.currency})", "edit:min_salary")],
            [_btn(f"💱 Валюта: {snapshot.currency}", "menu:currency")],
            [_btn("⬅️ Назад", "menu:main")],
        ]
    )


def currency_kb(current: str):
    rows: list[list] = []
    row: list = []
    for code in ALLOWED_CURRENCIES:
        label = f"{'✅ ' if code == current else ''}{code}"
        row.append(_btn(label, f"set:currency:{code}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn("⬅️ Назад", "menu:salary")])
    return _kb(rows)


def limit_kb(snapshot: SettingsSnapshot):
    return _kb(
        [
            [_btn(f"✏️ Дневной лимит ({snapshot.daily_application_limit})", "edit:daily_limit")],
            [_btn(f"✏️ Отправок за цикл ({snapshot.max_sends_per_cycle})", "edit:max_sends")],
            [_btn("✏️ Подпись в письмах", "edit:candidate_name")],
            [_btn("⬅️ Назад", "menu:main")],
        ]
    )


def automation_kb(snapshot: SettingsSnapshot, readiness: dict):
    pause_button = (
        _btn("▶️ Возобновить поиск", "auto:resume")
        if snapshot.search_paused
        else _btn("⏸ Приостановить поиск", "auto:pause")
    )
    mode_buttons: list = []
    if snapshot.is_live_active:
        mode_buttons.append(_btn("🧪 Переключить в тестовый режим", "auto:test"))
    else:
        mode_buttons.append(_btn("🚀 Включить реальный режим", "auto:live"))
        if snapshot.automation_mode == "live":
            mode_buttons.append(_btn("🧪 Тестовый режим", "auto:test"))
    return _kb(
        [
            [pause_button, _btn("▶️ Запустить цикл сейчас", "auto:run")],
            [_btn(f"⏱ Интервал: {snapshot.search_interval_minutes} мин.", "edit:interval")],
            mode_buttons,
            [_btn("🔑 OAuth и ID резюме", "menu:oauth"), _btn("✉️ Шаблоны писем", "menu:templates")],
            [_btn("⬅️ Назад", "menu:main")],
        ]
    )


def confirm_live_kb():
    return _kb(
        [
            [_btn("✅ Подтверждаю реальную отправку", "auto:live_confirm")],
            [_btn("❌ Отмена", "menu:automation")],
        ]
    )


def not_ready_live_kb(readiness: dict):
    rows: list[list] = []
    if not readiness.get("resume_id_set"):
        rows.append([_btn("✏️ Указать ID резюме", "edit:resume_id")])
    rows.append([_btn("⬅️ Назад", "menu:automation")])
    return _kb(rows)


def oauth_kb():
    return _kb(
        [
            [_btn("✏️ Изменить ID резюме", "edit:resume_id")],
            [_btn("⬅️ Назад", "menu:automation")],
        ]
    )


def templates_kb():
    return _kb(
        [
            [_btn("🇷🇺 Изменить шаблон RU", "tpl:edit:ru"), _btn("🇬🇧 Изменить шаблон EN", "tpl:edit:en")],
            [_btn("♻️ Сбросить RU", "tpl:reset:ru"), _btn("♻️ Сбросить EN", "tpl:reset:en")],
            [_btn("⬅️ Назад", "menu:automation")],
        ]
    )


def logs_kb():
    return _kb(
        [
            [_btn("🔄 Обновить", "menu:logs")],
            [_btn("⬅️ Назад", "menu:main")],
        ]
    )
