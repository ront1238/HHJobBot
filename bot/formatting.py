"""Форматирование сообщений Telegram (HTML) и текстов интерфейса.

Все динамические данные экранируются, чтобы название вакансии или описание
не могли сломать разметку сообщения.
"""

from __future__ import annotations

import html
import re
from datetime import datetime

from config.defaults import TEMPLATE_PLACEHOLDERS
from database.models import (
    APPLICATION_STATUS_LABELS,
    DECISION_LABELS,
    FORMAT_LABELS,
    Application,
    ApplicationStatus,
    AutomationMode,
    CycleStats,
    Decision,
    Evaluation,
    LogEntry,
    SearchQuery,
    Vacancy,
    VacancyStatus,
    format_salary_text,
)
from engine.settings_service import SettingsSnapshot
from utils.timeutil import format_dt_short

MAX_MESSAGE_LEN = 4000

DECISION_ICONS = {
    Decision.SUITABLE.value: "✅",
    Decision.NEEDS_REVIEW.value: "⚠️",
    Decision.NOT_SUITABLE.value: "❌",
}


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def esc_attr(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def truncate(text: str, limit: int = MAX_MESSAGE_LEN) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def plain_text(html_text: str) -> str:
    """Убрать HTML-теги (для консольного вывода)."""
    text = re.sub(r"<br\s*/?>", "\n", html_text)
    text = re.sub(r"</(?:p|div|li|tr|h\d|blockquote)>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def format_dt(value: datetime | str | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return format_dt_short(value)
    return value.strftime("%d.%m.%Y %H:%M")


def mode_label(snapshot: SettingsSnapshot) -> str:
    if snapshot.is_live_active:
        return "🚀 реальный (отправка откликов подтверждена)"
    if snapshot.automation_mode == AutomationMode.LIVE.value:
        return "⚠️ реальный не подтверждён — отправка заблокирована"
    return "🧪 тестовый (отклики готовятся, но не отправляются)"


def pause_label(snapshot: SettingsSnapshot) -> str:
    return "⏸ приостановлен" if snapshot.search_paused else "▶️ активен"


def format_work_formats(formats: list[str] | None) -> str:
    if not formats:
        return "формат не указан"
    labels: list[str] = []
    for raw in formats:
        key = str(raw).upper()
        label = FORMAT_LABELS.get(key, key)
        if label not in labels:
            labels.append(label)
    return ", ".join(labels)


def vacancy_formats(vacancy: Vacancy, evaluation: Evaluation | None = None) -> list[str]:
    formats = list(vacancy.work_formats or [])
    if not formats and evaluation is not None:
        filters = evaluation.details.get("filters", {}) if isinstance(evaluation.details, dict) else {}
        formats = list(filters.get("work_formats") or [])
    return formats


def format_vacancy_status(
    vacancy: Vacancy, evaluation: Evaluation | None, application: Application | None
) -> str:
    if not vacancy.details_loaded:
        if vacancy.status == VacancyStatus.DETAILS_FAILED.value:
            return f"ошибка загрузки описания (попыток: {vacancy.detail_attempts})"
        return "ожидает загрузки описания"
    if evaluation is None:
        return "ожидает оценки"
    label = DECISION_LABELS.get(evaluation.decision, evaluation.decision)
    icon = DECISION_ICONS.get(evaluation.decision, "")
    parts = [f"{icon} {label}".strip()]
    if application is not None:
        status_label = APPLICATION_STATUS_LABELS.get(application.status, application.status)
        parts.append(status_label)
    return " · ".join(parts)


def brief_reasons(evaluation: Evaluation, limit: int = 2, max_len: int = 170) -> str:
    if evaluation.hard_reject_reasons:
        chunks = [f"Жёсткое ограничение: {reason}" for reason in evaluation.hard_reject_reasons[:limit]]
        return truncate("; ".join(chunks), max_len * limit)
    candidates: list[str] = []
    final = ""
    for reason in evaluation.reasons:
        if reason.startswith("Итог:"):
            final = reason
            continue
        if reason.startswith("Потенциал освоения"):
            continue
        candidates.append(reason)
    if not candidates:
        candidates = [final or "Оценка сформирована"]
    if evaluation.requires_review:
        review = [r for r in candidates if r.startswith("Требуется дополнительная проверка")]
        others = [r for r in candidates if not r.startswith("Требуется дополнительная проверка")]
        candidates = review + others
    selected = candidates[:limit]
    return truncate(" • ".join(selected), max_len * limit)


def format_vacancy_card(
    vacancy: Vacancy,
    evaluation: Evaluation | None = None,
    application: Application | None = None,
    *,
    short: bool = False,
    show_letter: bool = False,
) -> str:
    """Карточка вакансии со всеми обязательными полями из ТЗ."""
    lines: list[str] = [f"<b>{esc(vacancy.title)}</b>"]
    lines.append(f"🏢 Работодатель: {esc(vacancy.employer or 'не указан')}")
    lines.append(f"💰 Зарплата: {esc(format_salary_text(vacancy.salary))}")
    region = vacancy.region or "регион не указан"
    formats = format_work_formats(vacancy_formats(vacancy, evaluation))
    lines.append(f"📍 Регион и формат: {esc(region)} · {esc(formats)}")

    if evaluation is not None:
        decision_label = DECISION_LABELS.get(evaluation.decision, evaluation.decision)
        icon = DECISION_ICONS.get(evaluation.decision, "")
        lines.append(
            f"🎯 Соответствие: <b>{int(round(evaluation.score))}%</b> — {icon} {esc(decision_label)}"
        )
        reason_limit = 2 if short else 3
        lines.append(f"💬 Оценка: {esc(brief_reasons(evaluation, limit=reason_limit))}")
    else:
        lines.append("🎯 Соответствие: ещё не оценено")
        lines.append("💬 Оценка: вакансия ожидает загрузки описания и оценки")

    lines.append(f'🔗 <a href="{esc_attr(vacancy.url)}">Открыть на HH</a>')
    lines.append(f"📌 Статус: {esc(format_vacancy_status(vacancy, evaluation, application))}")

    if not short and evaluation is not None:
        details = evaluation.details if isinstance(evaluation.details, dict) else {}
        confirmed = details.get("confirmed_skills")
        education = list(details.get("education_skills") or [])
        interests = list(details.get("interest_skills") or [])
        learnable = list(details.get("learnable_skills") or [])
        if confirmed is None:
            # Старые оценки (до rule_based_v3): показываем прежний список.
            confirmed = list(evaluation.matched_skills or [])
        if confirmed:
            matched = "; ".join(skill[:90] for skill in confirmed[:4])
            if len(confirmed) > 4:
                matched += "; …"
            lines.append(f"✅ Подтверждённые навыки (опыт): {esc(matched)}")
        if education:
            education_text = "; ".join(skill[:90] for skill in education[:3])
            if len(education) > 3:
                education_text += "; …"
            lines.append(f"🎓 База по образованию: {esc(education_text)}")
        if interests:
            interests_text = ", ".join(skill[:70] for skill in interests[:5])
            if len(interests) > 5:
                interests_text += " и др."
            lines.append(f"💡 Личные интересы (не опыт): {esc(interests_text)}")
        if learnable:
            learnable_text = ", ".join(skill[:70] for skill in learnable[:5])
            if len(learnable) > 5:
                learnable_text += " и др."
            lines.append(f"📚 Можно освоить: {esc(learnable_text)}")
        if evaluation.missing_skills:
            missing = ", ".join(skill[:70] for skill in evaluation.missing_skills[:5])
            if len(evaluation.missing_skills) > 5:
                missing += " и др."
            lines.append(f"⚠️ Не подтверждено: {esc(missing)}")
        for reason in evaluation.reasons:
            if reason.startswith("Ограничение итоговой оценки"):
                lines.append(f"⛔ {esc(reason)}")
            elif reason.startswith("Структура оценки"):
                lines.append(f"🧮 {esc(reason)}")
        if evaluation.hard_reject_reasons:
            lines.append(
                "⛔ Жёсткие ограничения: "
                + esc("; ".join(reason[:150] for reason in evaluation.hard_reject_reasons[:3]))
            )
        if evaluation.requires_review:
            lines.append("🔎 Требуется дополнительная проверка (можно одобрить вручную).")
        if application is not None and application.status == ApplicationStatus.FAILED.value and application.last_error:
            lines.append(f"❗ Ошибка отправки: {esc(application.last_error[:250])}")

    if show_letter and application is not None and application.cover_letter:
        letter = application.cover_letter
        if len(letter) > 1500:
            letter = letter[:1500].rstrip() + "…"
        lines.append(f"✉️ <b>Сопроводительное письмо</b>\n<blockquote>{esc(letter)}</blockquote>")

    return truncate("\n".join(lines), MAX_MESSAGE_LEN)


def format_vacancy_list_item(
    vacancy: Vacancy, evaluation: Evaluation | None, application: Application | None = None
) -> str:
    icon = DECISION_ICONS.get(evaluation.decision, "🆕") if evaluation is not None else "🆕"
    score = f"{int(round(evaluation.score))}% · " if evaluation is not None else ""
    salary = format_salary_text(vacancy.salary)
    return (
        f"{icon} <b>{esc(truncate(vacancy.title, 70))}</b>\n"
        f"   {score}{esc(vacancy.employer or 'работодатель не указан')} · {esc(salary)}"
    )


def format_cycle_summary(stats: CycleStats, snapshot: SettingsSnapshot) -> str:
    lines = [f"🔄 <b>Цикл поиска</b> ({esc(stats.trigger)}) — {esc(stats.status)}"]
    if stats.skipped_reason == "paused":
        lines.append("⏸ Поиск приостановлен — цикл пропущен.")
        return "\n".join(lines)
    if stats.skipped_reason == "already_running":
        lines.append("⏳ Предыдущий цикл ещё выполняется — запуск пропущен.")
        return "\n".join(lines)
    lines.extend(
        [
            f"🔍 RSS-запросов: {stats.queries_ok}/{stats.queries_total} (ошибок: {stats.queries_failed})",
            f"🆕 Новых вакансий: <b>{stats.new_vacancies}</b> (дублей пропущено: {stats.duplicates_skipped})",
            f"📄 Описаний загружено: {stats.details_loaded} (ошибок: {stats.details_failed})",
            f"🧠 Оценено: {stats.evaluated} — ✅ {stats.suitable}, ⚠️ {stats.needs_review}, ❌ {stats.not_suitable}",
            f"✉️ Подготовлено откликов: {stats.applications_prepared}",
        ]
    )
    if snapshot.is_live_active:
        lines.append(
            f"🚀 Отправлено (подтверждено HH): {stats.applications_sent}; "
            f"ошибок: {stats.applications_failed}; вручную: {stats.applications_manual}"
        )
        if stats.daily_limit_reached:
            lines.append("📨 Дневной лимит откликов достигнут.")
    else:
        lines.append("🧪 Тестовый режим: отклики не отправляются.")
    if snapshot.search_paused:
        lines.append("⏸ Внимание: поиск приостановлен.")
    if stats.errors:
        lines.append("⚠️ Ошибки цикла:")
        for error in stats.errors[:3]:
            lines.append(f"• {esc(truncate(error, 200))}")
    lines.append(f"⏱ Длительность: {stats.duration_seconds:.1f} с")
    return truncate("\n".join(lines), MAX_MESSAGE_LEN)


def format_scheduler_info(scheduler_running: bool, next_run: datetime | None) -> str:
    if not scheduler_running:
        return "планировщик не запущен"
    return f"следующий цикл: {format_dt(next_run)}"


def format_last_cycle(last_cycle: dict[str, str]) -> str:
    if not last_cycle.get("last_cycle_at"):
        return "цикл ещё не запускался"
    at = format_dt_short(last_cycle.get("last_cycle_at"))
    status = last_cycle.get("last_cycle_status") or "—"
    trigger = last_cycle.get("last_cycle_trigger") or "—"
    parts = [f"{at} ({trigger}, {status})"]
    if last_cycle.get("last_cycle_new_vacancies") is not None:
        parts.append(
            f"новых: {last_cycle.get('last_cycle_new_vacancies', '0')}, "
            f"подходит: {last_cycle.get('last_cycle_suitable', '0')}, "
            f"проверка: {last_cycle.get('last_cycle_needs_review', '0')}, "
            f"отправлено: {last_cycle.get('last_cycle_sent', '0')}"
        )
    if last_cycle.get("last_cycle_error"):
        parts.append(f"ошибка: {truncate(last_cycle['last_cycle_error'], 160)}")
    return "; ".join(parts)


def format_stats(
    stats: dict, snapshot: SettingsSnapshot, last_cycle: dict[str, str] | None = None
) -> str:
    sent_today = int(stats.get("applications_sent_today", 0))
    remaining = max(0, snapshot.daily_application_limit - sent_today)
    last_cycle_line = (
        f"🕘 Последний цикл: {esc(format_last_cycle(last_cycle))}"
        if last_cycle
        else "🕘 Последний цикл: смотрите /status"
    )
    lines = [
        "📊 <b>Статистика</b>",
        f"Режим: {mode_label(snapshot)}",
        f"Поиск: {pause_label(snapshot)} · интервал {snapshot.search_interval_minutes} мин.",
        "",
        f"🗂 Всего вакансий в базе: {stats.get('vacancies_total', 0)}",
        f"🆕 Ожидают обработки: {stats.get('vacancies_new', 0)} · ошибки описаний: {stats.get('vacancies_details_failed', 0)}",
        f"🧠 Оценено всего: {stats.get('evaluations_total', 0)} "
        f"(✅ {stats.get('suitable', 0)}, ⚠️ {stats.get('needs_review', 0)}, ❌ {stats.get('not_suitable', 0)})",
        f"Сегодня оценено: {stats.get('evaluated_today', 0)} "
        f"(✅ {stats.get('suitable_today', 0)}, ⚠️ {stats.get('needs_review_today', 0)})",
        "",
        f"✉️ Откликов подготовлено: {stats.get('applications_prepared', 0)}",
        f"🚀 Отправлено всего: {stats.get('applications_sent_total', 0)}",
        f"📨 Отправлено сегодня: {sent_today} из {snapshot.daily_application_limit} (осталось {remaining})",
        f"❗ Ошибок отправки: {stats.get('applications_failed', 0)} · ручной отклик: {stats.get('applications_manual_required', 0)}",
        "",
        f"📋 Записей в журнале: {stats.get('logs_total', 0)} (ошибок: {stats.get('logs_errors', 0)}, предупреждений: {stats.get('logs_warnings', 0)})",
        last_cycle_line,
    ]
    return truncate("\n".join(lines))


def format_status_text(
    snapshot: SettingsSnapshot,
    stats: dict,
    readiness: dict,
    scheduler_running: bool,
    next_run: datetime | None,
    last_cycle: dict[str, str],
) -> str:
    sent_today = int(stats.get("applications_sent_today", 0))
    remaining = max(0, snapshot.daily_application_limit - sent_today)
    lines = [
        "🤖 <b>Состояние HH Job Bot</b>",
        f"Режим: {mode_label(snapshot)}",
        f"Поиск: {pause_label(snapshot)} · интервал {snapshot.search_interval_minutes} мин.",
        f"Планировщик: {'работает' if scheduler_running else 'остановлен'} · {esc(format_scheduler_info(scheduler_running, next_run))}",
        f"Последний цикл: {esc(format_last_cycle(last_cycle))}",
        "",
        f"💰 Минимум: {snapshot.min_salary} {snapshot.currency} · 🎯 порог: {snapshot.min_match_score}%",
        f"📨 Лимит откликов: {sent_today}/{snapshot.daily_application_limit} за сегодня (осталось {remaining})",
        f"📄 Описаний за цикл: {snapshot.max_details_per_cycle} · задержка HH: {snapshot.request_delay_seconds} с",
        f"🧭 Форматы: удалённо {'✅' if snapshot.remote_enabled else '⛔'}, офис Нальчик {'✅' if snapshot.office_nalchik_enabled else '⛔'}",
        "",
        f"🔑 OAuth HH: настраивается {'✅' if readiness.get('oauth_configured') else '❌'} · "
        f"токен {'✅' if readiness.get('token_ready') else '❌'} · "
        f"ID резюме {'✅' if readiness.get('resume_id_set') else '❌'}",
    ]
    return truncate("\n".join(lines))


def format_search_settings(snapshot: SettingsSnapshot) -> str:
    return (
        "🔍 <b>Настройки поиска</b>\n\n"
        f"⏱ Интервал: <b>{snapshot.search_interval_minutes} мин.</b>\n"
        f"🎯 Порог соответствия: <b>{snapshot.min_match_score}%</b>\n"
        f"📄 Максимум описаний за цикл: <b>{snapshot.max_details_per_cycle}</b>\n"
        f"⏳ Задержка между запросами к HH: <b>{snapshot.request_delay_seconds} с</b>\n\n"
        f"🧭 Удалённая работа по России: {'✅ включена' if snapshot.remote_enabled else '⛔ выключена'}\n"
        f"🏢 Офис в Нальчике: {'✅ включён' if snapshot.office_nalchik_enabled else '⛔ выключен'}\n\n"
        "Поисковые запросы можно менять в разделе «Поисковые запросы»."
    )


def format_salary_settings(snapshot: SettingsSnapshot) -> str:
    min_salary_display = f"{int(snapshot.min_salary):,}".replace(",", " ")
    return (
        "💰 <b>Настройки зарплаты</b>\n\n"
        f"Минимальная зарплата: <b>{min_salary_display} {snapshot.currency}</b>\n\n"
        "• Если зарплата явно указана и ниже минимума — вакансия исключается.\n"
        "• Если зарплата не указана, в иностранной валюте или не за месяц — вакансия не исключается, "
        "а отправляется на дополнительную проверку."
    )


def format_limit_settings(snapshot: SettingsSnapshot) -> str:
    name = snapshot.candidate_name or "не указана"
    return (
        "📨 <b>Лимит откликов</b>\n\n"
        f"Максимум откликов в сутки: <b>{snapshot.daily_application_limit}</b>\n"
        f"Максимум отправок за один цикл: <b>{snapshot.max_sends_per_cycle}</b>\n"
        f"Подпись в письмах: <b>{esc(name)}</b>\n\n"
        "Дневной лимит учитывает только отклики, подтверждённые HeadHunter (HTTP 201)."
    )


def format_automation(
    snapshot: SettingsSnapshot,
    readiness: dict,
    scheduler_running: bool,
    next_run: datetime | None,
    last_cycle: dict[str, str],
) -> str:
    return (
        "⚙️ <b>Автоматизация</b>\n\n"
        f"Режим отправки: <b>{mode_label(snapshot)}</b>\n"
        f"Поиск: <b>{pause_label(snapshot)}</b> · интервал {snapshot.search_interval_minutes} мин.\n"
        f"Планировщик: {'работает' if scheduler_running else 'остановлен'} "
        f"({esc(format_scheduler_info(scheduler_running, next_run))})\n"
        f"Последний цикл: {esc(format_last_cycle(last_cycle))}\n\n"
        f"Готовность к реальным откликам:\n"
        f"• OAuth настроен: {'✅' if readiness.get('oauth_configured') else '❌'}\n"
        f"• Токен доступен: {'✅' if readiness.get('token_ready') else '❌'}\n"
        f"• ID резюме: {'✅ ' + esc(readiness.get('resume_id', '')) if readiness.get('resume_id_set') else '❌'}\n"
        f"• Отправитель: {'✅' if readiness.get('sender_ready') else '❌'}\n\n"
        "Реальный режим требует явного подтверждения и включается только при готовности OAuth и ID резюме. "
        "В тестовом режиме отклики и письма готовятся и сохраняются, но не отправляются."
    )


def format_confirm_live(snapshot: SettingsSnapshot, readiness: dict) -> str:
    sent = "—"
    return (
        "🚀 <b>Подтверждение реальной отправки откликов</b>\n\n"
        "Вы собираетесь включить <b>реальный режим</b>. Бот будет отправлять отклики "
        "с сопроводительными письмами через официальный API HeadHunter от вашего имени.\n\n"
        f"• Дневной лимит: <b>{snapshot.daily_application_limit}</b> откликов\n"
        f"• Лимит за цикл: <b>{snapshot.max_sends_per_cycle}</b>\n"
        f"• Вакансии с решением «подходит» и оценкой ≥ {snapshot.min_match_score}%\n"
        f"• Резюме: <code>{esc(readiness.get('resume_id', ''))}</code>\n"
        f"• OAuth-токен: {'✅ готов' if readiness.get('token_ready') else '❌ нет'}\n\n"
        "Реальные отклики нельзя отменить после отправки. Вакансии с неизвестной зарплатой "
        "и требующие проверки автоматически не отправляются.\n\n"
        "Нажмите «Подтверждаю реальную отправку», чтобы включить режим."
    )


def format_not_ready_live(readiness: dict) -> str:
    lines = [
        "🚀 <b>Реальный режим пока недоступен</b>",
        "",
        "Для реальной отправки откликов необходимы:",
    ]
    if not readiness.get("oauth_configured"):
        lines.append("• ❌ OAuth-приложение HH: задайте HH_CLIENT_ID, HH_CLIENT_SECRET, HH_REDIRECT_URI в .env")
    if not readiness.get("token_ready"):
        lines.append("• ❌ OAuth-токен: выполните `python main.py --oauth-url`, затем `python main.py --oauth-exchange КОД`")
    if not readiness.get("resume_id_set"):
        lines.append("• ❌ ID резюме: нажмите «Изменить ID резюме» и отправьте ID из личного кабинета HH")
    if not readiness.get("sender_ready"):
        lines.append("• ❌ Отправитель не инициализирован (нужен OAuth-токен)")
    lines.append("")
    lines.append("Пароль от HH не используется и не хранится. Пока режим остаётся тестовым.")
    return "\n".join(lines)


def format_oauth_info(readiness: dict, env_user_agent: str) -> str:
    lines = [
        "🔑 <b>OAuth HeadHunter и резюме</b>",
        "",
        f"OAuth-приложение настроено: {'✅' if readiness.get('oauth_configured') else '❌'}",
        f"Access-токен: {'✅ есть' if readiness.get('has_access_token') else '❌ нет'}",
        f"Refresh-токен: {'✅ есть' if readiness.get('has_refresh_token') else '❌ нет'}",
        f"Токен доступен: {'✅' if readiness.get('token_ready') else '❌'}",
        f"ID резюме: {'✅ ' + esc(readiness.get('resume_id', '')) if readiness.get('resume_id_set') else '❌ не указан'}",
        f"User-Agent: {esc(env_user_agent)}",
        "",
        "Как получить токен (без пароля от HH):",
        "1. Зарегистрируйте приложение на dev.hh.ru и укажите redirect_uri в .env (HH_REDIRECT_URI).",
        "2. Выполните в терминале: <code>python main.py --oauth-url</code> и откройте ссылку.",
        "3. После входа скопируйте код из адресной строки redirect_uri.",
        "4. Выполните: <code>python main.py --oauth-exchange ВАШ_КОД</code>.",
        "Токены сохранятся в .env и не попадают в логи. Пароль от HH боту не нужен.",
        "",
        "ID резюме можно посмотреть в личном кабинете HH (страница резюме).",
    ]
    return "\n".join(lines)


def format_templates_info(snapshot: SettingsSnapshot) -> str:
    placeholders = ", ".join("{" + p + "}" for p in TEMPLATE_PLACEHOLDERS)
    return (
        "✉️ <b>Шаблоны сопроводительных писем</b>\n\n"
        f"Допустимые плейсхолдеры: <code>{esc(placeholders)}</code>\n"
        "Письмо генерируется только из подтверждённых фактов кандидата; язык выбирается по языку вакансии.\n\n"
        f"<b>RU</b> (первые 400 символов):\n<pre>{esc(truncate(snapshot.template_ru, 400))}</pre>\n"
        f"<b>EN</b> (первые 400 символов):\n<pre>{esc(truncate(snapshot.template_en, 400))}</pre>"
    )


def format_queries(queries: list[SearchQuery]) -> str:
    if not queries:
        return (
            "📝 <b>Поисковые запросы</b>\n\nСписок пуст. Нажмите «Добавить направление» "
            "или «Сбросить к стандартным»."
        )
    lines = [
        "📝 <b>Поисковые запросы</b>",
        "",
        "Нажмите на направление, чтобы изменить запрос, включить или выключить его.",
        "Каждое включённое направление ищется удалённо по России и в офисе Нальчика (если формат включён в настройках поиска).",
        "",
    ]
    for index, query in enumerate(queries, start=1):
        icon = "✅" if query.enabled else "⛔"
        lines.append(f"{index}. {icon} <b>{esc(query.direction)}</b> — <code>{esc(query.query)}</code>")
    return truncate("\n".join(lines))


def format_query_card(query: SearchQuery) -> str:
    return (
        "📝 <b>Поисковое направление</b>\n\n"
        f"Название: <b>{esc(query.direction)}</b>\n"
        f"Поисковый запрос: <code>{esc(query.query)}</code>\n"
        f"Статус: {'✅ включено' if query.enabled else '⛔ выключено'}"
    )


def format_logs(logs: list[LogEntry]) -> str:
    if not logs:
        return "📋 <b>Логи и ошибки</b>\n\nЗаписей пока нет."
    lines = ["📋 <b>Логи и ошибки</b> (последние записи)", ""]
    for log in logs:
        icon = {"ERROR": "🔴", "WARNING": "🟠", "INFO": "🔵"}.get(log.level, "⚪")
        lines.append(
            f"{icon} {esc(format_dt_short(log.created_at))} · <code>{esc(log.event)}</code>\n"
            f"   {esc(truncate(log.message, 220))}"
        )
    return truncate("\n".join(lines))


def format_history(rows: list[tuple[Application, Vacancy]]) -> str:
    if not rows:
        return "📜 <b>История откликов</b>\n\nОткликов пока нет."
    lines = ["📜 <b>История откликов</b>", ""]
    for application, vacancy in rows:
        status_label = APPLICATION_STATUS_LABELS.get(application.status, application.status)
        when = format_dt_short(application.sent_at or application.prepared_at or application.created_at)
        lines.append(
            f"• <b>{esc(truncate(vacancy.title, 60))}</b> — {esc(vacancy.employer or 'работодатель не указан')}\n"
            f"   {esc(status_label)} · {esc(when)} · режим: {esc(application.mode)}"
        )
        if application.sent_at:
            lines.append(f"   Отправлен: {esc(format_dt_short(application.sent_at))}")
        if application.last_error and application.status in (
            ApplicationStatus.FAILED.value,
            ApplicationStatus.MANUAL_REQUIRED.value,
        ):
            lines.append(f"   Примечание: {esc(truncate(application.last_error, 140))}")
    return truncate("\n".join(lines))


def format_main_menu(snapshot: SettingsSnapshot) -> str:
    return (
        "🤖 <b>HH Job Bot</b> — автоматический поиск вакансий на HeadHunter\n\n"
        f"Режим: {mode_label(snapshot)}\n"
        f"Поиск: {pause_label(snapshot)}\n\n"
        "Выберите раздел:"
    )


def format_help(snapshot: SettingsSnapshot) -> str:
    return (
        "ℹ️ <b>Справка HH Job Bot</b>\n\n"
        "<b>Команды</b>\n"
        "/start — главное меню\n"
        "/status — состояние бота и готовность OAuth\n"
        "/stats — статистика\n"
        "/vacancies — последние подходящие вакансии\n"
        "/settings — настройки\n"
        "/pause — приостановить поиск\n"
        "/resume — возобновить поиск\n"
        "/logs — логи и ошибки\n"
        "/cancel — отменить ввод\n"
        "/help — эта справка\n\n"
        "<b>Как это работает</b>\n"
        "• Вакансии ищутся через RSS HeadHunter каждые 30 минут (интервал настраивается).\n"
        "• Жёсткие фильтры: зарплата ниже минимума, офис вне Нальчика, явные признаки мошенничества.\n"
        "• Неизвестная зарплата не исключает вакансию, а отправляет её на дополнительную проверку.\n"
        "• Оценка соответствия 0–100% детерминированная: навыки, опыт, образование, английский, формат, условия.\n"
        "• В тестовом режиме отклики и письма готовятся, но не отправляются.\n"
        "• Реальный режим включается только вручную с подтверждением, при наличии OAuth и ID резюме.\n\n"
        f"Текущий режим: {mode_label(snapshot)}\n"
        "Управление доступно только владельцу (TELEGRAM_OWNER_ID)."
    )
