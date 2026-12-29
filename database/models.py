"""Модели данных предметной области."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

CURRENCY_ALIASES = {
    "RUR": "RUB",
    "RUB": "RUB",
    "₽": "RUB",
    "РУБ": "RUB",
    "USD": "USD",
    "$": "USD",
    "ДОЛЛ": "USD",
    "EUR": "EUR",
    "€": "EUR",
    "ЕВРО": "EUR",
    "KZT": "KZT",
    "₸": "KZT",
    "ТЕНГЕ": "KZT",
    "BYN": "BYN",
    "GBP": "GBP",
    "£": "GBP",
    "UAH": "UAH",
    "ГРН": "UAH",
    "У.Е.": "UNKNOWN",
}


def normalize_currency(value: str | None) -> str | None:
    """Привести обозначение валюты к ISO-коду (RUR -> RUB и т.п.)."""
    if not value:
        return None
    cleaned = value.strip().upper().rstrip(".")
    if not cleaned:
        return None
    if cleaned in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[cleaned]
    for alias, code in CURRENCY_ALIASES.items():
        if len(alias) > 1 and alias.isalpha() and cleaned.startswith(alias):
            return code
    return cleaned


class Decision(str, Enum):
    SUITABLE = "suitable"
    NOT_SUITABLE = "not_suitable"
    NEEDS_REVIEW = "needs_review"


DECISION_LABELS = {
    Decision.SUITABLE.value: "подходит",
    Decision.NOT_SUITABLE.value: "не подходит",
    Decision.NEEDS_REVIEW.value: "требуется дополнительная проверка",
}


class VacancyStatus(str, Enum):
    NEW = "new"
    PROCESSED = "processed"
    DETAILS_FAILED = "details_failed"


class ApplicationStatus(str, Enum):
    PREPARED = "prepared"
    SENT = "sent"
    FAILED = "failed"
    MANUAL_REQUIRED = "manual_required"


APPLICATION_STATUS_LABELS = {
    ApplicationStatus.PREPARED.value: "отклик подготовлен (не отправлен)",
    ApplicationStatus.SENT.value: "отклик отправлен",
    ApplicationStatus.FAILED.value: "ошибка отправки",
    ApplicationStatus.MANUAL_REQUIRED.value: "требуется отклик на сайте работодателя",
}

FORMAT_LABELS = {
    "REMOTE": "удалённо",
    "HYBRID": "гибрид",
    "ON_SITE": "офис",
    "FIELD_WORK": "разъездная работа",
}


class AutomationMode(str, Enum):
    TEST = "test"
    LIVE = "live"


@dataclass
class Salary:
    """Зарплата из RSS или страницы вакансии."""

    from_: int | None = None
    to: int | None = None
    currency: str | None = None
    gross: bool | None = None
    period: str | None = "MONTH"
    text: str | None = None

    @property
    def has_amount(self) -> bool:
        return self.from_ is not None or self.to is not None

    @property
    def is_monthly(self) -> bool:
        return self.period in (None, "", "MONTH")

    @property
    def max_amount(self) -> int | None:
        """Наибольшая известная сумма (верхняя граница, иначе нижняя)."""
        if self.to is not None:
            return self.to
        return self.from_

    @property
    def min_amount(self) -> int | None:
        if self.from_ is not None:
            return self.from_
        return self.to


_SALARY_CURRENCY_SYMBOLS = {
    "RUB": "₽",
    "USD": "$",
    "EUR": "€",
    "KZT": "₸",
    "BYN": "BYN",
    "GBP": "£",
    "UAH": "₴",
}
_SALARY_PERIOD_SUFFIXES = {
    "HOUR": " в час",
    "SHIFT": " за смену",
    "DAY": " в день",
    "MONTH": "",
}


def _format_amount(value: int | float) -> str:
    number = int(round(value))
    return f"{number:,}".replace(",", " ")


def format_salary_text(salary: Salary | None) -> str:
    """Человекочитаемая зарплата: «от 50 000 до 80 000 ₽», «не указана»."""
    if salary is None or not salary.has_amount:
        return "не указана"
    symbol = _SALARY_CURRENCY_SYMBOLS.get(
        (salary.currency or "RUB").upper(), (salary.currency or "RUB").upper()
    )
    parts: list[str] = []
    if salary.from_ is not None and salary.to is not None:
        if salary.from_ == salary.to:
            parts.append(f"{_format_amount(salary.from_)} {symbol}")
        else:
            parts.append(f"от {_format_amount(salary.from_)} до {_format_amount(salary.to)} {symbol}")
    elif salary.from_ is not None:
        parts.append(f"от {_format_amount(salary.from_)} {symbol}")
    elif salary.to is not None:
        parts.append(f"до {_format_amount(salary.to)} {symbol}")
    text = "".join(parts)
    text += _SALARY_PERIOD_SUFFIXES.get((salary.period or "MONTH").upper(), "")
    if salary.gross is True:
        text += " до вычета налогов"
    elif salary.gross is False:
        text += " на руки"
    return text


@dataclass
class Vacancy:
    hh_id: str
    title: str
    url: str
    source: str = "hh_rss"
    employer: str | None = None
    region: str | None = None
    area_id: str | None = None
    country_code: str | None = None
    address: str | None = None
    salary: Salary | None = None
    description: str = ""
    description_html: str = ""
    published_at: str | None = None
    valid_through: str | None = None
    work_formats: list[str] = field(default_factory=list)
    work_schedule: str | None = None
    experience: str | None = None
    employment: str | None = None
    key_skills: list[str] = field(default_factory=list)
    languages: list[dict[str, Any]] = field(default_factory=list)
    response_letter_required: bool = False
    closed_for_applicants: bool = False
    details_loaded: bool = False
    detail_attempts: int = 0
    status: str = VacancyStatus.NEW.value
    search_query: str | None = None
    found_at: str | None = None
    updated_at: str | None = None
    id: int | None = None


@dataclass
class VacancyDetails:
    """Данные, полученные с публичной страницы вакансии."""

    description: str = ""
    description_html: str = ""
    salary: Salary | None = None
    work_formats: list[str] = field(default_factory=list)
    work_schedule: str | None = None
    experience: str | None = None
    employment: str | None = None
    key_skills: list[str] = field(default_factory=list)
    languages: list[dict[str, Any]] = field(default_factory=list)
    title: str | None = None
    employer: str | None = None
    region: str | None = None
    area_id: str | None = None
    country_code: str | None = None
    address: str | None = None
    published_at: str | None = None
    valid_through: str | None = None
    closed_for_applicants: bool = False
    response_letter_required: bool = False
    source: str = "hh_page"


@dataclass
class Evaluation:
    vacancy_id: int | None
    score: float
    decision: str
    reasons: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    hard_reject_reasons: list[str] = field(default_factory=list)
    requires_review: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    evaluator: str = "rule_based_v1"
    created_at: str | None = None
    updated_at: str | None = None
    id: int | None = None


@dataclass
class Application:
    vacancy_id: int
    hh_vacancy_id: str
    cover_letter: str
    status: str = ApplicationStatus.PREPARED.value
    mode: str = AutomationMode.TEST.value
    resume_id: str | None = None
    attempts: int = 0
    last_error: str | None = None
    last_error_code: str | None = None
    retryable: bool = False
    hh_negotiation_url: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    prepared_at: str | None = None
    sent_at: str | None = None
    id: int | None = None


@dataclass
class SearchQuery:
    id: int
    direction: str
    query: str
    enabled: bool = True
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class LogEntry:
    id: int
    level: str
    event: str
    message: str
    vacancy_hh_id: str | None = None
    details: dict[str, Any] | None = None
    created_at: str | None = None


@dataclass
class CycleStats:
    """Итоги одного цикла поиска."""

    trigger: str = "scheduler"
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float = 0.0
    skipped_reason: str | None = None
    queries_total: int = 0
    queries_ok: int = 0
    queries_failed: int = 0
    rss_items: int = 0
    new_vacancies: int = 0
    duplicates_skipped: int = 0
    details_loaded: int = 0
    details_failed: int = 0
    evaluated: int = 0
    suitable: int = 0
    needs_review: int = 0
    not_suitable: int = 0
    applications_prepared: int = 0
    applications_sent: int = 0
    applications_failed: int = 0
    applications_manual: int = 0
    daily_limit_reached: bool = False
    errors: list[str] = field(default_factory=list)
    status: str = "ok"

    def as_summary_dict(self) -> dict[str, Any]:
        return {
            "trigger": self.trigger,
            "status": self.status,
            "skipped_reason": self.skipped_reason,
            "queries_total": self.queries_total,
            "queries_ok": self.queries_ok,
            "queries_failed": self.queries_failed,
            "rss_items": self.rss_items,
            "new_vacancies": self.new_vacancies,
            "duplicates_skipped": self.duplicates_skipped,
            "details_loaded": self.details_loaded,
            "details_failed": self.details_failed,
            "evaluated": self.evaluated,
            "suitable": self.suitable,
            "needs_review": self.needs_review,
            "not_suitable": self.not_suitable,
            "applications_prepared": self.applications_prepared,
            "applications_sent": self.applications_sent,
            "applications_failed": self.applications_failed,
            "applications_manual": self.applications_manual,
            "daily_limit_reached": self.daily_limit_reached,
            "duration_seconds": round(self.duration_seconds, 2),
            "errors": list(self.errors),
        }
