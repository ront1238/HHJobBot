"""Генерация персонализированных сопроводительных писем.

Письмо строится детерминированно из подтверждённых фактов кандидата
(``config.candidate``) и результатов оценки. Никакие навыки и опыт не
придумываются: если факта нет в исходных данных, он не попадает в письмо.

Язык письма определяется по языку вакансии. Шаблоны хранятся в настройках и
редактируются через Telegram; поддерживаемые плейсхолдеры перечислены в
``config.defaults.TEMPLATE_PLACEHOLDERS``.
"""

from __future__ import annotations

import re
from typing import Any

from config.candidate import CANDIDATE_ENGLISH_LEVEL, ENGLISH_LEVEL_RANK
from config.defaults import (
    DEFAULT_COVER_LETTER_TEMPLATE_EN,
    DEFAULT_COVER_LETTER_TEMPLATE_RU,
    TEMPLATE_PLACEHOLDERS,
)
from database.models import Evaluation, Vacancy
from engine.settings_service import SettingsService, SettingsSnapshot
from engine.text import detect_language

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_]+)\}")

# Приоритет фактов для письма: сначала самые релевантные вакансии.
_KEY_PRIORITY = (
    "helpdesk",
    "moderation",
    "sysadmin",
    "networks",
    "ai_tools",
    "automation",
    "assistant_ops",
    "pro100",
    "client_service",
    "office_basics",
)

_EN_GAP_LABELS = {
    "helpdesk": "technical support",
    "moderation": "community moderation",
    "sysadmin": "system administration",
    "networks": "networking",
    "ai_tools": "AI tools",
    "automation": "process automation",
    "office_basics": "office tools",
    "client_service": "customer service",
    "assistant_ops": "operations",
    "pro100": "PRO100",
    "crm": "CRM systems",
    "api": "API integrations",
    "programming": "programming (Python/JS)",
    "databases": "databases / SQL",
    "linux": "Linux",
    "one_c": "1C",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "cicd": "CI/CD",
    "cloud": "cloud platforms",
    "devops": "DevOps",
    "qa": "QA / testing",
    "analytics": "data analytics",
}

_SENTENCES: dict[str, dict[str, str]] = {
    "helpdesk": {
        "ru": "У меня есть опыт работы на первой линии технической поддержки в Яндекс Доставке (L1, 2024).",
        "en": "I have first-line technical support experience at Yandex Delivery (L1, 2024).",
    },
    "moderation": {
        "ru": "Есть опыт модерации Discord-сообществ проектов Story Protocol, Movement и Blast.",
        "en": "I have experience moderating Discord communities for Story Protocol, Movement, and Blast.",
    },
    "sysadmin": {
        "ru": "По образованию я специалист по сетевому и системному администрированию (КБГТК, 2025).",
        "en": "I have vocational education in network and system administration (KBGTK, 2025).",
    },
    "networks": {
        "ru": "Профильное образование по сетевому и системному администрированию (КБГТК, 2025) дало базу по сетям и инфраструктуре.",
        "en": "My education in network and system administration (KBGTK, 2025) gave me a foundation in networking and infrastructure.",
    },
    "ai_tools": {
        "ru": "Мне интересны AI-инструменты и их практическое применение в работе.",
        "en": "I am particularly interested in AI tools and their practical use at work.",
    },
    "automation": {
        "ru": "Интересуюсь автоматизацией процессов и цифровыми инструментами.",
        "en": "I am interested in process automation and digital tools.",
    },
    "assistant_ops": {
        "ru": "Имею опыт работы менеджером в PRO100 (апрель 2025 — май 2026).",
        "en": "I worked as a manager at PRO100 (April 2025 – May 2026).",
    },
    "pro100": {
        "ru": "Имею опыт проектирования корпусной мебели в PRO100 (2025–2026).",
        "en": "I have experience designing cabinet furniture in PRO100 (2025–2026).",
    },
    "client_service": {
        "ru": "У меня есть опыт работы с обращениями и клиентами (поддержка L1, менеджер).",
        "en": "I have experience working with customer requests (L1 support and manager roles).",
    },
    "office_basics": {
        "ru": "Интересуюсь цифровыми инструментами и IT-направлением.",
        "en": "I am interested in digital tools and IT.",
    },
}

