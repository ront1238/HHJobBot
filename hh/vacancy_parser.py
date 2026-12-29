"""Парсинг RSS HeadHunter, зарплат и HTML-описаний.

Модуль не выполняет сетевых запросов и полностью покрывается unit-тестами.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from html.parser import HTMLParser

from database.models import Salary, Vacancy, normalize_currency

__all__ = [
    "RSSParseError",
    "html_to_text",
    "parse_rss_xml",
    "parse_salary_text",
    "parse_rss_description",
]


class RSSParseError(ValueError):
    """RSS не удалось разобрать как XML канала HeadHunter."""


_HTML_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "ul",
    "ol",
    "tr",
    "table",
    "section",
    "article",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
}
_HTML_SKIP_TAGS = {"script", "style", "noscript"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _HTML_SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "li":
            self.parts.append("• ")
        elif tag in _HTML_BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _HTML_SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if tag == "br":
            return
        if tag in _HTML_BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Преобразовать HTML описания вакансии в аккуратный многострочный текст."""
    if not html:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # pragma: no cover - HTMLParser устойчив, но подстрахуемся
        fallback = re.sub(r"<[^>]+>", " ", html)
        return re.sub(r"\s+", " ", fallback).strip()

    raw_text = "".join(parser.parts)
    lines: list[str] = []
    previous_blank = False
    for raw_line in raw_text.split("\n"):
        line = re.sub(r"[ \t\r\f\v\u00a0\u202f\u2009]+", " ", raw_line).strip()
        if not line:
            if lines and not previous_blank:
                lines.append("")
            previous_blank = True
            continue
        lines.append(line)
        previous_blank = False
    return "\n".join(lines).strip()


def _normalize_spaces(value: str) -> str:
    return re.sub(r"[\s\u00a0\u202f\u2009]+", " ", value).strip()


_NUMBER_PATTERN = r"\d[\d\s\u00a0\u202f]*(?:[.,]\d+)?"
_UNKNOWN_SALARY_MARKERS = (
    "не указан",
    "не указана",
    "не указано",
    "не определена",
    "по договоренности",
    "по договорённости",
    "з/п не указана",
    "зарплата не указана",
    "доход не указан",
    "конкурентн",
    "договорн",
)


def _to_number(token: str) -> int | None:
    cleaned = re.sub(r"[\s\u00a0\u202f\u2009]+", "", token)
    cleaned = cleaned.rstrip(".,")
    if not cleaned:
        return None
    try:
        if "," in cleaned and "." in cleaned:
            # 1,234.56 -> 1234.56; 1.234,56 -> 1234.56
            if cleaned.rfind(",") > cleaned.rfind("."):
                cleaned = cleaned.replace(".", "").replace(",", ".")
            else:
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            if re.fullmatch(r"\d+,\d{3}", cleaned):
                cleaned = cleaned.replace(",", "")
            else:
                cleaned = cleaned.replace(",", ".")
        if re.fullmatch(r"\d+\.0+", cleaned):
            cleaned = cleaned.split(".", 1)[0]
        return int(round(float(cleaned)))
    except ValueError:
        return None


def _detect_currency(text: str) -> str | None:
    low = text.lower()
    if "у.е." in low or "у. е." in low:
        return "UNKNOWN"
    if "бел" in low and "руб" in low:
        return "BYN"
    if any(marker in low for marker in ("₸", "тенге", "kzt")):
        return "KZT"
    if any(marker in low for marker in ("$", "usd", "долл")):
        return "USD"
    if any(marker in low for marker in ("€", "eur", "евро")):
        return "EUR"
    if any(marker in low for marker in ("£", "gbp", "фунт")):
        return "GBP"
    if any(marker in low for marker in ("грн", "uah")):
        return "UAH"
    if any(marker in low for marker in ("₽", "руб", "rur", "rub")):
        return "RUB"
    return None


def _detect_period(text: str) -> str:
    low = text.lower()
    if re.search(r"(в|за)\s*час|/\s*час|\bчас\b", low):
        return "HOUR"
    if re.search(r"(в|за)\s*смену|/\s*смен", low):
        return "SHIFT"
    if re.search(r"(в|за)\s*день|/\s*день", low):
        return "DAY"
    return "MONTH"


def _detect_gross(text: str) -> bool | None:
    low = text.lower()
    if any(marker in low for marker in ("до вычета", "гросс", "gross")):
        return True
    if any(marker in low for marker in ("на руки", "после вычета", "net ")):
        return False
    return None


