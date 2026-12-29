"""Тесты извлечения зарплаты из текста RSS/страницы."""

import pytest

from database.models import Salary, format_salary_text, normalize_currency
from hh.vacancy_parser import parse_salary_text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("от 46 000 до 70 000 ₽", (46000, 70000, "RUB", "MONTH")),
        ("от 115 000 до 115 000 ₽", (115000, 115000, "RUB", "MONTH")),
        ("от 100 000 ₽", (100000, None, "RUB", "MONTH")),
        ("до 8 000 €", (None, 8000, "EUR", "MONTH")),
        ("до 120 000 руб.", (None, 120000, "RUB", "MONTH")),
        ("46 000 – 70 000 руб. на руки", (46000, 70000, "RUB", "MONTH")),
        ("50 000 - 90 000 RUB", (50000, 90000, "RUB", "MONTH")),
        ("от 60 000 до 90 000 руб. до вычета налогов", (60000, 90000, "RUB", "MONTH")),
        ("от 1 200 $", (1200, None, "USD", "MONTH")),
        ("от 300 000 ₸", (300000, None, "KZT", "MONTH")),
        ("300 ₽ в час", (300, None, "RUB", "HOUR")),
        ("2 500 руб. за смену", (2500, None, "RUB", "SHIFT")),
        ("от 100 000", (100000, None, "RUB", "MONTH")),
        ("60 000 ₽", (60000, None, "RUB", "MONTH")),
        ("от\u00a050\u00a0000\u00a0₽", (50000, None, "RUB", "MONTH")),
        ("от 70 000 до 50 000 ₽", (50000, 70000, "RUB", "MONTH")),
    ],
)
def test_parse_salary_variants(text, expected):
    salary = parse_salary_text(text)
    assert (salary.from_, salary.to, salary.currency, salary.period) == expected
    assert salary.has_amount is True
    assert salary.text == text.replace("\u00a0", " ")


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "не указан",
        "не указана",
        "Зарплата не указана",
        "по договорённости",
        "по договоренности",
        "конкурентная зарплата",
    ],
)
def test_unknown_salary_is_not_zero(text):
    salary = parse_salary_text(text)
    assert salary.has_amount is False
    assert salary.from_ is None and salary.to is None
    assert salary.currency is None
    assert salary.max_amount is None


def test_gross_flags():
    assert parse_salary_text("от 50 000 ₽ до вычета налогов").gross is True
    assert parse_salary_text("от 50 000 ₽ гросс").gross is True
    assert parse_salary_text("от 50 000 ₽ на руки").gross is False
    assert parse_salary_text("от 50 000 ₽").gross is None


def test_salary_max_and_min_amount():
    salary = parse_salary_text("от 46 000 до 70 000 ₽")
    assert salary.min_amount == 46000
    assert salary.max_amount == 70000
    only_from = parse_salary_text("от 46 000 ₽")
    assert only_from.max_amount == 46000
    only_to = parse_salary_text("до 70 000 ₽")
    assert only_to.min_amount == 70000


def test_currency_normalization():
    assert normalize_currency("RUR") == "RUB"
    assert normalize_currency("rur") == "RUB"
    assert normalize_currency("RUB") == "RUB"
    assert normalize_currency("€") == "EUR"
    assert normalize_currency("$") == "USD"
    assert normalize_currency("₸") == "KZT"
    assert normalize_currency("") is None
    assert normalize_currency(None) is None


def test_format_salary_text():
    assert format_salary_text(parse_salary_text("от 46 000 до 70 000 ₽")) == "от 46 000 до 70 000 ₽"
    assert format_salary_text(parse_salary_text("до 8 000 €")) == "до 8 000 €"
    assert format_salary_text(parse_salary_text("не указан")) == "не указана"
    assert format_salary_text(None) == "не указана"
    assert format_salary_text(Salary(50000, 50000, "RUB", False, "MONTH")) == "50 000 ₽ на руки"
    assert format_salary_text(Salary(300, None, "RUB", None, "HOUR")) == "от 300 ₽ в час"
