"""Типизированный доступ к настройкам, валидация и безопасное переключение режимов."""

from __future__ import annotations

import re
from dataclasses import dataclass

from config.defaults import (
    ALLOWED_CURRENCIES,
    DAILY_LIMIT_MAX,
    DAILY_LIMIT_MIN,
    DEFAULT_COVER_LETTER_TEMPLATE_EN,
    DEFAULT_COVER_LETTER_TEMPLATE_RU,
    DEFAULT_SETTINGS,
    DETAIL_RETRY_MAX,
    DETAIL_RETRY_MIN,
    MAX_DETAILS_MAX,
    MAX_DETAILS_MIN,
    MAX_SENDS_PER_CYCLE_MAX,
    MAX_SENDS_PER_CYCLE_MIN,
    MIN_SCORE_MAX,
    MIN_SCORE_MIN,
    MIN_SALARY_MAX,
    MIN_SALARY_MIN,
    REQUEST_DELAY_MAX,
    REQUEST_DELAY_MIN,
    SEARCH_INTERVAL_MAX,
    SEARCH_INTERVAL_MIN,
    TEMPLATE_PLACEHOLDERS,
)
from database.models import AutomationMode
from database.repository import Repository

_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")


class SettingsError(ValueError):
    """Некорректное значение настройки (текст пригоден для показа пользователю)."""


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "да")


def _parse_int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _parse_float(value: str | None, default: float) -> float:
    try:
        return float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SettingsSnapshot:
    min_salary: int
    currency: str
    search_interval_minutes: int
    daily_application_limit: int
    max_sends_per_cycle: int
    min_match_score: int
    automation_mode: str
    live_mode_confirmed: bool
    search_paused: bool
    remote_enabled: bool
    office_nalchik_enabled: bool
    max_details_per_cycle: int
    request_delay_seconds: float
    detail_retry_limit: int
    hh_resume_id: str
    candidate_name: str
    template_ru: str
    template_en: str

    @property
    def is_live_active(self) -> bool:
        """Реальная отправка разрешена только при режиме live И подтверждении."""
        return (
            self.automation_mode == AutomationMode.LIVE.value
            and self.live_mode_confirmed is True
        )


