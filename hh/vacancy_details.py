"""Загрузка и разбор публичной страницы вакансии HeadHunter.

На странице вакансии есть HTML-безопасный JSON в шаблоне
``<template id="HH-Lux-InitialState">``. В нём по пути
``vacancyView.vacancyFull.vacancy`` лежат описание, зарплата, формат работы,
опыт, ключевые навыки и языки. Если состояние недоступно, используется
резервный разбор JSON-LD (schema.org JobPosting).

Клиент делает не более одного запроса на вакансию (плюс один retry при
временной ошибке/429), соблюдает задержку между запросами и не обходит
CAPTCHA/антибот-защиту.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
import time
from typing import Any, Callable

import requests

from database.models import Salary, VacancyDetails, format_salary_text, normalize_currency
from hh.vacancy_parser import html_to_text

logger = logging.getLogger(__name__)

VACANCY_URL = "https://hh.ru/vacancy/{hh_id}"

_INITIAL_STATE_RE = re.compile(
    r"<template[^>]*\bid=[\"']HH-Lux-InitialState[\"'][^>]*>(.*?)</template>",
    re.DOTALL | re.IGNORECASE,
)
_LD_JSON_RE = re.compile(
    r"<script[^>]*\btype=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)
_CAPTCHA_MARKERS = ("подтвердите, что вы не робот", "captcha", "are you not a robot", "smartcaptcha")


class DetailsParseError(ValueError):
    """Не удалось извлечь данные вакансии из HTML."""


class VacancyDetailsError(RuntimeError):
    """Ошибка загрузки публичной страницы вакансии."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "details_error",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable


def extract_initial_state(html_text: str) -> dict[str, Any] | None:
    """Достать и распарсить JSON из ``HH-Lux-InitialState``."""
    match = _INITIAL_STATE_RE.search(html_text or "")
    if not match:
        return None
    raw = html_lib.unescape(match.group(1).strip())
    for candidate in (raw, html_lib.unescape(raw)):
        try:
            data = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _salary_from_compensation(compensation: Any) -> Salary | None:
    if not isinstance(compensation, dict):
        return None
    salary = Salary(
        from_=_as_int(compensation.get("from")),
        to=_as_int(compensation.get("to")),
        currency=normalize_currency(
            compensation.get("currencyCode") or compensation.get("currency")
        ),
        gross=compensation.get("gross") if isinstance(compensation.get("gross"), bool) else None,
        period=str(compensation.get("mode") or "MONTH").upper(),
    )
    if salary.has_amount:
        salary.text = format_salary_text(salary)
    return salary


def _work_formats_from_state(vacancy: dict[str, Any], short: dict[str, Any]) -> tuple[list[str], str | None]:
    raw_formats = vacancy.get("workFormats") or short.get("workFormats") or []
    work_formats = [str(item).upper() for item in raw_formats if item]
    work_schedule = short.get("workSchedule") or vacancy.get("workSchedule")
    if not work_formats and work_schedule:
        if work_schedule == "remote":
            work_formats = ["REMOTE"]
        elif work_schedule == "watch":
            work_formats = ["FIELD_WORK"]
        elif work_schedule in ("fullDay", "shift", "flexible"):
            work_formats = ["ON_SITE"]
    return work_formats, work_schedule