_FALLBACK_SKILLS = {
    "ru": (
        "По образованию я специалист по сетевому и системному администрированию (КБГТК, 2025); "
        "есть опыт работы на первой линии поддержки (L1) и модерации Discord-сообществ."
    ),
    "en": (
        "I have vocational education in network and system administration (KBGTK, 2025), "
        "first-line support experience (L1), and experience moderating Discord communities."
    ),
}

_ENGLISH_SENTENCE = {
    "ru": "Английский язык — уровень B1.",
    "en": "My English level is B1.",
}


def _clean_line(value: str | None, limit: int = 200) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _detected_map(evaluation: Evaluation) -> dict[str, str]:
    """key -> status (matched | partial | missing)."""
    result: dict[str, str] = {}
    for item in evaluation.details.get("detected", []) or []:
        key = item.get("key")
        status = item.get("status")
        if key and status:
            result[str(key)] = str(status)
    return result


def _build_skill_sentences(evaluation: Evaluation, lang: str) -> list[str]:
    detected = _detected_map(evaluation)
    available = {
        key
        for key, status in detected.items()
        if status in ("confirmed", "education", "interest") and key in _SENTENCES
    }
    # Если подтверждена поддержка, менее значимые общие факты не нужны.
    if "helpdesk" in available:
        available.discard("client_service")
        available.discard("office_basics")
    if "sysadmin" in available:
        available.discard("networks")
    if "moderation" in available:
        available.discard("office_basics")

    sentences: list[str] = []
    for key in _KEY_PRIORITY:
        if key in available:
            sentences.append(_SENTENCES[key][lang])
        if len(sentences) >= 3:
            break

    english = evaluation.details.get("english", {}) or {}
    required = english.get("required")
    explicit = english.get("evidence") == "explicit"
    if explicit and required:
        required_rank = ENGLISH_LEVEL_RANK.get(str(required), 3)
        candidate_rank = ENGLISH_LEVEL_RANK.get(CANDIDATE_ENGLISH_LEVEL, 3)
        if required_rank <= candidate_rank:
            sentences.append(_ENGLISH_SENTENCE[lang])

    if not sentences:
        sentences.append(_FALLBACK_SKILLS[lang])
    return sentences


def _missing_labels(evaluation: Evaluation, lang: str) -> list[str]:
    if lang == "ru":
        return list(evaluation.missing_skills or [])
    labels: list[str] = []
    english = evaluation.details.get("english", {}) or {}
    required = english.get("required")
    if required and ENGLISH_LEVEL_RANK.get(str(required), 3) > ENGLISH_LEVEL_RANK.get(
        CANDIDATE_ENGLISH_LEVEL, 3
    ):
        labels.append(f"English level {required} (current level {CANDIDATE_ENGLISH_LEVEL})")
    for item in evaluation.details.get("detected", []) or []:
        if item.get("status") in ("interest", "missing"):
            key = str(item.get("key") or "")
            labels.append(_EN_GAP_LABELS.get(key, str(item.get("gap_label") or key)))
    # Убираем дубликаты, сохраняя порядок.
    unique: list[str] = []
    for label in labels:
        if label not in unique:
            unique.append(label)
    return unique