class SettingsService:
    """Бизнес-правила изменения настроек.

    Все изменения пишутся в таблицу ``settings`` и в журнал ``logs``.
    """

    def __init__(self, repo: Repository):
        self.repo = repo

    # ------------------------------------------------------------- read
    def _raw(self) -> dict[str, str]:
        raw = dict(DEFAULT_SETTINGS)
        raw.update(self.repo.get_all_settings())
        return raw

    def snapshot(self) -> SettingsSnapshot:
        raw = self._raw()
        currency = str(raw.get("currency", "RUB")).strip().upper()
        if currency not in ALLOWED_CURRENCIES:
            currency = "RUB"
        mode = str(raw.get("automation_mode", "test")).strip().lower()
        if mode not in (AutomationMode.TEST.value, AutomationMode.LIVE.value):
            mode = AutomationMode.TEST.value
        template_ru = raw.get("cover_letter_template_ru") or DEFAULT_COVER_LETTER_TEMPLATE_RU
        template_en = raw.get("cover_letter_template_en") or DEFAULT_COVER_LETTER_TEMPLATE_EN
        return SettingsSnapshot(
            min_salary=_parse_int(raw.get("min_salary"), 50000),
            currency=currency,
            search_interval_minutes=_parse_int(raw.get("search_interval_minutes"), 30),
            daily_application_limit=_parse_int(raw.get("daily_application_limit"), 15),
            max_sends_per_cycle=_parse_int(raw.get("max_sends_per_cycle"), 5),
            min_match_score=_parse_int(raw.get("min_match_score"), 60),
            automation_mode=mode,
            live_mode_confirmed=_parse_bool(raw.get("live_mode_confirmed"), False),
            search_paused=_parse_bool(raw.get("search_paused"), False),
            remote_enabled=_parse_bool(raw.get("remote_enabled"), True),
            office_nalchik_enabled=_parse_bool(raw.get("office_nalchik_enabled"), True),
            max_details_per_cycle=_parse_int(raw.get("max_details_per_cycle"), 25),
            request_delay_seconds=_parse_float(raw.get("request_delay_seconds"), 1.0),
            detail_retry_limit=_parse_int(raw.get("detail_retry_limit"), 3),
            hh_resume_id=str(raw.get("hh_resume_id", "") or "").strip(),
            candidate_name=str(raw.get("candidate_name", "") or "").strip(),
            template_ru=template_ru,
            template_en=template_en,
        )

    # ------------------------------------------------------------ write
    def _set(self, key: str, value: str, message: str, *, details: dict | None = None) -> None:
        old = self.repo.get_setting(key)
        self.repo.set_setting(key, value)
        log_details = {"key": key, "old": old, "new": value}
        if details:
            log_details.update(details)
        self.repo.add_log("INFO", "settings_changed", message, details=log_details)

    @staticmethod
    def _parse_number(value: int | str, what: str) -> int:
        text = str(value).strip().replace(" ", "").replace("\u00a0", "")
        if not text:
            raise SettingsError(f"Введите целое число ({what}).")
        if not re.fullmatch(r"-?\d+", text):
            raise SettingsError(f"«{value}» не является целым числом. Введите число ({what}).")
        return int(text)

    def set_min_salary(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "минимальная зарплата")
        if number < MIN_SALARY_MIN or number > MIN_SALARY_MAX:
            raise SettingsError(
                f"Минимальная зарплата должна быть от {MIN_SALARY_MIN} до {MIN_SALARY_MAX}."
            )
        self._set("min_salary", str(number), f"Минимальная зарплата изменена на {number} ₽")
        return self.snapshot()

    def set_currency(self, code: str) -> SettingsSnapshot:
        cleaned = str(code).strip().upper()
        if cleaned not in ALLOWED_CURRENCIES:
            raise SettingsError(
                f"Допустимые валюты: {', '.join(ALLOWED_CURRENCIES)}."
            )
        self._set("currency", cleaned, f"Валюта минимальной зарплаты изменена на {cleaned}")
        return self.snapshot()

    def set_interval(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "интервал в минутах")
        if number < SEARCH_INTERVAL_MIN or number > SEARCH_INTERVAL_MAX:
            raise SettingsError(
                f"Интервал поиска должен быть от {SEARCH_INTERVAL_MIN} до {SEARCH_INTERVAL_MAX} минут."
            )
        self._set(
            "search_interval_minutes",
            str(number),
            f"Интервал поиска изменён на {number} мин.",
        )
        return self.snapshot()

    def set_daily_limit(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "лимит откликов в сутки")
        if number < DAILY_LIMIT_MIN or number > DAILY_LIMIT_MAX:
            raise SettingsError(
                f"Дневной лимит откликов должен быть от {DAILY_LIMIT_MIN} до {DAILY_LIMIT_MAX}."
            )
        self._set(
            "daily_application_limit",
            str(number),
            f"Дневной лимит откликов изменён на {number}",
        )
        return self.snapshot()

    def set_max_sends_per_cycle(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "отправок за цикл")
        if number < MAX_SENDS_PER_CYCLE_MIN or number > MAX_SENDS_PER_CYCLE_MAX:
            raise SettingsError(
                f"Лимит отправок за цикл должен быть от {MAX_SENDS_PER_CYCLE_MIN} до {MAX_SENDS_PER_CYCLE_MAX}."
            )
        self._set(
            "max_sends_per_cycle",
            str(number),
            f"Лимит отправок за один цикл изменён на {number}",
        )
        return self.snapshot()

    def set_min_score(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "порог соответствия")
        if number < MIN_SCORE_MIN or number > MIN_SCORE_MAX:
            raise SettingsError(f"Порог соответствия должен быть от {MIN_SCORE_MIN} до {MIN_SCORE_MAX}%.")
        self._set(
            "min_match_score",
            str(number),
            f"Порог соответствия изменён на {number}%",
        )
        return self.snapshot()

    def set_max_details_per_cycle(self, value: int | str) -> SettingsSnapshot:
        number = self._parse_number(value, "загрузок описаний за цикл")
        if number < MAX_DETAILS_MIN or number > MAX_DETAILS_MAX:
            raise SettingsError(
                f"Загрузок описаний за цикл должно быть от {MAX_DETAILS_MIN} до {MAX_DETAILS_MAX}."
            )
        self._set(
            "max_details_per_cycle",
            str(number),
            f"Лимит загрузки описаний за цикл изменён на {number}",
        )
        return self.snapshot()

    def set_request_delay(self, value: float | str) -> SettingsSnapshot:
        try:
            number = float(str(value).strip().replace(",", "."))
        except ValueError as exc:
            raise SettingsError("Введите задержку в секундах, например 1.0.") from exc
        if number < REQUEST_DELAY_MIN or number > REQUEST_DELAY_MAX:
            raise SettingsError(
                f"Задержка между запросами должна быть от {REQUEST_DELAY_MIN} до {REQUEST_DELAY_MAX} сек."
            )
        self._set(
            "request_delay_seconds",
            str(number),
            f"Задержка между запросами HH изменена на {number} сек.",
        )
        return self.snapshot()

    def set_remote_enabled(self, enabled: bool) -> SettingsSnapshot:
        self._set(
            "remote_enabled",
            "true" if enabled else "false",
            "Поиск удалённых вакансий по России " + ("включён" if enabled else "выключен"),
        )
        return self.snapshot()

    def set_office_nalchik_enabled(self, enabled: bool) -> SettingsSnapshot:
        self._set(
            "office_nalchik_enabled",
            "true" if enabled else "false",
            "Поиск офисных вакансий в Нальчике " + ("включён" if enabled else "выключен"),
        )
        return self.snapshot()

    def set_resume_id(self, value: str | None) -> SettingsSnapshot:
        cleaned = str(value or "").strip()
        if cleaned and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", cleaned):
            raise SettingsError(
                "ID резюме должен состоять из латинских букв, цифр, дефиса или подчёркивания (до 100 символов)."
            )
        self._set("hh_resume_id", cleaned, "ID резюме HeadHunter " + ("сохранён" if cleaned else "очищен"))
        return self.snapshot()

    def set_candidate_name(self, value: str | None) -> SettingsSnapshot:
        cleaned = re.sub(r"\s+", " ", str(value or "")).strip()[:100]
        self._set(
            "candidate_name",
            cleaned,
            "Подпись в сопроводительных письмах " + ("сохранена" if cleaned else "очищена"),
        )
        return self.snapshot()

    # -------------------------------------------------- pause / mode control
    def pause_search(self) -> SettingsSnapshot:
        if not self.snapshot().search_paused:
            self._set("search_paused", "true", "Поиск приостановлен владельцем")
        return self.snapshot()

    def resume_search(self) -> SettingsSnapshot:
        if self.snapshot().search_paused:
            self._set("search_paused", "false", "Поиск возобновлён владельцем")
        return self.snapshot()

    def set_test_mode(self) -> SettingsSnapshot:
        self.repo.set_setting("automation_mode", AutomationMode.TEST.value)
        self.repo.set_setting("live_mode_confirmed", "false")
        self.repo.add_log(
            "INFO",
            "settings_changed",
            "Включён тестовый режим: отклики готовятся, но не отправляются",
            details={"key": "automation_mode", "new": "test"},
        )
        return self.snapshot()

    def enable_live_mode(
        self, *, confirmed: bool, oauth_ready: bool, resume_id: str | None = None
    ) -> SettingsSnapshot:
        """Включить реальную отправку. Требует явного подтверждения и готовности OAuth."""
        if not confirmed:
            raise SettingsError(
                "Переключение в реальный режим требует явного подтверждения владельца."
            )
        if not oauth_ready:
            raise SettingsError(
                "OAuth HeadHunter не настроен: укажите HH_CLIENT_ID, HH_CLIENT_SECRET, "
                "HH_REDIRECT_URI в .env и получите токен (python main.py --oauth-url)."
            )
        candidate_resume = resume_id
        if candidate_resume is not None:
            cleaned = str(candidate_resume).strip()
            if cleaned and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", cleaned):
                raise SettingsError(
                    "ID резюме должен состоять из латинских букв, цифр, дефиса или подчёркивания (до 100 символов)."
                )
            resume = cleaned or self.snapshot().hh_resume_id
        else:
            resume = self.snapshot().hh_resume_id
        if not resume:
            raise SettingsError(
                "Не указан ID резюме HeadHunter. Реальный отклик невозможен без resume_id."
            )
        if resume_id is not None and str(resume_id).strip():
            self.set_resume_id(resume)
        self.repo.set_setting("automation_mode", AutomationMode.LIVE.value)
        self.repo.set_setting("live_mode_confirmed", "true")
        self.repo.add_log(
            "WARNING",
            "settings_changed",
            "Включён РЕАЛЬНЫЙ режим отправки откликов (подтверждено владельцем)",
            details={"key": "automation_mode", "new": "live", "confirmed": True},
        )
        return self.snapshot()

    # ------------------------------------------------------------- templates
    @staticmethod
    def validate_template(text: str) -> str:
        cleaned = str(text or "").replace("\r\n", "\n").strip()
        if not cleaned:
            raise SettingsError("Шаблон не может быть пустым.")
        if len(cleaned) > 3500:
            raise SettingsError("Шаблон слишком длинный (максимум 3500 символов).")
        placeholders = _PLACEHOLDER_RE.findall(cleaned)
        unknown = [p for p in placeholders if p not in TEMPLATE_PLACEHOLDERS]
        if unknown:
            allowed = ", ".join("{" + p + "}" for p in TEMPLATE_PLACEHOLDERS)
            raise SettingsError(
                f"Неизвестные плейсхолдеры: {', '.join(unknown)}. Допустимы: {allowed}."
            )
        remainder = _PLACEHOLDER_RE.sub("", cleaned)
        if "{" in remainder or "}" in remainder:
            raise SettingsError(
                "В шаблоне остались непарные или некорректные фигурные скобки. "
                "Используйте только плейсхолдеры вида {skills}."
            )
        if "skills" not in placeholders and "intro" not in placeholders:
            raise SettingsError(
                "Шаблон должен содержать хотя бы один из плейсхолдеров {intro} или {skills}."
            )
        return cleaned

    def get_template(self, lang: str) -> str:
        snap = self.snapshot()
        if lang == "en":
            return snap.template_en or DEFAULT_COVER_LETTER_TEMPLATE_EN
        return snap.template_ru or DEFAULT_COVER_LETTER_TEMPLATE_RU

    def set_template(self, lang: str, text: str) -> SettingsSnapshot:
        cleaned = self.validate_template(text)
        if lang == "en":
            key, message = "cover_letter_template_en", "Шаблон письма (EN) обновлён"
        else:
            key, message = "cover_letter_template_ru", "Шаблон письма (RU) обновлён"
        self.repo.set_setting(key, cleaned)
        self.repo.add_log(
            "INFO",
            "settings_changed",
            message,
            details={"key": key, "length": len(cleaned)},
        )
        return self.snapshot()

    def reset_template(self, lang: str) -> SettingsSnapshot:
        if lang == "en":
            key, default, message = (
                "cover_letter_template_en",
                DEFAULT_COVER_LETTER_TEMPLATE_EN,
                "Шаблон письма (EN) сброшен к стандартному",
            )
        else:
            key, default, message = (
                "cover_letter_template_ru",
                DEFAULT_COVER_LETTER_TEMPLATE_RU,
                "Шаблон письма (RU) сброшен к стандартному",
            )
        self.repo.set_setting(key, default)
        self.repo.add_log("INFO", "settings_changed", message, details={"key": key})
        return self.snapshot()
