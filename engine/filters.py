"""Жёсткие фильтры вакансий.

Жёсткие ограничения не могут быть компенсированы процентом соответствия:
- зарплата ниже минимума (если она явно указана в сравнимой валюте за месяц);
- офис/гибрид допустим только в Нальчике, удалённая работа — по России;
- явные признаки мошенничества (оплата трудоустройства, взносы, предоплата и т.п.);
- закрытые для откликов вакансии.

Неизвестная зарплата, иностранная валюта, не месячная оплата, неуказанный
формат работы, зарплата без уточнения gross/net или диапазон, пересекающий
минимум, не исключают вакансию, а переводят её на дополнительную проверку.

Зарплата сравнивается с минимумом по сумме «на руки» (net):
- net («на руки») сравнивается напрямую;
- gross («до вычета налогов») пересчитывается в net по НДФЛ 13% (0.87);
- если gross/net не указан, сумма на руки считается недостоверной
  (исключение возможно только когда даже максимальная сумма меньше минимума).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from config.defaults import NALCHIK_AREA_ID
from database.models import Salary, Vacancy, format_salary_text, normalize_currency
from engine.settings_service import SettingsSnapshot
from engine.text import normalize_text

_ON_SITE_FORMATS = {"ON_SITE", "HYBRID"}
_FORMAT_ALIASES = {
    "REMOTE": "REMOTE",
    "HYBRID": "HYBRID",
    "ON_SITE": "ON_SITE",
    "ONSITE": "ON_SITE",
    "OFFICE": "ON_SITE",
    "FIELD_WORK": "FIELD_WORK",
    "FIELDWORK": "FIELD_WORK",
    "FIELD": "FIELD_WORK",
}

_FRAUD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), label)
    for pattern, label in (
        (r"оплат\w*\s+(?:за\s+)?трудоустройств\w*", "оплата за трудоустройство"),
        (r"трудоустройств\w*\s+за\s+плату", "платное трудоустройство"),
        (r"(?:вступительн\w*|регистрационн\w*|стартов\w*)\s+взнос\w*", "взнос за участие или регистрацию"),
        (r"взнос\w*\s+за\s+(?:трудоустройств\w*|оформление|доступ|работу)", "взнос за трудоустройство или доступ к работе"),
        (r"\bплатн\w*\s+обучени\w*", "платное обучение"),
        (r"обучени\w*\s+\bплатн\w*", "платное обучение"),
        (r"обучени\w*\s+за\s+счет\s+соискател\w*", "обучение за счёт соискателя"),
        (r"(?:вы|вам|необходимо|нужно|требуется|должны)\s+(?:будете\s+)?оплат\w*[^.]{0,30}(?:обучени\w*|курс\w*|стажировк\w*|оборудован\w*|материал\w*|доступ\w*)", "требуется оплатить обучение, оборудование или доступ"),
        (r"предоплат\w*", "требуется предоплата"),
        (r"депозит\w*|залог\w*\s+(?:средств|денег)", "требуется депозит или залог"),
        (r"(?:за\s+свой\s+счет|самостоятельно)\s+(?:купить|приобрести|оплатить|покупать|приобретать)[^.]{0,50}(?:оборудован\w*|техник\w*|материал\w*|курс\w*|обучени\w*|доступ\w*)", "покупка оборудования или обучения за свой счёт"),
        (r"(?:купить|приобрести|покупка|приобретение)\s+(?:оборудован\w*|техник\w*|материал\w*|курс\w*|обучени\w*|пакет\w*)\s+(?:за\s+свой\s+счет|самостоятельно)", "покупка оборудования или обучения за свой счёт"),
        (r"перевод\w*\s+(?:денежных\s+)?средств|денежн\w*\s+перевод\w*|перевод\w*\s+денег", "подозрительные денежные переводы"),
        (r"перевод\w*\s+на\s+(?:вашу\s+|свою\s+|личную\s+)?карт\w*", "переводы на личную карту"),
        (r"прием\w*\s+платежей\s+на\s+[^.]{0,30}карт\w*", "приём платежей на личную карту"),
        (r"\bдроп(?:ер\w*|ы|ов)?\b|обналич\w*", "обналичивание или дропперство"),
        (r"\bнаркотик\w*|\bзакладк\w*", "незаконный оборот наркотиков"),
        (r"оплат\w*\s+(?:оформлени\w*|доступа\s+к\s+(?:базе|ваканси\w*))", "оплата оформления или доступа к вакансиям"),
        (r"оплат\w*\s+(?:обучени\w*|курс\w*|стажировк\w*)\s*[-–—:]?\s*\d", "платное обучение или стажировка"),
    )
)


@dataclass
class FilterResult:
    rejections: list[str] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    format_class: str = "unknown"  # remote | office_nalchik | office_other | field_work | unknown
    work_formats: list[str] = field(default_factory=list)
    fraud_markers: list[str] = field(default_factory=list)
    salary_relation: str = "unknown"  # ok | straddles | below | unknown | foreign | non_monthly | gross_unknown
    benefits: list[str] = field(default_factory=list)
    drawbacks: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.rejections

    @property
    def requires_review(self) -> bool:
        return bool(self.review_reasons) and self.passed

    def to_dict(self) -> dict:
        return {
            "rejections": list(self.rejections),
            "review_reasons": list(self.review_reasons),
            "notes": list(self.notes),
            "format_class": self.format_class,
            "work_formats": list(self.work_formats),
            "fraud_markers": list(self.fraud_markers),
            "salary_relation": self.salary_relation,
            "benefits": list(self.benefits),
            "drawbacks": list(self.drawbacks),
        }


_BENEFIT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"обучени\w*", "обучение"),
    (r"наставник|ментор", "наставник"),
    (r"дмс|медицинск\w* страхован", "ДМС"),
    (r"официальн\w* (?:трудоустройств|оформлен)", "официальное оформление"),
    (r"гибк\w* график", "гибкий график"),
    (r"компенсац\w*", "компенсации"),
    (r"(?:выда|предостав)\w*[^.]{0,25}техник|техник\w*[^.]{0,25}(?:выда|предостав)", "техника от компании"),
    (r"оплачиваем\w* отпуск|отпуск\s+и\s+больничн|больничн\w*", "отпуск и больничный"),
    (r"карьерн\w* рост|рост\w* внутри|возможност\w* роста", "возможности роста"),
)
_DRAWBACK_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"ненормированн\w*", "ненормированный рабочий день"),
    (r"\b24/7\b", "режим 24/7"),
    (r"ночн\w* смен", "ночные смены"),
    (r"штраф\w*", "штрафы"),
)


def resolve_work_formats(vacancy: Vacancy) -> list[str]:
    """Форматы работы из данных страницы или (fallback) из текста вакансии."""
    formats: list[str] = []
    for raw in vacancy.work_formats or []:
        mapped = _FORMAT_ALIASES.get(str(raw).strip().upper())
        if mapped and mapped not in formats:
            formats.append(mapped)
    if formats:
        return formats

    text = normalize_text(
        "\n".join([vacancy.title or "", vacancy.description or "", " ".join(vacancy.key_skills or [])])
    )
    if re.search(r"удаленн|дистанционн|\bremote\b|из дома|на дому|work from home", text):
        formats.append("REMOTE")
    if re.search(r"гибрид|\bhybrid\b", text):
        formats.append("HYBRID")
    if re.search(r"\bофис\b|офисн|\bв офисе\b|на месте работодателя|\bon-?site\b", text):
        formats.append("ON_SITE")
    if not formats and re.search(r"разъездн|\bfield work\b", text):
        formats.append("FIELD_WORK")
    return formats


def is_nalchik(vacancy: Vacancy) -> bool:
    """Офис допустим только в Нальчике."""
    if str(vacancy.area_id or "").strip() == NALCHIK_AREA_ID:
        return True
    haystack = normalize_text(f"{vacancy.region or ''} {vacancy.address or ''}")
    return "нальчик" in haystack


def detect_fraud(text: str) -> list[str]:
    """Найти явные признаки мошенничества в нормализованном тексте."""
    found: list[str] = []
    for pattern, label in _FRAUD_PATTERNS:
        if label not in found and pattern.search(text):
            found.append(label)
    return found


def detect_conditions(text: str) -> tuple[list[str], list[str]]:
    """Найти положительные и отрицательные условия работы в тексте."""
    benefits: list[str] = []
    for pattern, label in _BENEFIT_PATTERNS:
        if re.search(pattern, text) and label not in benefits:
            benefits.append(label)
    drawbacks: list[str] = []
    for pattern, label in _DRAWBACK_PATTERNS:
        if re.search(pattern, text) and label not in drawbacks:
            drawbacks.append(label)
    return benefits, drawbacks


def apply_hard_filters(vacancy: Vacancy, settings: SettingsSnapshot) -> FilterResult:
    """Применить жёсткие ограничения и собрать причины для доп. проверки."""
    result = FilterResult()
    text = normalize_text(
        "\n".join(
            [
                vacancy.title or "",
                vacancy.description or "",
                " ".join(vacancy.key_skills or []),
            ]
        )
    )

    # 1. Признаки мошенничества.
    result.fraud_markers = detect_fraud(text)
    for marker in result.fraud_markers:
        result.rejections.append(f"признак мошенничества: {marker}")

    # 2. Закрытая вакансия.
    if vacancy.closed_for_applicants:
        result.rejections.append("вакансия закрыта для откликов")

    # 3. Формат работы и регион.
    formats = resolve_work_formats(vacancy)
    result.work_formats = formats
    country = (vacancy.country_code or "").strip().upper()
    region_display = vacancy.region or "регион не указан"

    if "REMOTE" in formats:
        result.format_class = "remote"
        if not settings.remote_enabled:
            result.rejections.append("удалённый формат работы отключён в настройках")
        if country and country != "RU":
            result.rejections.append(f"удалённая вакансия не по России (страна: {country})")
    elif any(fmt in formats for fmt in _ON_SITE_FORMATS):
        if is_nalchik(vacancy):
            result.format_class = "office_nalchik"
            if not settings.office_nalchik_enabled:
                result.rejections.append("офисные вакансии в Нальчике отключены в настройках")
            if country and country != "RU":
                result.rejections.append(f"вакансия не по России (страна: {country})")
        else:
            result.format_class = "office_other"
            result.rejections.append(f"офис или гибрид вне Нальчика (регион: {region_display})")
    elif "FIELD_WORK" in formats:
        result.format_class = "field_work"
        result.rejections.append("разъездная работа не входит в разрешённые форматы")
    else:
        result.format_class = "unknown"
        result.review_reasons.append("формат работы не указан")

    # 4. Зарплата (сравнение по сумме «на руки»).
    salary = vacancy.salary
    min_salary = settings.min_salary
    currency = settings.currency.upper()
    if salary is None or not salary.has_amount:
        result.salary_relation = "unknown"
        result.review_reasons.append("зарплата не указана")
    else:
        salary_currency = normalize_currency(salary.currency) or "RUB"
        if not salary.is_monthly:
            result.salary_relation = "non_monthly"
            result.review_reasons.append(
                f"зарплата указана не за месяц ({salary.period})"
            )
        elif salary_currency != currency:
            result.salary_relation = "foreign"
            result.review_reasons.append(
                f"зарплата указана в {salary_currency}, а минимум задан в {currency}"
            )
        elif min_salary <= 0:
            result.salary_relation = "ok"
            result.notes.append(f"зарплата указана ({format_salary_text(salary)})")
        elif salary.gross is None:
            # Неизвестно, до или после вычета налогов: сумму на руки
            # достоверно определить нельзя.
            if salary.max_amount is not None and salary.max_amount < min_salary:
                result.salary_relation = "below"
                result.rejections.append(
                    f"зарплата ниже минимальной: {format_salary_text(salary)} "
                    f"(даже до вычета налогов это меньше {min_salary} {currency} на руки)"
                )
            else:
                result.salary_relation = "gross_unknown"
                result.review_reasons.append(
                    "не указано, до или после вычета налогов — нельзя достоверно определить сумму на руки"
                )
                result.notes.append(
                    f"зарплата указана без уточнения gross/net ({format_salary_text(salary)})"
                )
        else:
            factor = 0.87 if salary.gross else 1.0
            from_net = int(round(salary.from_ * factor)) if salary.from_ is not None else None
            to_net = int(round(salary.to * factor)) if salary.to is not None else None
            min_net = from_net if from_net is not None else to_net
            max_net = to_net if to_net is not None else from_net
            net_salary = Salary(
                from_=from_net,
                to=to_net,
                currency=salary.currency,
                gross=False,
                period=salary.period,
            )
            net_display = format_salary_text(net_salary)
            gross_note = (
                f" (до вычета налогов; ≈ {net_display} после НДФЛ 13%)" if salary.gross else ""
            )
            if min_net is None or max_net is None:
                result.salary_relation = "unknown"
                result.review_reasons.append("зарплата не указана")
            elif max_net < min_salary:
                result.salary_relation = "below"
                result.rejections.append(
                    f"зарплата ниже минимальной на руки: {format_salary_text(salary)}{gross_note} "
                    f"— меньше {min_salary} {currency}"
                )
            elif min_net < min_salary <= max_net:
                result.salary_relation = "straddles"
                result.notes.append(
                    f"диапазон зарплаты пересекает минимум: {format_salary_text(salary)}{gross_note} "
                    f"(минимум {min_salary} {currency} на руки)"
                )
                result.review_reasons.append(
                    f"диапазон зарплаты пересекает минимум {min_salary} {currency}: "
                    f"{format_salary_text(salary)}{gross_note} — требуется проверка"
                )
            else:
                result.salary_relation = "ok"
                result.notes.append(
                    f"зарплата соответствует минимуму: {format_salary_text(salary)}{gross_note}"
                )

    # 5. Условия (для оценки, не для жёсткого отбора).
    benefits, drawbacks = detect_conditions(text)
    result.benefits = benefits
    result.drawbacks = drawbacks
    return result
