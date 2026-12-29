"""Значения по умолчанию: настройки, направления поиска, шаблоны писем."""

from __future__ import annotations

# Коды регионов HH (подтверждены запросами к https://api.hh.ru/areas).
RUSSIA_AREA_ID = "113"
NALCHIK_AREA_ID = "39"
NALCHIK_NAME = "Нальчик"

DEFAULT_CURRENCY = "RUB"
ALLOWED_CURRENCIES = ("RUB", "USD", "EUR", "KZT", "BYN")

# Ограничения на вводимые значения (валидация в SettingsService).
SEARCH_INTERVAL_MIN = 5
SEARCH_INTERVAL_MAX = 1440
DAILY_LIMIT_MIN = 1
DAILY_LIMIT_MAX = 100
MAX_SENDS_PER_CYCLE_MIN = 1
MAX_SENDS_PER_CYCLE_MAX = 50
MIN_SCORE_MIN = 0
MIN_SCORE_MAX = 100
MIN_SALARY_MIN = 0
MIN_SALARY_MAX = 10_000_000
MAX_DETAILS_MIN = 1
MAX_DETAILS_MAX = 100
DETAIL_RETRY_MIN = 1
DETAIL_RETRY_MAX = 10
REQUEST_DELAY_MIN = 0.0
REQUEST_DELAY_MAX = 30.0

DEFAULT_COVER_LETTER_TEMPLATE_RU = (
    "{greeting}\n\n"
    "{intro}\n\n"
    "{skills}\n\n"
    "{gaps}\n\n"
    "{closing}"
)

DEFAULT_COVER_LETTER_TEMPLATE_EN = (
    "{greeting}\n\n"
    "{intro}\n\n"
    "{skills}\n\n"
    "{gaps}\n\n"
    "{closing}"
)

# Допустимые плейсхолдеры шаблонов сопроводительного письма.
TEMPLATE_PLACEHOLDERS = ("greeting", "intro", "skills", "gaps", "closing", "vacancy_title", "company")

DEFAULT_SETTINGS: dict[str, str] = {
    "min_salary": "50000",
    "currency": "RUB",
    "search_interval_minutes": "30",
    "daily_application_limit": "15",
    "max_sends_per_cycle": "5",
    "min_match_score": "60",
    "automation_mode": "test",
    "live_mode_confirmed": "false",
    "search_paused": "false",
    "remote_enabled": "true",
    "office_nalchik_enabled": "true",
    "max_details_per_cycle": "25",
    "request_delay_seconds": "1.0",
    "detail_retry_limit": "3",
    "cover_letter_template_ru": DEFAULT_COVER_LETTER_TEMPLATE_RU,
    "cover_letter_template_en": DEFAULT_COVER_LETTER_TEMPLATE_EN,
    "hh_resume_id": "",
    "candidate_name": "",
}

# 10 поисковых направлений из ТЗ. Один запрос используется для обоих форматов:
# удалённо по России (area=113, schedule=remote) и офис в Нальчике (area=39).
DEFAULT_SEARCH_DIRECTIONS: tuple[tuple[str, str], ...] = (
    ("Специалист технической поддержки", "специалист технической поддержки"),
    ("Системный администратор", "системный администратор"),
    ("Помощник системного администратора", "помощник системного администратора"),
    ("IT-специалист", "IT-специалист"),
    ("Специалист по работе с AI-инструментами", "AI-инструменты"),
    ("Специалист по автоматизации бизнес-процессов", "автоматизация бизнес-процессов"),
    ("Контент-модератор", "контент-модератор"),
    ("Модератор сообществ", "модератор сообществ"),
    ("Специалист технического сопровождения", "специалист технического сопровождения"),
    ("Начинающий специалист IT", "начинающий специалист IT"),
)