def _build_blocks(vacancy: Vacancy, evaluation: Evaluation, lang: str, candidate_name: str) -> dict[str, str]:
    title = _clean_line(vacancy.title, 160) or "вакансия"
    company = _clean_line(vacancy.employer, 120)

    if lang == "en":
        greeting = "Hello!"
        if company:
            intro = f"I am applying for the {title} position at {company}."
        else:
            intro = f"I am applying for the {title} position."
        closing = "Thank you for your time."
        if candidate_name:
            closing += f"\nBest regards, {_clean_line(candidate_name, 100)}."
        gap_prefix, gap_suffix = (
            "Some requirements are outside my confirmed experience: {items}. "
            "I am ready to learn them on the job."
        ), ""
    else:
        greeting = "Здравствуйте!"
        if company:
            intro = f"Откликаюсь на вакансию «{title}» в компании {company}."
        else:
            intro = f"Откликаюсь на вакансию «{title}»."
        closing = "Спасибо за рассмотрение отклика."
        if candidate_name:
            closing += f"\nС уважением, {_clean_line(candidate_name, 100)}."
        gap_prefix, gap_suffix = (
            "Часть требований выходит за рамки моего подтверждённого опыта: {items}. "
            "Эти навыки смогу освоить в работе."
        ), ""

    skills = " ".join(_build_skill_sentences(evaluation, lang))

    missing = _missing_labels(evaluation, lang)
    gaps = ""
    if missing:
        shown = missing[:4]
        if lang == "en":
            items = ", ".join(shown) + (" and others" if len(missing) > 4 else "")
            gaps = (
                f"Some requirements are outside my confirmed experience: {items}. "
                "I am ready to learn them on the job."
            )
        else:
            items = ", ".join(shown) + (" и др" if len(missing) > 4 else "")
            gaps = (
                f"Часть требований выходит за рамки моего подтверждённого опыта: {items}. "
                "Эти навыки смогу освоить в работе."
            )

    return {
        "greeting": greeting,
        "intro": intro,
        "skills": skills,
        "gaps": gaps,
        "closing": closing,
        "vacancy_title": title,
        "company": company,
    }


def _is_valid_template(template: str) -> bool:
    if not template or not template.strip():
        return False
    found = _PLACEHOLDER_RE.findall(template)
    if any(name not in TEMPLATE_PLACEHOLDERS for name in found):
        return False
    remainder = _PLACEHOLDER_RE.sub("", template)
    if "{" in remainder or "}" in remainder:
        return False
    return "skills" in found or "intro" in found


def _render(template: str, blocks: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        return blocks.get(match.group(1), "")

    rendered = _PLACEHOLDER_RE.sub(replace, template)
    lines = [line.rstrip() for line in rendered.replace("\r\n", "\n").split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def generate_cover_letter(
    vacancy: Vacancy,
    evaluation: Evaluation,
    *,
    template_ru: str = DEFAULT_COVER_LETTER_TEMPLATE_RU,
    template_en: str = DEFAULT_COVER_LETTER_TEMPLATE_EN,
    candidate_name: str = "",
) -> str:
    """Сгенерировать сопроводительное письмо на языке вакансии."""
    lang = evaluation.details.get("vacancy_language")
    if lang not in ("ru", "en"):
        lang = detect_language(f"{vacancy.title or ''}\n{vacancy.description or ''}")
    template = template_en if lang == "en" else template_ru
    if not _is_valid_template(template):
        template = DEFAULT_COVER_LETTER_TEMPLATE_EN if lang == "en" else DEFAULT_COVER_LETTER_TEMPLATE_RU
    blocks = _build_blocks(vacancy, evaluation, lang, candidate_name)
    letter = _render(template, blocks)
    if not letter:
        default = DEFAULT_COVER_LETTER_TEMPLATE_EN if lang == "en" else DEFAULT_COVER_LETTER_TEMPLATE_RU
        letter = _render(default, blocks)
    return letter


class CoverLetterGenerator:
    """Обёртка, читающая шаблоны и подпись из настроек (БД)."""

    def __init__(self, settings_service: SettingsService | None = None):
        self.settings_service = settings_service

    def generate(
        self,
        vacancy: Vacancy,
        evaluation: Evaluation,
        snapshot: SettingsSnapshot | None = None,
    ) -> str:
        if snapshot is None:
            if self.settings_service is None:
                raise ValueError("Нужен snapshot настроек или SettingsService")
            snapshot = self.settings_service.snapshot()
        return generate_cover_letter(
            vacancy,
            evaluation,
            template_ru=snapshot.template_ru,
            template_en=snapshot.template_en,
            candidate_name=snapshot.candidate_name,
        )
