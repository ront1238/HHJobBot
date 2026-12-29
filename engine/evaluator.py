"""Интеллектуальная оценка соответствия вакансии кандидату (0–100%).

Оценка полностью детерминированная (без случайности и без обязательного
использования платных LLM). Источник фактов о кандидате — только
``config.candidate``. Жёсткие ограничения из ``engine.filters`` не могут быть
компенсированы высоким процентом: при любом отказе решение — «не подходит».

Веса компонент (в сумме 100):
- профессиональные навыки и соответствие роли — 38;
- опыт и уровень должности — 14;
- образование — 5;
- потенциал освоения недостающих навыков — 10;
- английский язык — 5;
- формат работы — 5;
- зарплата и условия — 23.

Принципы оценки навыков (``rule_based_v4``):
- подтверждённые навыки (опыт работы) и база по профильному образованию
  формируют «реальное совпадение» с требованиями;
- личные интересы (AI-инструменты, автоматизация, цифровые инструменты)
  НЕ считаются подтверждённым опытом и дают 0 в совпадение навыков — они
  учитываются только в потенциале освоения;
- навыки без подтверждения попадают в недостающие и делятся на осваиваемые
  и требующие длительного обучения;
- для ролей программиста/разработчика/ML/AI Engineer отсутствие
  подтверждённого коммерческого опыта разработки учитывается отдельно:
  без обучения/стажировки итог ограничивается 40%, а Junior/стажировки/
  вакансии с обучением не отбрасываются и оцениваются гибко;
- при низком реальном совпадении навыков (< 50%) вакансия без обучения
  ограничивается 55% — интересы и «удобные» условия не заменяют опыт.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from config.candidate import (
    CANDIDATE_EDUCATION,
    CANDIDATE_ENGLISH_LEVEL,
    CANDIDATE_EXPERIENCE,
    CANDIDATE_INTERESTS,
    ENGLISH_LEVEL_RANK,
)
from database.models import (
    DECISION_LABELS,
    Decision,
    Evaluation,
    Vacancy,
    format_salary_text,
)
from engine.filters import apply_hard_filters
from engine.settings_service import SettingsSnapshot
from engine.text import detect_language, normalize_text

EVALUATOR_VERSION = "rule_based_v4"

# ---------------------------------------------------------------------------
# Онтология требований. credit — засчитываемая доля требования при наличии
# подтверждения у кандидата; learnable — насколько реалистично освоить навык.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SkillRule:
    key: str
    label: str
    gap_label: str
    patterns: tuple[re.Pattern[str], ...]
    weight: float
    credit: float
    learnable: float
    evidence: str  # confirmed | education | interest | none (нет подтверждения)


def _rule(
    key: str,
    label: str,
    gap_label: str,
    raw_patterns: tuple[str, ...],
    weight: float,
    credit: float,
    learnable: float,
    evidence: str,
) -> SkillRule:
    return SkillRule(
        key=key,
        label=label,
        gap_label=gap_label,
        patterns=tuple(re.compile(p) for p in raw_patterns),
        weight=weight,
        credit=credit,
        learnable=learnable,
        evidence=evidence,
    )


_RULES: tuple[SkillRule, ...] = (
    _rule(
        "helpdesk",
        "техническая поддержка пользователей (L1, Яндекс Доставка)",
        "техническая поддержка",
        (
            r"техническ\w* поддержк",
            r"техподдержк",
            r"поддержк\w* пользовател",
            r"поддержк\w* клиент",
            r"служб\w* поддержк",
            r"help\s*desk",
            r"service\s*desk",
            r"technical support",
            r"it support",
            r"support specialist",
            r"support engineer",
            r"customer support",
            r"help\s+(?:customers|users|clients)",
            r"troubleshoot",
            r"\btickets?\b",
            r"перв\w* лини\w* поддержк",
            r"\b1\s*лини\w*",
            r"\bl1\b",
            r"обращени\w* (?:пользовател|клиент)",
            r"тикет",
            r"консультирован\w* пользовател",
            r"удаленн\w* поддержк",
            r"поддержк\w* сервис",
            r"сопровождени\w* пользовател",
        ),
        2.0,
        1.0,
        0.6,
        "confirmed",
    ),
    _rule(
        "moderation",
        "модерация Discord-сообществ (Story Protocol, Movement, Blast)",
        "модерация сообществ",
        (
            r"модерац",
            r"модератор",
            r"\bmoderation\b",
            r"\bmoderator\b",
            r"\bdiscord\b",
            r"антиспам",
            r"правил\w* сообществ",
            r"контент-модерац",
            r"trust\s*&\s*safety",
            r"community\s+moderator",
        ),
        2.0,
        1.0,
        0.6,
        "confirmed",
    ),
    _rule(
        "sysadmin",
        "системное администрирование (профильное образование, КБГТК 2025)",
        "системное администрирование",
        (
            r"системн\w* администрирован",
            r"system administration",
            r"system administrator",
            r"systems administrator",
            r"desktop support",
            r"администрирован\w* (?:сервер|систем|сет|по|windows|linux)",
            r"настройк\w* (?:пк|компьютер|оборудован|рабоч\w* мест|по\b)",
            r"обслуживан\w* (?:компьютер|техник|оборудован|\bпк\b)",
            r"диагностик\w* (?:пк|компьютер|оборудован|неисправност)",
            r"установк\w* (?:по\b|программ|windows|ос\b)",
            r"\bwindows\b",
            r"операционн\w* систем",
            r"active directory|активн\w* каталог",
            r"it[- ]?инфраструктур",
            r"ит[- ]?инфраструктур",
        ),
        1.8,
        0.5,
        0.7,
        "education",
    ),
    _rule(
        "networks",
        "сети и сетевое администрирование (профильное образование, КБГТК 2025)",
        "сетевые технологии",
        (
            r"сетев\w* администрирован",
            r"network administration",
            r"network administrator",
            r"\bnetworking\b",
            r"сетев\w* технологи",
            r"компьютерн\w* сет",
            r"\btcp/?ip\b",
            r"\bdns\b",
            r"\bdhcp\b",
            r"\bvpn\b",
            r"маршрутизац",
            r"настройк\w* сет",
            r"сетев\w* оборудован",
            r"коммутатор",
            r"роутер",
            r"\bwi-?fi\b",
            r"локальн\w* сет",
            r"корпоративн\w* сет",
            r"вычислительн\w* сет",
            r"сетев\w* инфраструктур",
            r"сетей и сервисов",
        ),
        1.5,
        0.5,
        0.7,
        "education",
    ),
    _rule(
        "ai_tools",
        "интерес к AI-инструментам (без подтверждённого опыта работы)",
        "AI-инструменты",
        (
            r"(?<![a-z])ai(?![a-z])",
            r"\bии\b",
            r"ии-",
            r"искусственн\w* интеллект",
            r"нейросет",
            r"chatgpt",
            r"\bgpt\b",
            r"\bllm\b",
            r"промпт",
            r"\bprompt",
        ),
        1.8,
        0.0,
        0.9,
        "interest",
    ),
    _rule(
        "ml_ai_dev",
        "Разработка ML/AI-решений",
        "ML/AI-разработка",
        (
            r"машинн\w* обучени",
            r"\bml[- ]?(?:engineer|инженер|разработчик|модел)\b",
            r"\bmlops\b",
            r"\bdeep learning\b",
            r"\bcomputer vision\b",
            r"\bnlp\b",
            r"\bdata science\b",
            r"\bai[- ]?engineer\b",
            r"\bml[- ]?engineer\b",
            r"\bml\s*/\s*ai\b",
            r"\bai\s*/\s*ml\b",
            r"ai[- ]?инженер",
            r"ml[- ]?инженер",
            r"обучени\w* модел",
            r"разработк\w* модел",
            r"нейросет\w* (?:модел|архитектур)",
            r"(?:опыт|знани|навык)\w*[^.;]{0,40}\bml\b",
        ),
        1.6,
        0.0,
        0.3,
        "none",
    ),
    _rule(
        "infosec",
        "Информационная безопасность (ОРД, КИИ, ФСТЭК, аудит ИБ)",
        "Информационная безопасность (ОРД, КИИ, ФСТЭК)",
        (
            r"информационн\w* безопасн",
            r"кибербезопасн",
            r"\bинфобез\b|\binfosec\b",
            r"\bфстэк\b",
            r"\bфсб\b",
            r"\bорд\b",
            r"\bкии\b",
            r"категорирован\w* объект",
            r"аудит\w* (?:информационн\w* безопасн|иб|систем)",
            r"защит\w* информации",
            r"угроз\w* безопасн",
            r"уязвимост",
            r"пентест",
            r"iso/?iec\s*27001",
            r"152-фз|187-фз|149-фз",
        ),
        2.2,
        0.0,
        0.2,
        "none",
    ),
    _rule(
        "monitoring_tools",
        "Системы мониторинга и трекеры (Grafana, Zabbix, Jira, Kaiten)",
        "Системы мониторинга и трекеры (Grafana, Zabbix, Jira, Kaiten)",
        (
            r"\bgrafana\b",
            r"\bzabbix\b",
            r"\bjira\b",
            r"\bkaiten\b",
            r"x-tracker",
            r"баг-трекер",
            r"систем\w* мониторинга",
        ),
        0.9,
        0.0,
        0.6,
        "none",
    ),
    _rule(
        "automation",
        "интерес к автоматизации процессов и цифровым инструментам",
        "автоматизация процессов",
        (
            r"автоматизац",
            r"\bautomation\b",
            r"business process",
            r"workflow",
            r"бизнес-процесс",
            r"\brpa\b",
            r"\bmake\.com\b",
            r"\bintegromat\b",
            r"\bzapier\b",
            r"\bn8n\b",
            r"low-?code",
            r"no-?code",
            r"без кода",
            r"скрипт",
            r"чат-бот",
            r"\bбот\w*\b",
            r"power automate",
            r"интеграц\w* (?:сервис|систем|приложен|\bapi\b)",
        ),
        1.8,
        0.0,
        0.85,
        "interest",
    ),
    _rule(
        "office_basics",
        "цифровые инструменты и ПК (интерес, IT-образование)",
        "офисные программы и ПК",
        (
            r"\bпк\b",
            r"\bpc\b",
            r"computer skills",
            r"digital tools",
            r"user-level",
            r"пользовател\w* пк",
            r"ms office",
            r"microsoft office",
            r"\bexcel\b",
            r"google (?:docs|таблиц)",
            r"гугл-?таблиц",
            r"электронн\w* почт",
            r"цифров\w* инструмент",
            r"уверенн\w* пользовател",
            r"работа с компьютером",
            r"компьютерн\w* грамотност",
        ),
        0.8,
        0.0,
        0.9,
        "interest",
    ),
    _rule(
        "client_service",
        "работа с обращениями и клиентами (L1 поддержка, опыт менеджера)",
        "клиентский сервис",
        (
            r"консультирован",
            r"консультац\w*",
            r"customer service",
            r"client service",
            r"клиентск\w* сервис",
            r"клиентск\w* поддержк",
            r"поддержк\w* клиент",
            r"поддержк\w* пользовател",
            r"работа с клиент",
            r"обработк\w* обращен",
            r"обращени\w* клиент",
        ),
        1.0,
        0.85,
        0.7,
        "confirmed",
    ),
    _rule(
        "assistant_ops",
        "опыт работы менеджером (PRO100, 2025–2026)",
        "операционные задачи",
        (
            r"операционн\w* деятельност",
            r"координац",
            r"отчетност",
            r"документооборот",
            r"делопроизводств",
            r"планирован\w* задач",
            r"управлени\w* задачами",
            r"\bменеджер\b",
        ),
        0.9,
        0.5,
        0.65,
        "confirmed",
    ),
    _rule(
        "pro100",
        "проектирование корпусной мебели в PRO100 (опыт 2025–2026)",
        "PRO100",
        (
            r"\bpro100\b",
            r"корпусн\w* мебел",
            r"дизайнер\w* мебели",
            r"проектировщик\w* мебели",
            r"мебельн\w* (?:дизайн|производств|проектирован)",
        ),
        1.2,
        1.0,
        0.5,
        "confirmed",
    ),
    _rule(
        "crm",
        "CRM-системы",
        "CRM-системы",
        (r"\bcrm\b", r"битрикс\s*24", r"amocrm", r"amo crm", r"salesforce", r"hubspot"),
        0.7,
        0.0,
        0.8,
        "none",
    ),
    _rule(
        "api",
        "API и интеграции",
        "API и интеграции",
        (r"\bapi\b", r"\brest\s*api\b", r"webhook", r"вебхук"),
        0.9,
        0.0,
        0.55,
        "none",
    ),
    _rule(
        "programming",
        "Программирование (Python/JS и др.)",
        "Программирование (Python/JS и др.)",
        (
            r"\bpython\b",
            r"\bjavascript\b",
            r"(?<![a-z])js(?![a-z])",
            r"\bjava(?!script)\b",
            r"c\+\+",
            r"c#",
            r"\bphp\b",
            r"golang",
            r"kotlin",
            r"программист",
            r"программирован",
            r"(?:опыт|стаж|работа)\w*[^.;]{0,50}разработчик",
            r"разработчик\w*\s+(?:python|java|javascript|js|c\+\+|c#|php|golang|kotlin|android|ios|backend|frontend|fullstack|веб|мобильн)",
            r"навык\w* разработк",
            r"разработк\w* (?:по\b|приложен|сайт|бот|программ|решен|инструмент|сервис|систем|и сопровождени)",
            r"доработк\w* (?:программ|приложен|решен|инструмент|сервис)",
            r"верстк",
            r"\bhtml\b",
            r"\bcss\b",
            r"\bdjango\b",
            r"\bfastapi\b",
            r"\breact\b",
        ),
        1.4,
        0.0,
        0.4,
        "none",
    ),
    _rule(
        "databases",
        "Базы данных и SQL",
        "Базы данных и SQL",
        (r"\bsql\b", r"postgresql", r"mysql", r"баз\w* данн", r"субд", r"mongodb"),
        0.9,
        0.0,
        0.6,
        "none",
    ),
    _rule(
        "linux",
        "Linux",
        "Linux",
        (r"\blinux\b", r"\bubuntu\b", r"\bdebian\b", r"\bbash\b", r"\bunix\b"),
        1.0,
        0.0,
        0.6,
        "none",
    ),
    _rule(
        "one_c",
        "1С",
        "1С",
        (r"(?<![\w])1[сc](?![\w])", r"1с:предприят", r"платформ\w* 1с"),
        0.8,
        0.0,
        0.45,
        "none",
    ),
    _rule(
        "docker",
        "Docker",
        "Docker",
        (r"\bdocker\b", r"контейнеризац"),
        0.8,
        0.0,
        0.55,
        "none",
    ),
    _rule(
        "kubernetes",
        "Kubernetes",
        "Kubernetes",
        (r"\bkubernetes\b", r"\bk8s\b"),
        0.7,
        0.0,
        0.4,
        "none",
    ),
    _rule(
        "cicd",
        "CI/CD",
        "CI/CD",
        (r"ci/cd", r"\bjenkins\b", r"gitlab ci", r"github actions"),
        0.7,
        0.0,
        0.5,
        "none",
    ),
    _rule(
        "cloud",
        "Облачные платформы",
        "Облачные платформы",
        (
            r"\baws\b",
            r"\bazure\b",
            r"google cloud",
            r"yandex cloud",
            r"яндекс облак",
            r"облачн\w* (?:платформ|сервис|инфраструктур)",
        ),
        0.7,
        0.0,
        0.45,
        "none",
    ),
    _rule(
        "devops",
        "DevOps-практики",
        "DevOps",
        (r"\bdevops\b", r"\bterraform\b", r"\bansible\b", r"\bnginx\b"),
        0.8,
        0.0,
        0.4,
        "none",
    ),
    _rule(
        "qa",
        "Тестирование ПО",
        "Тестирование ПО / QA",
        (
            r"\bqa\b",
            r"тестирован\w* (?:по\b|программ|приложен|сервис|функционал)",
            r"тест-кейс",
            r"баг-репорт",
            r"автотест",
            r"ручн\w* тестирован",
        ),
        0.8,
        0.0,
        0.6,
        "none",
    ),
    _rule(
        "analytics",
        "Аналитика данных",
        "Аналитика данных",
        (
            r"аналитик\w* данных",
            r"анализ\w* данных",
            r"дашборд",
            r"\bbi\b",
            r"power bi",
            r"tableau",
            r"метрик\w* (?:продукт|работ|эффективност)",
        ),
        0.7,
        0.0,
        0.55,
        "none",
    ),
)

# ---------------------------------------------------------------------------
# Роль, уровень, опыт, английский, образование
# ---------------------------------------------------------------------------

_NEGATION_RE = re.compile(
    r"без\s+(?:продаж\w*|холодных\s+звонков|звонков|обзвона|активных\s+продаж)"
    r"|не\s+нужно\s+продавать|никаких\s+продаж|no\s+sales|no\s+cold\s+calling"
)

_NEGATIVE_TITLE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"продаж",
        r"продавец",
        r"торгов\w* представител",
        r"телемаркет",
        r"холодн\w* звон",
        r"маркетолог",
        r"интернет-маркетинг",
        r"\bsmm\b",
        r"таргетолог",
        r"лидогенерат",
    )
)

_TARGET_TITLE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"поддержк",
        r"техподдержк",
        r"help\s*desk",
        r"service\s*desk",
        r"системн\w* администратор",
        r"сисадмин",
        r"системн\w* администрирован",
        r"\bit[- ]?специалист",
        r"\bит[- ]?специалист",
        r"специалист\w* по it",
        r"информационн\w* технологи",
        r"(?<![a-z])ai(?![a-z])",
        r"\bии\b",
        r"искусственн\w* интеллект",
        r"нейросет",
        r"автоматизац",
        r"бизнес-процесс",
        r"модератор",
        r"модерац",
        r"сообществ",
        r"community",
        r"сопровожден",
        r"начинающ\w* специалист",
        r"стажер",
        r"junior",
        r"оператор пк",
        r"оператор эвм",
        r"специалист\w* поддержк",
        r"специалист\w* по поддержке",
        r"специалист\w* по работе с данными",
        r"техническ\w* специалист",
        r"it[- ]?support",
        r"support engineer",
        r"support specialist",
        r"customer support",
        r"technical support",
        r"content moderator",
        r"\bmoderator\b",
        r"\bautomation\b",
        r"начинающий it",
    )
)

_GENERIC_TITLE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"специалист",
        r"оператор",
        r"консультант",
        r"координатор",
        r"ассистент",
        r"диспетчер",
        r"сотрудник",
        r"менеджер",
    )
)

# Роли разработки: для них отдельно учитывается отсутствие подтверждённого
# коммерческого опыта программирования / ML / AI-разработки.
_DEV_TITLE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"программист",
        r"разработчик",
        r"\bdeveloper\b",
        r"\bsoftware engineer\b",
        r"\bml[- ]?(?:engineer|инженер)\b",
        r"\bai[- ]?(?:engineer|инженер)\b",
        r"\bml\s*/\s*ai\b",
        r"\bai\s*/\s*ml\b",
        r"\bml[- ]?разработчик\b",
        r"\bai[- ]?разработчик\b",
        r"машинн\w* обучени",
        r"\bdata scientist\b",
        r"\bdata engineer\b",
        r"\bfrontend\b|\bbackend\b|\bfull[- ]?stack\b",
        r"инженер[- ]?программист",
        r"веб[- ]?разработчик",
        r"\bdevops\b",
    )
)

_TRAINABLE_TEXT_RE = re.compile(
    r"обучени|наставник|ментор|стажировк|готовы обучить|обучаем|без опыта"
    r"|опыт\w* не требуется|no experience|trainee|internship"
)

_SENIOR_RE = re.compile(
    r"\bsenior\b|\blead\b|\bteam\s*lead\b|\bteamlead\b|\bhead\b|\bprincipal\b|\barchitect\b"
    r"|ведущ|главн|руководител|архитектор|эксперт|директор"
)
_MIDDLE_RE = re.compile(r"\bmiddle\b|\bmid\b|средн\w* уровень")
_JUNIOR_RE = re.compile(
    r"\bjunior\b|\bintern\b|\btrainee\b|начинающ|стажер|без опыта|опыт не требуется"
    r"|no experience|помощник\s+(?:системн\w* администратор|сисадмин|разработчик|программист)"
    r"|ассистент\s+(?:системн\w* администратор|разработчик)"
)

_EXPERIENCE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"(?:опыт|стаж)\w*(?:\s+работы)?[^.;]{0,60}?(?:от|не менее|более)\s+(\d+(?:[.,]\d+)?)\s*(?:\+\s*)?(?:год|года|лет)",
        r"от\s+(\d+(?:[.,]\d+)?)\s*(?:\+\s*)?(?:год|года|лет)\s+(?:опыта|работы|в\s+(?:it|ит|сфере|области|поддержк|администрирован))",
        r"(?:опыт|стаж)\w*[^.;]{0,20}?(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:год|года|лет)",
        r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:год|года|лет)\s+(?:опыта|работы)",
        r"(\d+(?:[.,]\d+)?)\+?\s*(?:год|года|лет)\s+(?:опыта|работы)",
        r"(?:experience|exp)\w*[^.;]{0,20}?(?:from|at least|over)\s+(\d+(?:[.,]\d+)?)\s*(?:\+\s*)?(?:year|years)",
        r"(\d+(?:[.,]\d+)?)\+?\s*(?:year|years)\s+(?:of\s+)?experience",
        r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:year|years)\s+(?:of\s+)?experience",
    )
)
_NO_EXPERIENCE_RE = re.compile(r"без опыта|опыт\w*\s+не\s+требуется|no experience|не требуется опыт")

_TRAINABLE_TEXT_RE = re.compile(
    r"обучени\w*[^.;]{0,60}(?:за счет|за счёт|с нуля|внутренн|наставник|сотрудник|новых|стандарт)"
    r"|наставник|ментор|стажировк|готовы\s+(?:обучить|обучать)|обучаем|без опыта"
    r"|опыт\w*\s+не\s+требуется|no experience|trainee|internship|\bjunior\b|стажер|начинающ"
)

_ENGLISH_MENTION_RE = re.compile(r"английск|\benglish\b|англ\.?\s*язык")
_ENGLISH_LEVELS = (
    ("C2", re.compile(r"\bc2\b|native speaker|носител\w* язык")),
    (
        "C1",
        re.compile(
            r"\bc1\b|\badvanced\b|свободн\w* (?:владени|английск|разговорн|речь)"
            r"|английск\w*[^.]{0,25}свободн|\bfluent\b|свободный английский"
        ),
    ),
    ("B2", re.compile(r"\bb2\b|upper[- ]?intermediate|выше среднего|high[- ]?intermediate")),
    (
        "A2",
        re.compile(
            r"\ba2\b|\belementary\b|pre[- ]?intermediate|базов\w* (?:уровень|английск|знани)"
            r"|начальн\w* (?:уровень|английск)"
        ),
    ),
    (
        "B1",
        re.compile(
            r"\bb1\b|\bintermediate\b|разговорн\w* английск|техническ\w* английск"
            r"|средн\w* уровень (?:английск|владени)|чтени\w* (?:техническ|документац)"
            r"|английск\w*[^.]{0,25}(?:техническ|чтени|документац)"
        ),
    ),
)


def _strip_negations(text: str) -> str:
    return re.sub(r"\s+", " ", _NEGATION_RE.sub(" ", text)).strip()


def classify_role(title: str) -> tuple[str, float, str]:
    """Вернуть (класс роли, множитель навыков, пояснение).

    Классы: ``negative`` (продажи/маркетинг), ``dev`` (программист,
    разработчик, ML/AI Engineer), ``target`` (целевые направления),
    ``generic`` (общее название), ``other`` (вне целевых направлений).
    """
    normalized = normalize_text(title)
    cleaned = _strip_negations(normalized)
    if any(pattern.search(cleaned) for pattern in _NEGATIVE_TITLE_PATTERNS):
        return (
            "negative",
            0.25,
            "Роль связана с продажами, холодными звонками или активным маркетингом — "
            "не приоритетное направление (итог ограничен 45%)",
        )
    if any(pattern.search(cleaned) for pattern in _DEV_TITLE_PATTERNS):
        return (
            "dev",
            0.85,
            "Роль программиста/разработчика/ML/AI Engineer: коммерческий опыт разработки "
            "у кандидата не подтверждён — требования к программированию и ML/AI учитываются отдельно",
        )
    if any(pattern.search(cleaned) for pattern in _TARGET_TITLE_PATTERNS):
        return "target", 1.0, ""
    if any(pattern.search(cleaned) for pattern in _GENERIC_TITLE_PATTERNS):
        return (
            "generic",
            0.85,
            "Название должности общее — оценка выполнена по описанию и требованиям",
        )
    return (
        "other",
        0.45,
        "Название должности не относится к целевым направлениям — соответствие снижено",
    )


def is_trainable_role(level: str, min_years: int | None, text_norm: str) -> bool:
    """Junior/стажировка или работодатель явно предлагает обучение.

    «Машинное обучение» и «обучение моделей/пользователей» не считаются
    предложением работодателя обучить сотрудника.
    """
    if level == "junior" or min_years == 0:
        return True
    cleaned = re.sub(
        r"машинн\w* обучени\w*|обучени\w* модел\w*|обучени\w* (?:клиент|пользовател)\w*",
        " ",
        text_norm,
    )
    return bool(_TRAINABLE_TEXT_RE.search(cleaned))


# ---------------------------------------------------------------------------
# Профессиональная классификация и релевантность
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfessionInfo:
    key: str
    label: str
    relevance: str  # priority | qualified_non_priority | non_target
    allowed_confirmed: frozenset[str] = frozenset()
    allowed_education: frozenset[str] = frozenset()
    cap: float | None = None
    cap_reason: str = ""


def _profession(
    key: str,
    label: str,
    relevance: str = "priority",
    confirmed: tuple[str, ...] = (),
    education: tuple[str, ...] = (),
    cap: float | None = None,
    cap_reason: str = "",
) -> ProfessionInfo:
    return ProfessionInfo(
        key=key,
        label=label,
        relevance=relevance,
        allowed_confirmed=frozenset(confirmed),
        allowed_education=frozenset(education),
        cap=cap,
        cap_reason=cap_reason,
    )


_SUPPORT_CONFIRMED = ("helpdesk", "client_service")
_IT_EDU = ("sysadmin", "networks")

PROF_TECH_SUPPORT = _profession(
    "tech_support", "Техническая поддержка / Helpdesk / Service Desk",
    confirmed=_SUPPORT_CONFIRMED, education=_IT_EDU,
)
PROF_AI_SUPPORT = _profession(
    "ai_support", "AI Support / LLM Support / AI Operations",
    confirmed=_SUPPORT_CONFIRMED, education=_IT_EDU,
)
PROF_JUNIOR_IT = _profession(
    "junior_it", "Junior IT Specialist",
    confirmed=_SUPPORT_CONFIRMED, education=_IT_EDU,
)
PROF_SYSADMIN = _profession(
    "sysadmin", "Системное и сетевое администрирование",
    confirmed=(), education=_IT_EDU,
)
PROF_SOFTWARE_SUPPORT = _profession(
    "software_support", "Технический специалист / сопровождение ПО",
    confirmed=_SUPPORT_CONFIRMED, education=_IT_EDU,
)
PROF_QA = _profession("qa_manual", "QA Manual / Junior QA")
PROF_AUTOMATION = _profession("junior_python_automation", "Junior Python / автоматизация")
PROF_MODERATION = _profession(
    "moderation_trust_safety", "Контент-модерация / Trust & Safety",
    confirmed=("moderation",),
)
PROF_IT_OPS = _profession(
    "it_operations", "Операционные IT-роли (мониторинг / NOC)",
    confirmed=("helpdesk",), education=_IT_EDU,
)
PROF_BUSINESS_ASSISTANT = _profession(
    "business_assistant", "Бизнес-ассистент / Project Assistant",
    confirmed=("assistant_ops",),
)
PROF_DEV = _profession("dev", "Разработка ПО / ML / AI Engineering")
PROF_INFOSEC = _profession(
    "infosec",
    "Информационная безопасность",
    relevance="qualified_non_priority",
    cap=35.0,
    cap_reason="вне приоритета и требует профильной квалификации и опыта в ИБ",
)
PROF_OTHER_IT = _profession(
    "other_it",
    "IT вне приоритетных направлений",
    relevance="qualified_non_priority",
    cap=45.0,
    cap_reason="IT-направление вне приоритета и требует профильной квалификации",
)
PROF_SALES = _profession(
    "sales_marketing",
    "Продажи / маркетинг",
    relevance="non_target",
    cap=45.0,
    cap_reason="неприоритетное направление (продажи, холодные звонки, маркетинг)",
)
PROF_FOOD = _profession(
    "food_retail_service",
    "Рестораны / общепит / розница / сервис",
    relevance="non_target",
    cap=25.0,
    cap_reason="профессия вне IT-направлений и не соответствует опыту и образованию кандидата",
)
PROF_MEDICINE = _profession(
    "medicine",
    "Медицина",
    relevance="non_target",
    cap=25.0,
    cap_reason="профессия вне IT-направлений и требует медицинской квалификации",
)
PROF_OTHER_NON_IT = _profession(
    "other_non_it",
    "Профессия вне целевых направлений",
    relevance="non_target",
    cap=25.0,
    cap_reason="профессия вне IT-направлений и не соответствует опыту и образованию кандидата",
)
PROF_UNKNOWN = _profession(
    "unknown_generic",
    "Профессия не определена",
    relevance="non_target",
    cap=30.0,
    cap_reason="профессия не отнесена к приоритетным направлениям",
)

_MEDICINE_RE = re.compile(
    r"стоматолог|ассистент\s+врач|\bврач\b|врача|медсестр|медбрат|медицинск|фельдшер|"
    r"фармацевт|ортодонт|зубн\w* техник|санитар|хирург|терапевт"
)
_FOOD_RETAIL_RE = re.compile(
    r"ресторан|повар|кассир|официант|бармен|кухонн|общепит|фастфуд|пекарь|кондитер|"
    r"посудомо|хостес|мерчендайзер|грузчик|уборщик|курьер|продавец|розниц|супермаркет|"
    r"кафе\b|пиццер|заготовщик|комплектовщик|кладовщик|упаковщик|флорист|сотрудник\s+магазина"
)
_OTHER_NON_IT_RE = re.compile(
    r"инженер[- ]?сметчик|сметчик|машинист|водитель|электрик|сантехник|слесарь|сварщик|"
    r"строител|прораб|юрист|бухгалтер|экономист|финансист|банковск|страхов|риелтор|"
    r"агент по|ученик[- ]?оператор|оператор\s+сфм|гостев\w* дом|горничн|обслуживани\w* гостев|"
    r"парикмахер|мастер маникюра|няня|сиделка|охранник|полицейск|военнослуж|пожарн|"
    r"логист|сотрудник склада|инженер\w* по эксплуатации|тестировщик городских|"
    r"отметка магазинов|культурных мест|руководитель проекта .*финансирован"
)
_SALES_MARKETING_RE = re.compile(
    r"продаж|продавец|торгов\w* представител|телемаркет|холодн\w* звон|маркетолог|"
    r"интернет-маркетинг|\bsmm\b|таргетолог|лидогенерат"
)
_INFOSEC_RE = re.compile(
    r"информационн\w* безопасн|кибербезопасн|\binfosec\b|инфобез|"
    r"(?:специалист|консультант|аналитик|инженер)\w* по (?:иб|информационной безопасн)|"
    r"security\s+(?:consultant|engineer|analyst)"
)
_MODERATION_RE = re.compile(
    r"модератор|модерац|контент-модерац|trust\s*&\s*safety|community\s+moderator|"
    r"community\s+manager"
)
_QA_RE = re.compile(
    r"\bqa\b|qa[- ]?manual|manual\s+qa|тестировщик|тестирован\w* по|"
    r"инженер\w* по тестирован|тестировани\w* программ"
)
_BUSINESS_ASSISTANT_RE = re.compile(
    r"бизнес[- ]?ассистент|project\s+assistant|проджект[- ]?менеджер|"
    r"административн\w* ассистент|офис[- ]?менеджер|помощник\w* руководител|"
    r"помощник\w* генерального директора|персональн\w* ассистент|executive\s+assistant|секретарь"
)
_IT_OPS_RE = re.compile(
    r"группа мониторинга|специалист\w* (?:группы )?мониторинга|"
    r"мониторинг\w* (?:it|ит|инфраструктур|сервер|систем|сет|сервис|доступност)|"
    r"\bnoc\b|it[- ]?операц|операционн\w* it|"
    r"дежурн\w* (?:смен|инженер)|эксплуатац\w* it|it[- ]?эксплуатац"
)
_SYSADMIN_RE = re.compile(
    r"системн\w* администратор|сисадмин|системн\w* администрирован|сетев\w* инженер|"
    r"network\s+engineer|системн\w* инженер|linux[- ]?администратор|администратор\w* сет"
)
_SOFTWARE_SUPPORT_RE = re.compile(
    r"сопровождени\w* по|техническ\w* сопровождени|специалист\w* сопровождени|"
    r"техническ\w* специалист|application\s+support|поддержк\w* программн|"
    r"сопровождени\w* программн|внедрени\w* и сопровождени"
)
_TECH_SUPPORT_RE = re.compile(
    r"поддержк|help\s*desk|service\s*desk|support\s+specialist|technical\s+support|"
    r"support\s+engineer|специалист\w* поддержк|консультант\w*.*поддержк|оператор\w* чат"
)
_JUNIOR_IT_RE = re.compile(
    r"junior\s+it|начинающ\w* специалист\w*\s+it|начинающ\w*\s+it\b|\bit[- ]?специалист\b|"
    r"\bit\s+специалист\b|младший\w* специалист\w*\s+it|junior\s+it\s+specialist"
)
_AI_SUPPORT_RE = re.compile(
    r"ai[- ]?support|llm[- ]?support|ai[- ]?operations|ai[- ]?операц|"
    r"поддержк\w* (?:ai|ии|llm)|(?:ai|ии|llm)[- ]?поддержк|"
    r"специалист\w* по работе с ai|ai[- ]?инструмент|оператор\w* (?:ai|ии|llm)|llm[- ]?операц"
)
_AUTOMATION_RE = re.compile(r"автоматизац|business\s+process\s+automation|\brpa\b|инженер\w* по автоматизац")
_IT_MARKERS_RE = re.compile(
    r"\bit\b|ит-|информационн\w* технологи|программн|сервер|linux|windows|"
    r"баз\w* данн|\bapi\b|\bsql\b|1[сc]|технолог|цифров|данн|веб|сайт|приложен|систем"
)
_GENERIC_TITLE_RE = re.compile(
    r"^(?:специалист|оператор|консультант|координатор|менеджер|ассистент|помощник|сотрудник|инженер|диспетчер|администратор)\b"
)


def classify_profession(vacancy: Vacancy) -> ProfessionInfo:
    """Определить профессию/направление и её релевантность кандидату.

    Название должности имеет приоритет; описание используется только как
    fallback для смежных/неоднозначных названий. Медицина, общепит/розница,
    продажи/маркетинг и прочие нецелевые профессии классифицируются раньше
    общих слов вроде «сотрудник», «ассистент», «менеджер».
    """
    title = _strip_negations(normalize_text(vacancy.title))
    description = normalize_text(vacancy.description or "")
    combined = f"{title} {description}"

    # 1. Принципиально нерелевантные профессии (по названию).
    if _MEDICINE_RE.search(title):
        return PROF_MEDICINE
    if _FOOD_RETAIL_RE.search(title):
        return PROF_FOOD
    if _OTHER_NON_IT_RE.search(title):
        return PROF_OTHER_NON_IT
    if _SALES_MARKETING_RE.search(title):
        return PROF_SALES

    # 2. Профильные и смежные IT-направления.
    if _INFOSEC_RE.search(title):
        return PROF_INFOSEC
    if any(pattern.search(title) for pattern in _DEV_TITLE_PATTERNS):
        return PROF_DEV
    if _MODERATION_RE.search(title):
        return PROF_MODERATION
    if _IT_OPS_RE.search(title):
        return PROF_IT_OPS
    if _BUSINESS_ASSISTANT_RE.search(title):
        return PROF_BUSINESS_ASSISTANT
    if _QA_RE.search(title):
        qa_it_context = bool(
            re.search(
                r"(?:по\b|программ|приложен|сайт|\bapi\b|\bsql\b|баг|тест-кейс|регресс|"
                r"ручн\w* тестирован|\bqa\b|мобильн|веб|интерфейс)",
                f"{title} {description}",
            )
        )
        if qa_it_context or re.search(r"\bqa\b|manual\s+qa", title):
            return PROF_QA
        return PROF_OTHER_NON_IT
    if _SYSADMIN_RE.search(title):
        return PROF_SYSADMIN
    if _AI_SUPPORT_RE.search(title):
        return PROF_AI_SUPPORT
    if _SOFTWARE_SUPPORT_RE.search(title):
        return PROF_SOFTWARE_SUPPORT
    if _TECH_SUPPORT_RE.search(title):
        return PROF_TECH_SUPPORT
    if _JUNIOR_IT_RE.search(title):
        return PROF_JUNIOR_IT
    if _AUTOMATION_RE.search(title):
        return PROF_AUTOMATION

    # 3. Fallback по описанию для смежных названий (не исключаем из-за названия).
    if _INFOSEC_RE.search(description):
        return PROF_INFOSEC
    if _MODERATION_RE.search(description):
        return PROF_MODERATION
    if re.search(r"техническ\w* поддержк|help\s*desk|service\s*desk|обращени\w* пользовател|\bтикет", description):
        return PROF_TECH_SUPPORT
    if re.search(r"системн\w* администрирован|администрирован\w* сервер|\blinux\b|active directory|windows server", description):
        return PROF_SYSADMIN
    if _QA_RE.search(description) and _IT_MARKERS_RE.search(description):
        return PROF_QA
    if _IT_OPS_RE.search(description) and _IT_MARKERS_RE.search(description):
        return PROF_IT_OPS
    if re.search(r"автоматизац\w* (?:бизнес-процесс|процесс)", combined):
        return PROF_AUTOMATION
    if _IT_MARKERS_RE.search(combined):
        return PROF_OTHER_IT
    if _GENERIC_TITLE_RE.search(title):
        return PROF_UNKNOWN
    return PROF_OTHER_NON_IT


# ---------------------------------------------------------------------------
# Общие (soft) навыки и разбор обязательных/желательных требований
# ---------------------------------------------------------------------------

_SOFT_SKILL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), label)
    for pattern, label in (
        (r"коммуникабельн", "коммуникабельность"),
        (r"грамотн\w* речь", "грамотная речь"),
        (r"делов\w* общени", "деловое общение"),
        (r"делов\w* переписк", "деловая переписка"),
        (r"телефонн\w* переговор", "телефонные переговоры"),
        (r"стрессоустойчив", "стрессоустойчивость"),
        (r"ответственност", "ответственность"),
        (r"внимательн\w* к деталям|внимательность", "внимательность"),
        (r"пунктуальн", "пунктуальность"),
        (r"работ\w* в команде|работать в коллективе|умени\w* работать в коллективе", "работа в команде"),
        (r"клиентоориентирован|ориентация на клиента", "клиентоориентированность"),
        (r"навык\w* переговор", "навыки переговоров"),
        (r"обучаемост", "обучаемость"),
        (r"исполнительност", "исполнительность"),
        (r"многозадачност", "многозадачность"),
        (r"аккуратн", "аккуратность"),
        (r"вежливост", "вежливость"),
        (r"тактичност", "тактичность"),
        (r"самостоятельност", "самостоятельность"),
        (r"инициативнос", "инициативность"),
    )
)

_OPTIONAL_HEADING_RE = re.compile(
    r"^(?:будет\s+(?:преимуществом|плюсом)|желательн|nice\s+to\s+have|"
    r"дополнительн\w*\s+плюс|необязательн|опциональн|плюсы\s+и\s+пожелания)"
)
_OPTIONAL_INLINE_RE = re.compile(
    r"будет\s+(?:плюсом|преимуществом)|желательн|приветствуется|nice\s+to\s+have|"
    r"не\s+обязательн|как\s+плюс|is\s+a\s+plus|will\s+be\s+a\s+plus"
)


def detect_soft_skills(text_norm: str) -> list[str]:
    """Общие навыки (soft skills), которые не являются профессиональной квалификацией."""
    found: list[str] = []
    for pattern, label in _SOFT_SKILL_PATTERNS:
        if label not in found and pattern.search(text_norm):
            found.append(label)
    return found


def split_requirement_segments(vacancy: Vacancy) -> list[tuple[str, bool]]:
    """Разбить текст вакансии на сегменты (текст, необязательный_ли).

    Обязательные: название, ключевые навыки, обычные разделы описания.
    Необязательные: разделы «Будет преимуществом / плюсом / желательно» и
    строки с «будет плюсом», «желательно», «приветствуется» и т.п.
    """
    segments: list[tuple[str, bool]] = []
    title_norm = normalize_text(vacancy.title)
    if title_norm:
        segments.append((title_norm, False))
    for skill in vacancy.key_skills or []:
        skill_norm = normalize_text(skill)
        if skill_norm:
            segments.append((skill_norm, False))

    optional_section = False
    for raw_line in (vacancy.description or "").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        is_bullet = stripped.startswith(("•", "-", "–", "—", "*", "·"))
        content = stripped.lstrip("•-–—*· ").strip()
        line_norm = normalize_text(content)
        if not line_norm:
            continue
        if _OPTIONAL_HEADING_RE.search(line_norm):
            optional_section = True
            segments.append((line_norm, True))
            continue
        if not is_bullet and len(line_norm) <= 90 and not line_norm.endswith((".", ";", ":")):
            # Заголовок следующего раздела сбрасывает режим «желательно».
            optional_section = False
        # Внутри строки предложения могут иметь разный статус: например,
        # «Опыт поддержки клиентов обязателен. Опыт продаж будет плюсом.»
        sentences = [
            part.strip()
            for part in re.split(r"(?<=[.!?])\s+|;\s+", content)
            if part.strip()
        ] or [content]
        for sentence in sentences:
            sentence_norm = normalize_text(sentence)
            if not sentence_norm:
                continue
            optional = optional_section or bool(_OPTIONAL_INLINE_RE.search(sentence_norm))
            segments.append((sentence_norm, optional))
    return segments


def detect_level(title: str) -> str:
    normalized = normalize_text(title)
    if _SENIOR_RE.search(normalized):
        return "senior"
    if _JUNIOR_RE.search(normalized):
        return "junior"
    if _MIDDLE_RE.search(normalized):
        return "middle"
    return "unknown"


def extract_min_years(text_norm: str) -> int | float | None:
    """Извлечь минимальный требуемый опыт в годах из текста (поддерживает 1,5 лет)."""
    candidates: list[float] = []
    for pattern in _EXPERIENCE_PATTERNS:
        for match in pattern.finditer(text_norm):
            for group in match.groups():
                if group is None:
                    continue
                try:
                    candidates.append(float(group.replace(",", ".")))
                except ValueError:
                    continue
                break
    if candidates:
        value = max(candidates)
        return int(value) if value.is_integer() else value
    if _NO_EXPERIENCE_RE.search(text_norm):
        return 0
    return None


def detect_english_requirement(text_norm: str, vacancy_lang: str) -> tuple[str | None, str | None]:
    """Вернуть (требуемый уровень, источник требования)."""
    if _ENGLISH_MENTION_RE.search(text_norm):
        for level, pattern in _ENGLISH_LEVELS:
            if pattern.search(text_norm):
                return level, "explicit"
        # Английский упомянут без уровня: считаем базовое требование B1.
        return "B1", "explicit"
    if vacancy_lang == "en":
        return "B1", "vacancy_language_en"
    return None, None


def education_component(
    text_norm: str, *, education_relevant: bool = True
) -> tuple[float, str]:
    """Оценка образования (доля от 5 баллов).

    ``education_relevant`` показывает, относится ли подтверждённое образование
    кандидата (сетевое и системное администрирование) к профессии вакансии.
    Если образование с профессией не связано, оно не даёт почти максимальный
    балл: не более 0.2 (1.0 из 5), а при явном требовании профильного/высшего
    образования — не более 0.1.
    """
    education_display = CANDIDATE_EDUCATION["display"]
    requires_higher = re.search(
        r"высшее (?:образование|техническое|профильное|экономическое|it)|высшее\s*[-–—]|оконченное высшее|\bвуз\b",
        text_norm,
    )
    requires_profile = re.search(
        r"среднее профессиональное|средне-специальное|среднее специальное|профильное образование"
        r"|техническое образование|образование\w* (?:в сфере|по направлению|в области)"
        r"|сетевое и системное администрирование|it-образование|"
        r"(?:среднее|высшее)\s+медицинское образование|сестринское дело",
        text_norm,
    )
    no_requirement = re.search(
        r"образование\s+не\s+(?:важно|требуется)|не\s+требуется\s+образование|любое образование",
        text_norm,
    )

    if not education_relevant:
        if requires_higher or requires_profile:
            return (
                0.1,
                f"{education_display} не связано с профессией и не закрывает требование "
                "профильного/высшего образования — не засчитано как профильная база",
            )
        return (
            0.2,
            f"{education_display} не связано с профессией — не засчитывается "
            "как профильная образовательная база",
        )

    if requires_higher:
        if re.search(
            r"среднее профессиональное|средне-специальное|среднее специальное|неполное высшее"
            r"|высшее\s+или\s+средн|или\s+средн|студент\w*\s+старших|любое\s+(?:высшее|образование)",
            text_norm,
        ):
            return 1.0, f"Требуется высшее или среднее профессиональное образование — подходит ({education_display})"
        return (
            0.35,
            f"Требуется высшее образование; у кандидата среднее профессиональное ({education_display}) — частичное соответствие",
        )
    if requires_profile:
        return 1.0, f"Требуется профильное образование — есть СПО по сетевому и системному администрированию ({education_display})"
    if no_requirement:
        return 1.0, "Образование не требуется"
    return 0.85, f"{education_display} (особых требований в вакансии нет)"


def _short_list(items: list[str], limit: int = 3) -> str:
    if not items:
        return ""
    shown = items[:limit]
    text = ", ".join(shown)
    if len(items) > limit:
        text += " и др."
    return text


class VacancyEvaluator:
    """Детерминированный оценщик вакансий."""

    evaluator_name = EVALUATOR_VERSION

    def evaluate(self, vacancy: Vacancy, settings: SettingsSnapshot) -> Evaluation:
        title_norm = normalize_text(vacancy.title)
        full_text = normalize_text(
            "\n".join(
                [
                    vacancy.title or "",
                    vacancy.description or "",
                    " ".join(vacancy.key_skills or []),
                ]
            )
        )
        vacancy_lang = detect_language(f"{vacancy.title or ''}\n{vacancy.description or ''}")

        filter_result = apply_hard_filters(vacancy, settings)
        role_class, role_factor, role_note = classify_role(vacancy.title)
        profession = classify_profession(vacancy)
        dev_role = profession.key == "dev" or role_class == "dev"
        level = detect_level(vacancy.title)
        min_years = extract_min_years(full_text)
        trainable = is_trainable_role(level, min_years, full_text)
        english_required, english_evidence = detect_english_requirement(full_text, vacancy_lang)
        soft_skills = detect_soft_skills(full_text)
        segments = split_requirement_segments(vacancy)

        # Какие подтверждённые/образовательные навыки релевантны профессии.
        allowed_confirmed = set(profession.allowed_confirmed)
        allowed_education = set(profession.allowed_education)
        if profession.key in ("dev", "junior_python_automation") and trainable:
            allowed_confirmed.update({"helpdesk", "client_service", "assistant_ops"})
            allowed_education.update({"sysadmin", "networks"})

        # --- Обнаружение обязательных требований по навыкам -------------------
        # Категории: confirmed (подтверждено опытом), education (база по
        # образованию), interest (личный интерес, НЕ опыт), missing (нет
        # подтверждения). В реальное совпадение входят только релевантные
        # профессии confirmed и education; interest даёт 0.
        # Необязательные пожелания («будет преимуществом» и т.п.) не снижают оценку.
        detected: list[tuple[SkillRule, str, float, bool]] = []
        optional_requirements: list[str] = []
        for rule in _RULES:
            mandatory_match = False
            optional_match = False
            for segment_text, is_optional in segments:
                if any(pattern.search(segment_text) for pattern in rule.patterns):
                    if is_optional:
                        optional_match = True
                    else:
                        mandatory_match = True
            if not mandatory_match and not optional_match:
                # Совпадение через границы строк — считаем обязательным требованием.
                if any(pattern.search(full_text) for pattern in rule.patterns):
                    mandatory_match = True
                else:
                    continue
            if not mandatory_match and optional_match:
                if rule.gap_label not in optional_requirements:
                    optional_requirements.append(rule.gap_label)
                continue
            if rule.evidence == "confirmed":
                category, skill_credit = "confirmed", rule.credit
            elif rule.evidence == "education":
                category, skill_credit = "education", rule.credit
            elif rule.evidence == "interest":
                category, skill_credit = "interest", 0.0
            else:
                category, skill_credit = "missing", 0.0
            detected.append((rule, category, skill_credit, mandatory_match))

        matched_skills: list[str] = []
        confirmed_skills: list[str] = []
        education_skills: list[str] = []
        interest_skills: list[str] = []
        learnable_skills: list[str] = []
        long_term_skills: list[str] = []
        missing_skills: list[str] = []
        missing_mandatory_skills: list[str] = []
        irrelevant_skills: list[str] = []
        detected_details: list[dict] = []

        def _add_missing(label: str) -> None:
            if label not in missing_skills:
                missing_skills.append(label)

        total_weight = 0.0
        earned_weight = 0.0
        unconfirmed_weight = 0.0
        unconfirmed_learnable_sum = 0.0
        for rule, category, skill_credit, mandatory in detected:
            relevant = True
            if category == "confirmed":
                relevant = rule.key in allowed_confirmed
            elif category == "education":
                relevant = rule.key in allowed_education

            if category in ("confirmed", "education"):
                if relevant:
                    total_weight += rule.weight
                    earned_weight += rule.weight * skill_credit
                    if category == "confirmed":
                        matched_skills.append(rule.label)
                        confirmed_skills.append(rule.label)
                    else:
                        education_skills.append(rule.label)
                else:
                    skill_credit = 0.0
                    if rule.gap_label not in irrelevant_skills:
                        irrelevant_skills.append(rule.gap_label)
            else:
                total_weight += rule.weight
                unconfirmed_weight += rule.weight
                unconfirmed_learnable_sum += rule.weight * rule.learnable
                _add_missing(rule.gap_label)
                if mandatory and rule.gap_label not in missing_mandatory_skills:
                    missing_mandatory_skills.append(rule.gap_label)
                if category == "interest" and rule.gap_label not in interest_skills:
                    interest_skills.append(rule.gap_label)
                if rule.learnable >= 0.55:
                    if rule.gap_label not in learnable_skills:
                        learnable_skills.append(rule.gap_label)
                elif rule.gap_label not in long_term_skills:
                    long_term_skills.append(rule.gap_label)
            detected_details.append(
                {
                    "key": rule.key,
                    "label": rule.label,
                    "gap_label": rule.gap_label,
                    "status": category,
                    "credit": rule.credit,
                    "skill_credit": skill_credit,
                    "mandatory": mandatory,
                    "relevant": relevant,
                    "contributes_to_match": category in ("confirmed", "education") and relevant,
                    "learnable": rule.learnable,
                    "weight": rule.weight,
                    "evidence": rule.evidence,
                }
            )

        if total_weight > 0:
            skills_ratio = earned_weight / total_weight
        else:
            skills_ratio = 0.1 if profession.relevance == "priority" else 0.0
        skills_score = 38.0 * skills_ratio * role_factor

        # --- Потенциал освоения ------------------------------------------------
        if not detected:
            learn_raw = 0.4 if profession.relevance == "priority" else 0.2
            learn_note = "Явные профессиональные требования не распознаны — потенциал оценён по направлению"
        elif unconfirmed_weight <= 0:
            learn_raw = 0.9
            learn_note = "Подтверждённых пробелов по распознанным требованиям нет"
        else:
            missing_share = unconfirmed_weight / total_weight
            avg_learnable = unconfirmed_learnable_sum / unconfirmed_weight
            learn_raw = max(0.15, min(0.95, 1.0 - missing_share * (1.0 - avg_learnable)))
            if dev_role:
                learn_raw = max(0.15, learn_raw * (0.9 if trainable else 0.65))
                if trainable:
                    learn_note = (
                        "интерес и обучаемость учтены, но коммерческий опыт разработки не подтверждён; "
                        "вакансия предполагает обучение/стажировку"
                    )
                else:
                    learn_note = (
                        "для роли разработчика недостающие навыки (программирование, ML/AI) требуют "
                        "длительного обучения и подтверждённого опыта"
                    )
            elif learn_raw >= 0.65:
                if interest_skills:
                    learn_note = (
                        "недостающие навыки реалистично освоить; личные интересы не считаются "
                        "подтверждённым опытом, но помогают обучению"
                    )
                else:
                    learn_note = (
                        "недостающие навыки реалистично освоить: направление совпадает с интересами "
                        "и IT-образованием"
                    )
            else:
                learn_note = "часть недостающих требований потребует длительного обучения"
        if profession.relevance == "non_target":
            learn_raw = min(learn_raw, 0.15)
            learn_note = (
                "профессия вне целевых направлений — потенциал освоения не компенсирует нерелевантность"
            )
        elif profession.relevance == "qualified_non_priority":
            learn_raw = min(learn_raw, 0.35)
        learn_score = 10.0 * learn_raw

        # --- Опыт и уровень ----------------------------------------------------
        if min_years is None:
            exp_base = 0.75
            years_note = "опыт не регламентирован"
        elif min_years == 0:
            exp_base = 1.0
            years_note = "опыт не требуется"
        elif min_years <= 1:
            exp_base = 0.85
            years_note = f"требуется опыт от {min_years} г. — у кандидата около 1,3 года общего опыта (L1 поддержка, модерация Discord, менеджер PRO100)"
        elif min_years <= 2:
            exp_base = 0.6
            years_note = f"требуется опыт от {min_years} лет — у кандидата около 1,3 года общего опыта, профильный опыт короче (частичное соответствие)"
        elif min_years <= 3:
            exp_base = 0.3
            years_note = f"требуется опыт от {min_years} лет — у кандидата около 1,3 года общего опыта (несоответствие)"
        else:
            exp_base = 0.12
            years_note = f"требуется опыт от {min_years} лет — существенное несоответствие опыту кандидата"

        level_display = {
            "senior": "Senior/руководящий",
            "middle": "Middle",
            "junior": "Junior/начинающий",
        }.get(level, "уровень не указан")
        if dev_role:
            if trainable:
                exp_raw = min(exp_base, 0.5)
                level_note = (
                    f"роль разработчика/ML/AI ({level_display}): подтверждённого коммерческого опыта "
                    "разработки нет, но вакансия предполагает Junior/обучение/стажировку — опыт не блокирует рассмотрение"
                )
            else:
                exp_raw = min(exp_base, 0.15)
                level_note = (
                    f"роль разработчика/ML/AI ({level_display}): подтверждённого коммерческого опыта "
                    "разработки нет — существенное несоответствие"
                )
        elif level == "senior":
            exp_raw = min(exp_base, 0.15)
            level_note = "уровень Senior/руководящий — существенное несоответствие"
        elif level == "middle":
            exp_raw = min(exp_base, 0.45)
            level_note = "уровень Middle — кандидат находится на начальном уровне"
        elif level == "junior":
            if min_years is None or min_years <= 1:
                exp_raw = max(exp_base, 0.95)
                years_note = years_note if min_years else "опыт не требуется"
            else:
                exp_raw = min(exp_base, 0.6)
            level_note = "уровень Junior/начинающий — соответствует"
        else:
            exp_raw = exp_base
            level_note = "уровень в названии не указан"
        exp_score = 14.0 * exp_raw

        # --- Образование -------------------------------------------------------
        # Если образование кандидата не относится к профессии (бизнес-ассистент,
        # ИБ, общепит, медицина, продажи и т.п.), оно не даёт почти максимальный балл.
        edu_raw, edu_note = education_component(
            full_text, education_relevant=bool(allowed_education)
        )
        edu_score = 5.0 * edu_raw

        # --- Английский --------------------------------------------------------
        eng_score_raw = 1.0
        eng_reason = ""
        if english_required is None:
            eng_reason = "Английский язык в требованиях не указан"
        else:
            required_rank = ENGLISH_LEVEL_RANK.get(english_required, 3)
            candidate_rank = ENGLISH_LEVEL_RANK[CANDIDATE_ENGLISH_LEVEL]
            if english_evidence == "vacancy_language_en" and required_rank <= candidate_rank:
                eng_score_raw = 0.85
                eng_reason = (
                    "Вакансия на английском языке: уровня B1 может быть достаточно; "
                    "сопроводительное письмо будет на английском"
                )
                matched_skills.append(
                    "Английский язык B1 (вакансия на английском; письмо на английском)"
                )
                confirmed_skills.append(
                    "Английский язык B1 (вакансия на английском; письмо на английском)"
                )
            elif required_rank <= candidate_rank:
                eng_score_raw = 1.0
                eng_reason = (
                    f"Английский: требуется {english_required}, у кандидата {CANDIDATE_ENGLISH_LEVEL} — соответствует"
                )
                english_label = (
                    f"Английский язык {CANDIDATE_ENGLISH_LEVEL} (требование {english_required} или ниже)"
                )
                matched_skills.append(english_label)
                confirmed_skills.append(english_label)
            else:
                eng_score_raw = 0.45 if english_required == "B2" else 0.15
                eng_reason = (
                    f"Английский: требуется {english_required}, у кандидата {CANDIDATE_ENGLISH_LEVEL} — пробел"
                )
                english_gap = (
                    f"Английский язык уровня {english_required} (у кандидата {CANDIDATE_ENGLISH_LEVEL})"
                )
                _add_missing(english_gap)
                if english_gap not in learnable_skills:
                    learnable_skills.append(english_gap)
        eng_score = 5.0 * eng_score_raw

        # --- Формат работы -----------------------------------------------------
        if filter_result.format_class == "remote":
            format_raw = 1.0
            format_reason = "Формат: удалённо по России — подходит"
        elif filter_result.format_class == "office_nalchik":
            format_raw = 1.0
            format_reason = "Формат: офис/гибрид в Нальчике — подходит"
        elif filter_result.format_class == "unknown":
            format_raw = 0.5
            format_reason = "Формат: не указан — требуется проверка"
        else:
            format_raw = 0.0
            format_reason = "Формат работы не соответствует разрешённым"
        format_score = 5.0 * format_raw

        # --- Зарплата и условия ------------------------------------------------
        salary = vacancy.salary
        relation = filter_result.salary_relation
        if relation == "below":
            salary_sub = 0.0
        elif relation in ("unknown", "foreign", "non_monthly", "gross_unknown"):
            salary_sub = 0.35
        elif relation == "straddles":
            salary_sub = 0.6
        else:
            min_salary = settings.min_salary
            salary_factor = 0.87 if (salary is not None and salary.gross) else 1.0
            max_net = (
                int(round(salary.max_amount * salary_factor))
                if salary is not None and salary.max_amount is not None
                else None
            )
            if min_salary <= 0 or max_net is None:
                salary_sub = 1.0
            elif max_net >= 1.5 * min_salary:
                salary_sub = 1.0
            elif max_net >= 1.2 * min_salary:
                salary_sub = 0.9
            else:
                salary_sub = 0.8
        conditions_sub = 0.5 + 0.1 * len(filter_result.benefits) - 0.15 * len(filter_result.drawbacks)
        conditions_sub = max(0.1, min(1.0, conditions_sub))
        conditions_score = 23.0 * (0.75 * salary_sub + 0.25 * conditions_sub)

        components = {
            "skills": {
                "score": round(skills_score, 2), "max": 38.0,
                "ratio": round(skills_ratio, 3), "role_factor": role_factor,
                "confirmed_weight": round(earned_weight, 3), "total_weight": round(total_weight, 3),
            },
            "experience": {
                "score": round(exp_score, 2), "max": 14.0, "raw": round(exp_raw, 3),
                "min_years": min_years, "level": level, "dev_role": dev_role, "trainable": trainable,
            },
            "education": {"score": round(edu_score, 2), "max": 5.0, "raw": round(edu_raw, 3)},
            "learnability": {"score": round(learn_score, 2), "max": 10.0, "raw": round(learn_raw, 3)},
            "english": {"score": round(eng_score, 2), "max": 5.0, "raw": round(eng_score_raw, 3), "required": english_required, "evidence": english_evidence},
            "format": {"score": round(format_score, 2), "max": 5.0, "format_class": filter_result.format_class},
            "conditions": {"score": round(conditions_score, 2), "max": 23.0, "salary_subscore": round(salary_sub, 3), "conditions_subscore": round(conditions_sub, 3)},
        }
        score_before_caps = round(
            sum(component["score"] for component in components.values()), 1
        )
        total = score_before_caps
        caps: list[str] = []
        if role_class == "negative" and total > 45.0:
            total = 45.0
            caps.append("роль из неприоритетных направлений (продажи/маркетинг): максимум 45%")
        if level == "senior" and total > 55.0:
            total = 55.0
            caps.append("уровень Senior/руководящий: максимум 55%")
        if role_class == "other":
            if skills_ratio < 0.25 and total > 35.0:
                total = 35.0
                caps.append("должность вне целевых направлений и низкое совпадение навыков: максимум 35%")
            elif total > 55.0:
                total = 55.0
                caps.append("должность вне целевых направлений: максимум 55%")
        skill_pct = int(round(skills_ratio * 100))
        # Потолок по низкому реальному совпадению профессиональных навыков
        # действует независимо от зарплаты, формата и обучаемости.
        if skills_ratio < 0.5:
            cap_value = 45.0 if skills_ratio < 0.35 else 50.0
            if total > cap_value:
                total = cap_value
                caps.append(
                    f"реальное совпадение подтверждённых профессиональных навыков и профильной базы "
                    f"образования {skill_pct}% ниже 50%: максимум {int(cap_value)}% "
                    "(зарплата, формат и условия не компенсируют отсутствие ключевых компетенций)"
                )
        if dev_role and not trainable and total > 40.0:
            total = 40.0
            caps.append(
                "роль программиста/разработчика/ML/AI Engineer без подтверждённого коммерческого опыта "
                "разработки и без обучения/стажировки: максимум 40%"
            )
        if profession.cap is not None and total > profession.cap:
            total = profession.cap
            caps.append(
                f"профессия «{profession.label}»: {profession.cap_reason} — максимум {int(profession.cap)}%"
            )
        total = round(max(0.0, min(100.0, total)), 1)

        # --- Решение -----------------------------------------------------------
        review_reasons = list(filter_result.review_reasons)
        if filter_result.rejections:
            decision = Decision.NOT_SUITABLE.value
        elif total < settings.min_match_score:
            if trainable and profession.relevance == "priority":
                # Работодатель явно обучает/допускает без опыта: не отклоняем
                # автоматически, а отправляем на ручную проверку.
                decision = Decision.NEEDS_REVIEW.value
                review_reasons.append(
                    f"низкое подтверждённое совпадение профессиональных навыков {skill_pct}% "
                    "при готовности работодателя обучать/допуске кандидатов без опыта — "
                    "требуется ручная проверка (не автоматический отказ)"
                )
            else:
                decision = Decision.NOT_SUITABLE.value
        elif review_reasons:
            decision = Decision.NEEDS_REVIEW.value
        else:
            decision = Decision.SUITABLE.value

        # --- Причины оценки ----------------------------------------------------
        reasons: list[str] = []
        for rejection in filter_result.rejections:
            reasons.append(f"Жёсткое ограничение: {rejection}")
        if role_note:
            reasons.append(role_note)
        if profession.relevance == "non_target":
            reasons.append(
                f"Профессиональная релевантность: «{profession.label}» — вне целевых направлений; "
                "подтверждённые опыт и образование кандидата не соответствуют обязанностям этой профессии. "
                "Общие навыки (soft skills) не являются профессиональной квалификацией."
            )
        elif profession.relevance == "qualified_non_priority":
            reasons.append(
                f"Профессиональная релевантность: «{profession.label}» — вне приоритетных направлений; "
                "требуется профильная квалификация и опыт, которых нет в подтверждённых данных кандидата."
            )

        if detected:
            if skills_ratio >= 0.7:
                match_word = "высокое"
            elif skills_ratio >= 0.4:
                match_word = "среднее"
            else:
                match_word = "низкое"
            confirmed_text = _short_list(confirmed_skills, 4) if confirmed_skills else "нет"
            education_text = _short_list(education_skills, 3) if education_skills else "нет"
            reasons.append(
                f"Навыки: реальное совпадение {skill_pct}% ({match_word}) — подтверждено опытом: "
                f"{confirmed_text}; база по образованию: {education_text}"
            )
        else:
            reasons.append("Навыки: явные профессиональные требования в тексте не распознаны")
        if irrelevant_skills:
            reasons.append(
                "Не засчитано как профильный опыт для этой профессии: "
                f"{_short_list(irrelevant_skills, 5)}"
            )
        if soft_skills:
            reasons.append(
                "Общие навыки (soft skills, не входят в оценку профессиональных навыков): "
                f"{_short_list(soft_skills, 6)}"
            )
        if missing_mandatory_skills:
            reasons.append(
                "Обязательные профессиональные требования без подтверждения: "
                f"{_short_list(missing_mandatory_skills, 6)}"
            )
        if optional_requirements:
            reasons.append(
                "Необязательные пожелания (не снижают оценку): "
                f"{_short_list(optional_requirements, 6)}"
            )
        if interest_skills:
            reasons.append(
                "Личные интересы (не считаются подтверждённым опытом): "
                f"{_short_list(interest_skills, 5)} — учтены только в потенциале освоения"
            )
        if missing_skills:
            missing_parts = [f"не подтверждено: {_short_list(missing_skills, 6)}"]
            if learnable_skills:
                missing_parts.append(f"можно освоить: {_short_list(learnable_skills, 5)}")
            if long_term_skills:
                missing_parts.append(
                    f"требуют длительного обучения: {_short_list(long_term_skills, 5)}"
                )
            reasons.append("Недостающие требования: " + "; ".join(missing_parts))
        reasons.append(f"Опыт и уровень: {level_note}; {years_note}")
        reasons.append(f"Образование: {edu_note}")
        reasons.append(eng_reason)
        reasons.append(format_reason)

        if relation == "ok":
            reasons.append(
                "Зарплата: "
                + (
                    filter_result.notes[0]
                    if filter_result.notes
                    else f"{format_salary_text(salary)} — соответствует минимуму {settings.min_salary} {settings.currency}"
                )
            )
        elif relation == "straddles":
            reasons.append(
                f"Зарплата: {filter_result.notes[0] if filter_result.notes else format_salary_text(salary)}"
            )
        elif relation == "gross_unknown":
            reasons.append(
                f"Зарплата: {format_salary_text(salary)} — не указано, до или после вычета налогов, "
                "нельзя достоверно определить сумму на руки; требуется проверка"
            )
        elif relation == "unknown":
            reasons.append("Зарплата: не указана — требуется дополнительная проверка")
        elif relation == "foreign":
            reasons.append(
                f"Зарплата: указана в иностранной валюте ({format_salary_text(salary)}) — сравнение с минимумом невозможно, требуется проверка"
            )
        elif relation == "non_monthly":
            reasons.append(
                f"Зарплата: указана не за месяц ({format_salary_text(salary)}) — требуется проверка"
            )
        elif relation == "below":
            reasons.append(
                f"Зарплата: {format_salary_text(salary)} — ниже минимума {settings.min_salary} {settings.currency} на руки"
            )

        if filter_result.benefits or filter_result.drawbacks:
            conditions_parts: list[str] = []
            if filter_result.benefits:
                conditions_parts.append("плюсы: " + ", ".join(filter_result.benefits))
            if filter_result.drawbacks:
                conditions_parts.append("минусы: " + ", ".join(filter_result.drawbacks))
            reasons.append(
                "Общие преимущества и условия вакансии (не компенсируют отсутствие профессиональных навыков): "
                + "; ".join(conditions_parts)
            )
        reasons.append(f"Потенциал освоения: {learn_note}")

        if review_reasons:
            for review_reason in review_reasons:
                reasons.append(f"Требуется дополнительная проверка: {review_reason}")

        if caps:
            for cap in caps:
                reasons.append(f"Ограничение итоговой оценки: {cap}")

        breakdown = (
            f"Структура оценки: навыки {components['skills']['score']:.1f}/38, "
            f"опыт {components['experience']['score']:.1f}/14, "
            f"образование {components['education']['score']:.1f}/5, "
            f"обучаемость {components['learnability']['score']:.1f}/10, "
            f"английский {components['english']['score']:.1f}/5, "
            f"формат {components['format']['score']:.1f}/5, "
            f"условия {components['conditions']['score']:.1f}/23 → сумма {score_before_caps:g}%"
        )
        if caps:
            breakdown += f"; после ограничений {total:g}%"
        reasons.append(breakdown)

        decision_label = DECISION_LABELS.get(decision, decision)
        reasons.append(
            f"Итог: {total:g}% — {decision_label} (порог {settings.min_match_score}%)"
        )

        details = {
            "components": components,
            "filters": filter_result.to_dict(),
            "detected": detected_details,
            "skills_breakdown": {
                "real_match_percent": round(skills_ratio * 100, 1),
                "confirmed_weight": round(earned_weight, 3),
                "total_weight": round(total_weight, 3),
                "confirmed_skills": confirmed_skills,
                "education_skills": education_skills,
                "interest_skills": interest_skills,
                "missing_skills": missing_skills,
                "learnable_skills": learnable_skills,
                "long_term_skills": long_term_skills,
            },
            "confirmed_skills": confirmed_skills,
            "education_skills": education_skills,
            "interest_skills": interest_skills,
            "missing_skills": missing_skills,
            "learnable_skills": learnable_skills,
            "long_term_skills": long_term_skills,
            "missing_mandatory_skills": missing_mandatory_skills,
            "mandatory_requirements": [
                item["gap_label"] for item in detected_details if item.get("mandatory")
            ],
            "mandatory_skills": [
                item["gap_label"] for item in detected_details if item.get("mandatory")
            ],
            "optional_requirements": optional_requirements,
            "optional_skills": optional_requirements,
            "irrelevant_skills": irrelevant_skills,
            "soft_skills": soft_skills,
            "confirmed_experience": confirmed_skills,
            "vacancy_benefits": filter_result.benefits,
            "vacancy_drawbacks": filter_result.drawbacks,
            "profession": {
                "key": profession.key,
                "label": profession.label,
                "relevance": profession.relevance,
                "cap": profession.cap,
                "allowed_confirmed": sorted(allowed_confirmed),
                "allowed_education": sorted(allowed_education),
            },
            "role": {
                "class": role_class,
                "factor": role_factor,
                "title": vacancy.title,
                "is_dev_role": dev_role,
                "trainable": trainable,
            },
            "experience": {
                "level": level,
                "min_years": min_years,
                "confirmed_commercial_dev_experience": False,
                "dev_role": dev_role,
                "trainable": trainable,
            },
            "english": {
                "required": english_required,
                "candidate": CANDIDATE_ENGLISH_LEVEL,
                "evidence": english_evidence,
                "vacancy_language": vacancy_lang,
            },
            "salary": {
                "relation": relation,
                "min_salary": settings.min_salary,
                "currency": settings.currency,
                "display": format_salary_text(salary),
            },
            "vacancy_language": vacancy_lang,
            "score_before_caps": score_before_caps,
            "score": total,
            "threshold": settings.min_match_score,
            "decision": decision,
            "caps": caps,
            "candidate_facts": {
                "education": CANDIDATE_EDUCATION["display"],
                "english": CANDIDATE_ENGLISH_LEVEL,
                "interests": list(CANDIDATE_INTERESTS),
                "experience_companies": [item["company"] for item in CANDIDATE_EXPERIENCE],
            },
        }

        return Evaluation(
            vacancy_id=vacancy.id,
            score=total,
            decision=decision,
            reasons=reasons,
            matched_skills=matched_skills,
            missing_skills=missing_skills,
            hard_reject_reasons=list(filter_result.rejections),
            requires_review=decision == Decision.NEEDS_REVIEW.value,
            details=details,
            evaluator=self.evaluator_name,
        )


def evaluate_vacancy(vacancy: Vacancy, settings: SettingsSnapshot) -> Evaluation:
    """Удобная функция-обёртка для тестов и вызовов вне класса."""
    return VacancyEvaluator().evaluate(vacancy, settings)
