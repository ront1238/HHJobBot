"""Тесты разбора публичной страницы вакансии и клиента загрузки."""

import pytest
import requests

from hh.vacancy_details import (
    DetailsParseError,
    HHVacancyDetailsClient,
    VacancyDetailsError,
    extract_initial_state,
    parse_vacancy_page,
)
from tests.helpers import FakeResponse, FakeSession, build_ld_page, build_state_page


def test_parse_state_page_extracts_all_fields():
    page = build_state_page(
        vacancy_id="133821276",
        name="Специалист поддержки",
        description_html="<p>Помощь пользователям.</p><ul><li>Обработка обращений</li></ul>",
        employer="Контур",
        area_name="Екатеринбург",
        area_id=3,
        compensation={"from": 46000, "to": 70000, "currencyCode": "RUR", "gross": False, "mode": "MONTH"},
        work_formats=["REMOTE"],
        work_experience="noExperience",
        key_skills=["Техническая поддержка", "Грамотная речь"],
        languages=[{"id": "eng", "name": "Английский", "level": {"id": "b1", "name": "B1"}}],
        response_letter_required=True,
    )
    details = parse_vacancy_page(page)
    assert details.title == "Специалист поддержки"
    assert details.employer == "Контур"
    assert details.region == "Екатеринбург"
    assert details.area_id == "3"
    assert details.country_code == "RU"
    assert "Екатеринбург" in details.address
    assert details.work_formats == ["REMOTE"]
    assert details.work_schedule == "remote"
    assert details.experience == "noExperience"
    assert details.employment == "FULL"
    assert details.key_skills == ["Техническая поддержка", "Грамотная речь"]
    assert details.languages[0]["name"] == "Английский"
    assert details.salary.from_ == 46000
    assert details.salary.to == 70000
    assert details.salary.currency == "RUB"
    assert details.salary.gross is False
    assert details.salary.period == "MONTH"
    assert "Помощь пользователям." in details.description
    assert "• Обработка обращений" in details.description
    assert details.description_html.startswith("<p>")
    assert details.published_at.startswith("2026-12-18T18:33:01")
    assert details.response_letter_required is True
    assert details.closed_for_applicants is False
    assert details.source == "hh_page"


def test_parse_office_and_nalchik_fields():
    page = build_state_page(
        area_name="Нальчик",
        area_id=39,
        country_code="RU",
        work_formats=["ON_SITE"],
        work_schedule="fullDay",
        address="Нальчик, проспект Ленина",
    )
    details = parse_vacancy_page(page)
    assert details.work_formats == ["ON_SITE"]
    assert details.area_id == "39"
    assert details.region == "Нальчик"


def test_parse_closed_vacancy():
    page = build_state_page(closed_for_applicants=True, archived=True)
    assert parse_vacancy_page(page).closed_for_applicants is True


def test_parse_no_salary_compensation_is_unknown():
    page = build_state_page(compensation={"from": None, "to": None, "currencyCode": "RUR", "mode": "MONTH"})
    salary = parse_vacancy_page(page).salary
    assert salary is not None
    assert salary.has_amount is False


def test_parse_hourly_salary_sets_period():
    page = build_state_page(compensation={"from": 400, "to": 500, "currencyCode": "RUR", "mode": "HOUR"})
    salary = parse_vacancy_page(page).salary
    assert salary.period == "HOUR"
    assert salary.from_ == 400 and salary.to == 500


def test_fallback_to_json_ld_when_no_initial_state():
    page = build_ld_page(
        title="Системный администратор",
        employer="Ромашка",
        locality="Нальчик",
        min_value=55000,
        max_value=75000,
        currency="RUR",
    )
    details = parse_vacancy_page(page)
    assert details.source == "hh_page_ld"
    assert details.title == "Системный администратор"
    assert details.employer == "Ромашка"
    assert details.region == "Нальчик"
    assert details.salary.from_ == 55000
    assert details.salary.to == 75000
    assert details.salary.currency == "RUB"
    assert "Поддержка пользователей" in details.description
    # Формат работы в JSON-LD отсутствует — определится по тексту в фильтре.
    assert details.work_formats == []


