"""Вспомогательные функции для тестовых данных."""

from __future__ import annotations

import html
import json
from typing import Any


def build_state_page(
    *,
    vacancy_id: str = "133821276",
    name: str = "Специалист поддержки",
    description_html: str = "<p>Описание вакансии</p><ul><li>Первое</li><li>Второе</li></ul>",
    employer: str = "Контур",
    area_name: str = "Екатеринбург",
    area_id: int = 3,
    country_code: str = "RU",
    address: str = "Екатеринбург, улица Гоголя, 44",
    compensation: dict[str, Any] | None = None,
    work_formats: list[str] | None = None,
    work_experience: str = "noExperience",
    work_schedule: str = "remote",
    key_skills: list[str] | None = None,
    languages: list[dict[str, Any]] | None = None,
    closed_for_applicants: bool = False,
    response_letter_required: bool = False,
    publication_time: str = "2026-12-18T18:33:01.928+03:00",
    archived: bool = False,
) -> str:
    if compensation is None:
        compensation = {
            "from": 46000,
            "to": 70000,
            "currencyCode": "RUR",
            "gross": False,
            "mode": "MONTH",
        }
    if work_formats is None:
        work_formats = ["REMOTE"]
    if key_skills is None:
        key_skills = ["Техническая поддержка", "Грамотная речь", "Пользователь ПК"]
    vacancy = {
        "vacancyId": vacancy_id,
        "name": name,
        "description": description_html,
        "status": {"archived": archived, "disabled": False, "hiddenInArchive": False},
        "company": {"id": 1, "name": employer},
        "area": {"id": area_id, "name": area_name, "countryIsoCode": country_code},
        "address": {"displayName": address},
        "compensation": compensation,
        "closedForApplicants": closed_for_applicants,
        "publicationTimeIso": publication_time,
        "validToTimeIso": "2027-01-17T18:33:01.918+03:00",
        "workExperience": work_experience,
        "employmentForm": "FULL",
        "workFormats": work_formats,
        "keySkills": key_skills,
        "languages": languages or [],
    }
    state = {
        "vacancyView": {"vacancyFull": {"vacancy": vacancy}},
        "applicantVacancyResponseStatuses": {
            vacancy_id: {
                "shortVacancy": {
                    "vacancyId": vacancy_id,
                    "workSchedule": work_schedule,
                    "workFormats": work_formats,
                    "workExperience": work_experience,
                    "compensation": compensation,
                    "closedForApplicants": closed_for_applicants,
                    "responseLetterRequired": response_letter_required,
                }
            }
        },
    }
    escaped = html.escape(json.dumps(state, ensure_ascii=False), quote=True)
    return (
        "<!DOCTYPE html><html><head><title>Вакансия</title></head><body>"
        f'<template style="display:none" id="HH-Lux-InitialState">{escaped}</template>'
        "</body></html>"
    )


def build_ld_page(
    *,
    title: str = "Системный администратор",
    description_html: str = "<p>Поддержка пользователей и настройка офисной техники.</p>",
    employer: str = "Ромашка",
    locality: str = "Нальчик",
    min_value: int | None = 55000,
    max_value: int | None = 75000,
    currency: str = "RUB",
) -> str:
    value: dict[str, Any] = {"@type": "QuantitativeValue", "unitText": "MONTH"}
    if min_value is not None:
        value["minValue"] = min_value
    if max_value is not None:
        value["maxValue"] = max_value
    posting = {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": title,
        "description": description_html,
        "datePosted": "2026-12-20T10:00:00+03:00",
        "hiringOrganization": {"@type": "Organization", "name": employer},
        "jobLocation": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": locality,
                "addressCountry": "RU",
            },
        },
        "baseSalary": {
            "@type": "MonetaryAmount",
            "currency": currency,
            "value": value,
        },
        "identifier": {"@type": "PropertyValue", "value": "999"},
    }
    return (
        "<!DOCTYPE html><html><head>"
        '<script type="application/ld+json">'
        + json.dumps(posting, ensure_ascii=False)
        + "</script></head><body>no initial state here</body></html>"
    )


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        text: str = "",
        headers: dict[str, str] | None = None,
        json_data: Any = None,
    ):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self._json_data = json_data

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)


class FakeSession:
    """Фейковая сессия requests для проверки клиентов без сети."""

    def __init__(self, responses: list[Any] | None = None, exc: Exception | None = None):
        self.responses = list(responses or [])
        self.exc = exc
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any):
        self.calls.append({"method": "GET", "url": url, **kwargs})
        if self.exc is not None:
            raise self.exc
        if not self.responses:
            raise AssertionError("FakeSession: неожиданный запрос")
        return self.responses.pop(0)

    def post(self, url: str, **kwargs: Any):
        self.calls.append({"method": "POST", "url": url, **kwargs})
        if self.exc is not None:
            raise self.exc
        if not self.responses:
            raise AssertionError("FakeSession: неожиданный запрос")
        return self.responses.pop(0)

    def delete(self, url: str, **kwargs: Any):
        self.calls.append({"method": "DELETE", "url": url, **kwargs})
        if self.exc is not None:
            raise self.exc
        if not self.responses:
            raise AssertionError("FakeSession: неожиданный запрос")
        return self.responses.pop(0)

    def close(self) -> None:
        pass