def _normalize_languages(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _details_from_state(state: dict[str, Any]) -> VacancyDetails | None:
    container = state.get("vacancyView")
    if not isinstance(container, dict):
        return None
    full = container.get("vacancyFull")
    if not isinstance(full, dict):
        return None
    vacancy = full.get("vacancy")
    if not isinstance(vacancy, dict):
        return None
    if not (vacancy.get("description") or vacancy.get("name")):
        return None

    vacancy_id = str(vacancy.get("vacancyId") or "")
    statuses = state.get("applicantVacancyResponseStatuses")
    short: dict[str, Any] = {}
    if isinstance(statuses, dict) and vacancy_id:
        status_entry = statuses.get(vacancy_id)
        if isinstance(status_entry, dict) and isinstance(status_entry.get("shortVacancy"), dict):
            short = status_entry["shortVacancy"]

    company = vacancy.get("company") if isinstance(vacancy.get("company"), dict) else {}
    area = vacancy.get("area") if isinstance(vacancy.get("area"), dict) else {}
    address = vacancy.get("address") if isinstance(vacancy.get("address"), dict) else {}
    status = vacancy.get("status") if isinstance(vacancy.get("status"), dict) else {}

    description_html = vacancy.get("description") or ""
    work_formats, work_schedule = _work_formats_from_state(vacancy, short)
    address_text = address.get("displayName")
    if not address_text:
        parts = [address.get("city"), address.get("street"), address.get("building")]
        address_text = ", ".join(str(part) for part in parts if part) or None

    area_id = area.get("id")
    closed = bool(
        vacancy.get("closedForApplicants")
        or short.get("closedForApplicants")
        or vacancy.get("archived")
        or status.get("archived")
        or status.get("disabled")
        or status.get("hiddenInArchive")
    )
    key_skills = [str(skill) for skill in (vacancy.get("keySkills") or []) if skill]
    languages = _normalize_languages(vacancy.get("languages"))

    return VacancyDetails(
        description=html_to_text(description_html),
        description_html=description_html,
        salary=_salary_from_compensation(vacancy.get("compensation")),
        work_formats=work_formats,
        work_schedule=work_schedule,
        experience=vacancy.get("workExperience") or short.get("workExperience"),
        employment=vacancy.get("employmentForm") or short.get("employmentForm") or short.get("employment"),
        key_skills=key_skills,
        languages=languages,
        title=vacancy.get("name"),
        employer=company.get("name"),
        region=area.get("name"),
        area_id=str(area_id) if area_id is not None else None,
        country_code=area.get("countryIsoCode"),
        address=address_text,
        published_at=vacancy.get("publicationTimeIso") or short.get("publicationTimeIso"),
        valid_through=vacancy.get("validToTimeIso"),
        closed_for_applicants=closed,
        response_letter_required=bool(
            short.get("responseLetterRequired") or vacancy.get("responseLetterRequired")
        ),
        source="hh_page",
    )


def _find_job_posting(data: Any) -> dict[str, Any] | None:
    if isinstance(data, dict):
        if data.get("@type") == "JobPosting":
            return data
        graph = data.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                found = _find_job_posting(item)
                if found:
                    return found
    elif isinstance(data, list):
        for item in data:
            found = _find_job_posting(item)
            if found:
                return found
    return None


def _job_location_name(job_location: Any) -> str | None:
    locations = job_location if isinstance(job_location, list) else [job_location]
    names: list[str] = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        address = location.get("address")
        if isinstance(address, dict):
            name = address.get("addressLocality") or address.get("addressRegion")
            if name:
                names.append(str(name))
    if not names:
        return None
    unique: list[str] = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return ", ".join(unique)


def _details_from_json_ld(html_text: str) -> VacancyDetails | None:
    for match in _LD_JSON_RE.finditer(html_text or ""):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        posting = _find_job_posting(data)
        if not posting:
            continue
        description_html = posting.get("description") or ""
        salary_data = posting.get("baseSalary") if isinstance(posting.get("baseSalary"), dict) else {}
        value = salary_data.get("value") if isinstance(salary_data.get("value"), dict) else {}
        salary = Salary(
            from_=_as_int(value.get("minValue")),
            to=_as_int(value.get("maxValue") if value.get("maxValue") is not None else value.get("value")),
            currency=normalize_currency(salary_data.get("currency")),
            period=str(value.get("unitText") or "MONTH").upper(),
        )
        if salary.has_amount:
            salary.text = format_salary_text(salary)
        employer = None
        org = posting.get("hiringOrganization")
        if isinstance(org, dict):
            employer = org.get("name")
        elif isinstance(org, str):
            employer = org
        identifier = posting.get("identifier")
        published_at = posting.get("datePosted")
        return VacancyDetails(
            description=html_to_text(description_html),
            description_html=description_html,
            salary=salary if salary.has_amount else None,
            work_formats=[],  # JSON-LD не содержит формата работы; он определяется по тексту
            title=posting.get("title"),
            employer=str(employer) if employer else None,
            region=_job_location_name(posting.get("jobLocation")),
            published_at=str(published_at) if published_at else None,
            closed_for_applicants=False,
            source="hh_page_ld",
        )
    return None


def parse_vacancy_page(html_text: str) -> VacancyDetails:
    """Разобрать публичную страницу вакансии (state JSON или JSON-LD)."""
    if not html_text or not html_text.strip():
        raise DetailsParseError("Пустая страница вакансии")
    state = extract_initial_state(html_text)
    if state is not None:
        details = _details_from_state(state)
        if details is not None:
            return details
    details = _details_from_json_ld(html_text)
    if details is not None:
        return details
    raise DetailsParseError("На странице не найдены данные вакансии")


class HHVacancyDetailsClient:
    """Клиент загрузки публичной страницы вакансии."""

    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 30.0,
        session: Any | None = None,
        delay_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        max_retries: int = 1,
        retry_backoff: float = 2.0,
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = session if session is not None else requests.Session()
        self.delay_seconds = max(0.0, float(delay_seconds))
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: float | None = None
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    def _throttle(self) -> None:
        if self.delay_seconds <= 0:
            return
        now = self._monotonic()
        if self._last_request_at is not None:
            wait = self.delay_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._monotonic()

    @staticmethod
    def build_url(hh_id: str) -> str:
        return VACANCY_URL.format(hh_id=hh_id)

    def fetch(self, hh_id: str) -> VacancyDetails:
        hh_id = str(hh_id).strip()
        if not hh_id.isdigit():
            raise VacancyDetailsError(
                f"Некорректный идентификатор вакансии: {hh_id!r}", code="invalid_id"
            )
        url = self.build_url(hh_id)
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
        }
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._session.get(url, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    attempt += 1
                    logger.warning(
                        "Vacancy page network error for %s (%s), retry %s",
                        hh_id,
                        type(exc).__name__,
                        attempt,
                    )
                    self._sleep(self.retry_backoff)
                    continue
                raise VacancyDetailsError(
                    f"Сетевая ошибка при загрузке вакансии: {type(exc).__name__}",
                    code="network_error",
                    retryable=True,
                ) from exc

            status = getattr(response, "status_code", 0)
            if status == 200:
                body = response.text
                try:
                    return parse_vacancy_page(body)
                except DetailsParseError as exc:
                    low = (body or "").lower()
                    if any(marker in low for marker in _CAPTCHA_MARKERS):
                        raise VacancyDetailsError(
                            "HeadHunter запросил проверку CAPTCHA; загрузка описаний остановлена",
                            status_code=200,
                            code="captcha",
                        ) from exc
                    raise VacancyDetailsError(
                        f"Не удалось разобрать страницу вакансии: {exc}",
                        status_code=200,
                        code="parse_error",
                    ) from exc

            if status == 429 or status in (500, 502, 503, 504):
                if attempt < self.max_retries:
                    attempt += 1
                    headers_obj = getattr(response, "headers", {}) or {}
                    try:
                        retry_after = float(headers_obj.get("Retry-After", 0) or 0)
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    self._sleep(min(max(retry_after, self.retry_backoff), 15.0))
                    continue
                if status == 429:
                    raise VacancyDetailsError(
                        "HeadHunter ограничил частоту запросов (HTTP 429)",
                        status_code=429,
                        code="rate_limited",
                        retryable=True,
                    )
                raise VacancyDetailsError(
                    f"Временная ошибка страницы вакансии (HTTP {status})",
                    status_code=status,
                    code="http_error",
                    retryable=True,
                )

            if status == 404:
                raise VacancyDetailsError(
                    "Вакансия не найдена или удалена (HTTP 404)", status_code=404, code="not_found"
                )
            if status in (401, 403):
                raise VacancyDetailsError(
                    f"Доступ к странице вакансии запрещён (HTTP {status}); обход защиты не выполняется",
                    status_code=status,
                    code="forbidden",
                )
            raise VacancyDetailsError(
                f"Неожиданный ответ страницы вакансии (HTTP {status})",
                status_code=status,
                code="http_error",
            )