def test_unknown_page_raises_parse_error():
    with pytest.raises(DetailsParseError):
        parse_vacancy_page("<html><body>Ничего нет</body></html>")
    with pytest.raises(DetailsParseError):
        parse_vacancy_page("")


def test_extract_initial_state_handles_html_escaped_json():
    page = build_state_page()
    state = extract_initial_state(page)
    assert isinstance(state, dict)
    assert "vacancyView" in state
    assert extract_initial_state("<html></html>") is None


def test_details_client_fetch_success():
    session = FakeSession([FakeResponse(200, build_state_page(vacancy_id="123456"))])
    client = HHVacancyDetailsClient("HHJobBot/1.0", session=session, delay_seconds=0)
    details = client.fetch("123456")
    assert details.title == "Специалист поддержки"
    call = session.calls[0]
    assert call["url"] == "https://hh.ru/vacancy/123456"
    assert "HHJobBot/1.0" in call["headers"]["User-Agent"]


def test_details_client_rejects_invalid_id_without_request():
    session = FakeSession([])
    client = HHVacancyDetailsClient("HHJobBot/1.0", session=session, delay_seconds=0)
    with pytest.raises(VacancyDetailsError) as exc_info:
        client.fetch("../etc/passwd")
    assert exc_info.value.code == "invalid_id"
    assert session.calls == []


def test_details_client_404():
    session = FakeSession([FakeResponse(404, "not found")])
    client = HHVacancyDetailsClient("HHJobBot/1.0", session=session, delay_seconds=0)
    with pytest.raises(VacancyDetailsError) as exc_info:
        client.fetch("999")
    assert exc_info.value.code == "not_found"
    assert len(session.calls) == 1


def test_details_client_403_no_retry():
    session = FakeSession([FakeResponse(403, "forbidden")])
    client = HHVacancyDetailsClient(
        "HHJobBot/1.0", session=session, delay_seconds=0, max_retries=2, sleep=lambda _: None
    )
    with pytest.raises(VacancyDetailsError) as exc_info:
        client.fetch("123")
    assert exc_info.value.code == "forbidden"
    assert len(session.calls) == 1


def test_details_client_detects_captcha():
    page = "<html><body>Подтвердите, что вы не робот. Captcha</body></html>"
    session = FakeSession([FakeResponse(200, page)])
    client = HHVacancyDetailsClient("HHJobBot/1.0", session=session, delay_seconds=0)
    with pytest.raises(VacancyDetailsError) as exc_info:
        client.fetch("123")
    assert exc_info.value.code == "captcha"
    assert len(session.calls) == 1


def test_details_client_429_retry_then_success():
    sleeps: list[float] = []
    session = FakeSession(
        [FakeResponse(429, "", {"Retry-After": "2"}), FakeResponse(200, build_state_page())]
    )
    client = HHVacancyDetailsClient(
        "HHJobBot/1.0",
        session=session,
        delay_seconds=0,
        sleep=sleeps.append,
        max_retries=1,
        retry_backoff=1.0,
    )
    details = client.fetch("123")
    assert details.employer == "Контур"
    assert len(session.calls) == 2
    assert sleeps == [2.0]


def test_details_client_network_error_after_retry():
    session = FakeSession(exc=requests.Timeout("slow"))
    client = HHVacancyDetailsClient(
        "HHJobBot/1.0", session=session, delay_seconds=0, sleep=lambda _: None, max_retries=1
    )
    with pytest.raises(VacancyDetailsError) as exc_info:
        client.fetch("123")
    assert exc_info.value.code == "network_error"
    assert exc_info.value.retryable is True
    assert len(session.calls) == 2