def parse_salary_text(text: str | None) -> Salary:
    """Разобрать строку зарплаты в :class:`Salary`.

    Примеры::

        "от 46 000 до 70 000 ₽"  -> from=46000, to=70000, RUB
        "до 8 000 €"             -> to=8000, EUR
        "от 100 000 ₽ на руки"   -> from=100000, RUB, gross=False
        "не указан"              -> без сумм (has_amount == False)
    """
    if not text:
        return Salary(period="MONTH", text=None)
    raw = _normalize_spaces(str(text))
    low = raw.lower().replace("ё", "е")
    if not low or any(marker in low for marker in _UNKNOWN_SALARY_MARKERS):
        return Salary(period="MONTH", text=raw)

    currency = _detect_currency(low) or "RUB"
    currency = normalize_currency(currency)
    period = _detect_period(low)
    gross = _detect_gross(low)

    salary_from: int | None = None
    salary_to: int | None = None
    number = f"({_NUMBER_PATTERN})"
    dash = r"(?:[-–—]|до)"
    patterns = (
        ("from_to", re.compile(rf"\bот\s*{number}\s*(?:до|[-–—])\s*{number}")),
        ("from_to", re.compile(rf"{number}\s+до\s+{number}")),
        ("from_to", re.compile(rf"{number}\s*[-–—]\s*{number}")),
        ("to", re.compile(rf"\bдо\s*{number}")),
        ("from", re.compile(rf"\bот\s*{number}")),
        ("single", re.compile(number)),
    )
    for kind, pattern in patterns:
        match = pattern.search(low)
        if not match:
            continue
        if kind == "from_to":
            salary_from = _to_number(match.group(1))
            salary_to = _to_number(match.group(2))
        elif kind == "to":
            salary_to = _to_number(match.group(1))
        elif kind == "from":
            salary_from = _to_number(match.group(1))
        else:
            salary_from = _to_number(match.group(1))
        break

    if salary_from is not None and salary_to is not None and salary_from > salary_to:
        salary_from, salary_to = salary_to, salary_from

    return Salary(
        from_=salary_from,
        to=salary_to,
        currency=currency if (salary_from is not None or salary_to is not None) else currency,
        gross=gross,
        period=period,
        text=raw,
    )


def _clean_employer(value: str | None) -> str | None:
    if not value:
        return None
    text = _normalize_spaces(value).strip('"').strip()
    if not text:
        return None
    if text.startswith("«"):
        end = text.find("»")
        if end > 1:
            return text[1:end].strip()
    if "," in text:
        head = text.split(",", 1)[0].strip()
        if len(head) >= 2:
            return head
    return text


def _find_label_value(lines: list[str], labels: tuple[str, ...]) -> str | None:
    for line in lines:
        low = line.lower()
        for label in labels:
            label_low = label.lower()
            index = low.find(label_low)
            if index >= 0:
                value = line[index + len(label):].strip(" :\t")
                if value:
                    return value
    return None


def parse_rss_description(description_html: str | None) -> dict[str, object]:
    """Извлечь из ``<description>`` RSS работодателя, регион и зарплату."""
    plain = html_to_text(description_html)
    lines = [line.strip() for line in plain.split("\n") if line.strip()]
    employer = _clean_employer(_find_label_value(lines, ("Вакансия компании:", "Компания:")))
    region = _find_label_value(lines, ("Регион:", "Город:"))
    created_raw = _find_label_value(lines, ("Создана:", "Дата создания:"))
    salary_raw = _find_label_value(
        lines,
        (
            "Предполагаемый уровень месячного дохода:",
            "Предполагаемый доход:",
            "Зарплата:",
            "Оплата:",
        ),
    )
    salary = parse_salary_text(salary_raw) if salary_raw else Salary(period="MONTH")
    created_date: str | None = None
    if created_raw:
        match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", created_raw)
        if match:
            created_date = f"{match.group(3)}-{match.group(2)}-{match.group(1)}"
    return {
        "employer": employer,
        "region": region.rstrip(".").strip() if region else None,
        "salary": salary,
        "created_date": created_date,
    }


def _parse_pub_date(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return value.strip() or None
    return parsed.isoformat()


def _find_text(item: ET.Element, tag: str) -> str:
    element = item.find(tag)
    if element is None or element.text is None:
        return ""
    return element.text.strip()


def parse_rss_xml(xml_text: str) -> list[Vacancy]:
    """Разобрать XML RSS-выдачи HH в список вакансий.

    RSS отдаёт не более 20 элементов, без описания и формата работы — они
    догружаются позже с публичной страницы вакансии.
    """
    if not xml_text or not xml_text.strip():
        raise RSSParseError("Пустой ответ RSS")
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        raise RSSParseError(f"Некорректный XML RSS: {exc}") from exc

    tag = root.tag.lower()
    if tag == "rss":
        channel = root.find("channel")
        if channel is None:
            raise RSSParseError("В RSS отсутствует элемент channel")
    elif tag == "channel":
        channel = root
    else:
        raise RSSParseError(f"Неожиданный корневой элемент RSS: {root.tag}")

    vacancies: list[Vacancy] = []
    seen_ids: set[str] = set()
    for item in channel.findall("item"):
        title = _find_text(item, "title")
        link = _find_text(item, "link")
        guid = _find_text(item, "guid")
        pub_date = _find_text(item, "pubDate")
        description_html = _find_text(item, "description")
        match = re.search(r"/vacancy/(\d+)", link) or re.search(r"/vacancy/(\d+)", guid)
        if not match:
            continue
        hh_id = match.group(1)
        if hh_id in seen_ids:
            continue
        seen_ids.add(hh_id)
        parsed_desc = parse_rss_description(description_html)
        published_at = _parse_pub_date(pub_date) or parsed_desc.get("created_date")
        vacancies.append(
            Vacancy(
                hh_id=hh_id,
                title=title or f"Вакансия {hh_id}",
                url=f"https://hh.ru/vacancy/{hh_id}",
                source="hh_rss",
                employer=parsed_desc.get("employer"),  # type: ignore[arg-type]
                region=parsed_desc.get("region"),  # type: ignore[arg-type]
                salary=parsed_desc.get("salary"),  # type: ignore[arg-type]
                description="",
                published_at=published_at,  # type: ignore[arg-type]
            )
        )
    return vacancies
