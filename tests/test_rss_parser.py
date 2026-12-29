"""Тесты парсинга RSS HeadHunter."""

from pathlib import Path

import pytest

from hh.vacancy_parser import (
    RSSParseError,
    html_to_text,
    parse_rss_description,
    parse_rss_xml,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def sample_xml() -> str:
    return (FIXTURES / "rss_sample.xml").read_text(encoding="utf-8")


def test_parse_rss_returns_unique_vacancies(sample_xml):
    vacancies = parse_rss_xml(sample_xml)
    # 4 уникальных вакансии: дубль и элемент без /vacancy/<id> отброшены.
    assert [v.hh_id for v in vacancies] == [
        "133821276",
        "139778414",
        "140909609",
        "140000001",
    ]


def test_parse_rss_fields(sample_xml):
    first = parse_rss_xml(sample_xml)[0]
    assert first.title == "Специалист поддержки"
    assert first.url == "https://hh.ru/vacancy/133821276"
    assert first.employer == "Контур"
    assert first.region == "Екатеринбург"
    assert first.source == "hh_rss"
    assert first.salary.from_ == 46000
    assert first.salary.to == 70000
    assert first.salary.currency == "RUB"
    assert first.published_at.startswith("2026-12-18T18:33:01")
    assert first.description == ""
    assert first.details_loaded is False


def test_parse_rss_unknown_and_foreign_salary(sample_xml):
    vacancies = parse_rss_xml(sample_xml)
    ai = vacancies[1]
    assert ai.title == "AI-инженер по автоматизации бизнес-процессов"
    assert ai.employer == "ПЭК / Офис"
    assert ai.salary.has_amount is False
    eur = vacancies[2]
    assert eur.employer == "Жаров Максим Валерьевич"
    assert eur.salary.from_ is None
    assert eur.salary.to == 8000
    assert eur.salary.currency == "EUR"
    mod = vacancies[3]
    assert mod.employer == "ООО «Ромашка»"  # отрасль после запятой отброшена
    assert mod.salary.from_ == 55000
    assert mod.salary.gross is False


def test_parse_rss_invalid_xml_raises():
    with pytest.raises(RSSParseError):
        parse_rss_xml("<rss><channel><item>")
    with pytest.raises(RSSParseError):
        parse_rss_xml("")
    with pytest.raises(RSSParseError):
        parse_rss_xml("<html><body>not rss</body></html>")


def test_parse_rss_empty_channel():
    xml = "<rss version='2.0'><channel><title>HeadHunter Vacancy</title></channel></rss>"
    assert parse_rss_xml(xml) == []


def test_rss_description_without_salary_field():
    parsed = parse_rss_description(
        "<p>Вакансия компании: ООО Тест</p><p>Регион: Нальчик</p>"
    )
    assert parsed["employer"] == "ООО Тест"
    assert parsed["region"] == "Нальчик"
    assert parsed["salary"].has_amount is False


def test_html_to_text_preserves_lists_and_decodes_entities():
    html = (
        "<p>Что делать</p><ul><li>Первое &laquo;дело&raquo;</li>"
        "<li>Второе<br/>с переносом</li></ul><script>alert(1)</script><p>Зарплата 50&nbsp;000 ₽</p>"
    )
    text = html_to_text(html)
    assert "Что делать" in text
    assert "• Первое «дело»" in text
    assert "Второе" in text
    assert "alert(1)" not in text
    assert "50 000 ₽" in text
    assert "\n\n\n" not in text


def test_html_to_text_handles_empty():
    assert html_to_text("") == ""
    assert html_to_text(None) == ""
