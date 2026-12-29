"""Тесты детерминированной оценки соответствия вакансий."""

import pytest

from database.models import Decision, Salary
from engine.evaluator import (
    EVALUATOR_VERSION,
    VacancyEvaluator,
    classify_role,
    detect_english_requirement,
    detect_level,
    evaluate_vacancy,
    extract_min_years,
)
from engine.text import detect_language, normalize_text

PROGRAMMER_AI_DESCRIPTION = """Чем предстоит заниматься

• Внедрять решения на основе ИИ в существующие процессы и программные продукты.
• Автоматизировать учёт, подготовку и обработку отчётности.
• Разрабатывать, дорабатывать и поддерживать программные инструменты для внутренних задач.
• Анализировать процессы, находить возможности для автоматизации и предлагать подходящие технические решения.
• Проверять качество и надёжность внедрённых решений, устранять ошибки и поддерживать их работу.

Что важно

• Опыт работы программистом или разработчиком от 3 лет.
• Практические знания в области ИИ и понимание способов его применения для автоматизации задач.
• Навыки разработки и сопровождения программных решений.
• Умение разбираться в учётных и отчётных процессах и переводить требования в технические задачи.
• Внимательность к качеству данных, надёжности и результату.

Условия

• Полная занятость, график 6/1.
• Рабочий день — 9 часов.
• Работа на месте работодателя.
• Высокий уровень оплаты; конкретные условия обсуждаются по результатам собеседования."""


def _component_sum(evaluation) -> float:
    return round(sum(c["score"] for c in evaluation.details["components"].values()), 1)


def test_default_support_vacancy_is_suitable(make_vacancy, snapshot):
    evaluation = evaluate_vacancy(make_vacancy(), snapshot)
    assert evaluation.decision == Decision.SUITABLE.value
    assert evaluation.score >= 60
    assert evaluation.requires_review is False
    assert evaluation.hard_reject_reasons == []
    assert evaluation.matched_skills
    assert any("техническая поддержка" in skill for skill in evaluation.matched_skills)
    # «Пользователь ПК» — личный интерес/база, а не подтверждённый опыт: попадает в недостающие.
    assert "офисные программы и ПК" in evaluation.missing_skills
    assert not any("интерес" in skill.lower() for skill in evaluation.matched_skills)
    assert evaluation.score == pytest.approx(_component_sum(evaluation), abs=0.11)
    assert evaluation.reasons[-1].startswith("Итог:")
    assert evaluation.evaluator == EVALUATOR_VERSION == "rule_based_v4"


def test_evaluation_is_deterministic(make_vacancy, snapshot):
    vacancy = make_vacancy()
    first = evaluate_vacancy(vacancy, snapshot)
    second = evaluate_vacancy(vacancy, snapshot)
    assert first.score == second.score
    assert first.decision == second.decision
    assert first.reasons == second.reasons
    assert first.matched_skills == second.matched_skills
    assert first.missing_skills == second.missing_skills


def test_hard_filter_cannot_be_compensated_by_high_score(make_vacancy, snapshot):
    vacancy = make_vacancy(
        salary=Salary(from_=40000, to=None, currency="RUB", gross=False, period="MONTH")
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.hard_reject_reasons
    assert any("ниже минимальной" in reason for reason in evaluation.hard_reject_reasons)
    # Навыки при этом могут быть оценены высоко — решает жёсткое ограничение.
    assert evaluation.details["components"]["skills"]["score"] > 25
    assert evaluation.reasons[0].startswith("Жёсткое ограничение")


def test_unknown_salary_leads_to_needs_review(make_vacancy, snapshot):
    evaluation = evaluate_vacancy(make_vacancy(salary=None), snapshot)
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert evaluation.requires_review is True
    assert evaluation.score >= 60
    assert evaluation.hard_reject_reasons == []
    assert any("зарплата не указана" in reason.lower() for reason in evaluation.reasons)


def test_foreign_currency_salary_leads_to_needs_review(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=Salary(from_=None, to=8000, currency="EUR", period="MONTH"))
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert any("иностранной валюте" in reason for reason in evaluation.reasons)


def test_office_outside_nalchik_is_rejected_even_with_high_match(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=["ON_SITE"], region="Москва", area_id="1", address="Москва"
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("вне Нальчика" in reason for reason in evaluation.hard_reject_reasons)


def test_office_in_nalchik_is_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=["ON_SITE"],
        region="Нальчик",
        area_id="39",
        address="Нальчик, проспект Ленина",
        description=(
            "Служба поддержки в Нальчике: консультации пользователей, обработка обращений, "
            "работа с компьютером. Обучение и наставник."
        ),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.SUITABLE.value
    assert any("Нальчике" in reason for reason in evaluation.reasons)


def test_moderator_vacancy_is_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Контент-модератор",
        description=(
            "Модерация пользовательского контента и чатов сообщества, работа с Discord, "
            "обработка жалоб и спама. Можно удалённо, без опыта. Обучение."
        ),
        key_skills=["Модерация", "Discord", "Работа с большим объемом информации"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.SUITABLE.value
    assert evaluation.score >= 70
    assert any("модерация Discord" in skill for skill in evaluation.matched_skills)
    assert "модерация сообществ" not in evaluation.missing_skills


def test_sales_manager_is_low_priority_and_not_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Менеджер по продажам",
        description="Активные продажи и холодные звонки. Работа удалённо, оклад 80000 ₽. Обучение.",
        key_skills=["Продажи", "Холодные звонки"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.score <= 45
    assert evaluation.details["role"]["class"] == "negative"
    assert any("не приоритетное" in reason for reason in evaluation.reasons)


def test_negated_sales_mention_does_not_mark_role_negative(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Специалист поддержки (без продаж)",
        description="Техническая поддержка пользователей, без продаж и холодных звонков. Удалённо.",
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["role"]["class"] == "target"
    assert evaluation.decision == Decision.SUITABLE.value


def test_senior_developer_vacancy_scores_low(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Senior Python разработчик",
        description=(
            "Разработка на Python, Django, SQL, Docker, Kubernetes. Опыт работы от 5 лет. "
            "Удалённо. Зарплата 250 000 ₽."
        ),
        key_skills=["Python", "Django", "SQL", "Docker"],
        salary=Salary(from_=250000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.score < 40
    assert evaluation.details["experience"]["level"] == "senior"
    assert any("Программирование" in skill for skill in evaluation.missing_skills)
    assert any("Senior" in reason for reason in evaluation.reasons)


def test_english_b2_is_a_gap_but_not_a_hard_reject(make_vacancy, snapshot):
    b1 = make_vacancy(description=make_vacancy().description + " Английский язык — B1.")
    b2 = make_vacancy(description=make_vacancy().description + " Английский язык — B2.")
    e1 = evaluate_vacancy(b1, snapshot)
    e2 = evaluate_vacancy(b2, snapshot)
    assert any("Английский язык B1" in skill for skill in e1.matched_skills)
    assert any("Английский язык уровня B2" in skill for skill in e2.missing_skills)
    assert e2.score < e1.score
    assert e2.details["components"]["english"]["raw"] == pytest.approx(0.45)
    assert e2.hard_reject_reasons == []


def test_english_requirement_detection_levels():
    assert detect_english_requirement(normalize_text("Английский язык — B2"), "ru")[0] == "B2"
    assert detect_english_requirement(normalize_text("English: Upper-Intermediate"), "ru")[0] == "B2"
    assert detect_english_requirement(normalize_text("Английский Pre-Intermediate"), "ru")[0] == "A2"
    assert detect_english_requirement(normalize_text("Английский разговорный"), "ru")[0] == "B1"
    assert detect_english_requirement(normalize_text("Свободный английский язык"), "ru")[0] == "C1"
    assert detect_english_requirement(normalize_text("Английский язык"), "ru")[0] == "B1"
    assert detect_english_requirement(normalize_text("Работа с ПК"), "en")[0] == "B1"
    assert detect_english_requirement(normalize_text("Работа с ПК"), "ru") == (None, None)


def test_english_language_vacancy_gets_english_letter_flag(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Technical Support Specialist",
        description=(
            "We are looking for a Technical Support Specialist to help customers via chat and email. "
            "Remote work, no experience required, training provided."
        ),
        key_skills=["Technical Support", "Customer Service"],
        salary=Salary(from_=70000, to=90000, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["vacancy_language"] == "en"
    assert evaluation.details["english"]["evidence"] == "vacancy_language_en"
    assert evaluation.decision == Decision.SUITABLE.value
    assert any("английском" in reason for reason in evaluation.reasons)


def test_higher_education_is_a_partial_gap(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description="Техническая поддержка пользователей. Требуется высшее образование. Удалённо."
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["components"]["education"]["raw"] == pytest.approx(0.35)
    assert any("высшее образование" in reason.lower() for reason in evaluation.reasons)
    assert evaluation.decision == Decision.SUITABLE.value  # мягкий пробел, не жёсткий отказ


def test_education_alternative_higher_or_vocational_is_met(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description="Техническая поддержка. Высшее или среднее профессиональное образование. Удалённо."
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["components"]["education"]["raw"] == pytest.approx(1.0)


def test_experience_extraction_and_levels():
    assert extract_min_years(normalize_text("Опыт работы от 1 года до 3 лет")) == 1
    assert extract_min_years(normalize_text("Опыт работы: 2–4 года")) == 2
    assert extract_min_years(normalize_text("Опыт работы не менее 3 лет")) == 3
    assert extract_min_years(normalize_text("Опыт работы программистом или разработчиком от 3 лет")) == 3
    assert extract_min_years(normalize_text("Без опыта, всему научим")) == 0
    assert extract_min_years(normalize_text("Компания работает более 10 лет на рынке")) is None
    assert extract_min_years(normalize_text("Опыт работы приветствуется")) is None
    assert detect_level("Ведущий специалист поддержки") == "senior"
    assert detect_level("Senior Python разработчик") == "senior"
    assert detect_level("Начинающий специалист IT") == "junior"
    assert detect_level("Помощник системного администратора") == "junior"
    assert detect_level("Специалист поддержки") == "unknown"


def test_experience_requirement_lowers_score(make_vacancy, snapshot):
    base = make_vacancy(description="Техническая поддержка пользователей. Удалённо. Обучение.")
    with_years = make_vacancy(
        description="Техническая поддержка пользователей. Опыт работы от 3 лет. Удалённо. Обучение."
    )
    e_base = evaluate_vacancy(base, snapshot)
    e_years = evaluate_vacancy(with_years, snapshot)
    assert e_years.score < e_base.score
    assert e_years.details["experience"]["min_years"] == 3
    assert any("от 3 лет" in reason for reason in e_years.reasons)


def test_automation_interest_alone_is_not_confirmed_experience(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Специалист по автоматизации бизнес-процессов",
        description=(
            "Автоматизация бизнес-процессов с помощью Make.com и n8n, интеграции с CRM. "
            "Опыт от 1 года. Удалённо. Обучение."
        ),
        key_skills=["Автоматизация", "CRM", "Make.com"],
        salary=Salary(from_=80000, to=100000, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert "автоматизация процессов" in details["interest_skills"]
    assert "автоматизация процессов" in evaluation.missing_skills
    assert "CRM-системы" in evaluation.missing_skills
    assert "CRM-системы" in details["learnable_skills"]
    assert not any("автоматизац" in skill.lower() for skill in evaluation.matched_skills)
    assert not any("интерес" in skill.lower() for skill in evaluation.matched_skills)
    # Интерес и обучение не заменяют подтверждённый опыт: вакансия не «подходит» автоматически.
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.hard_reject_reasons == []


def test_flexible_rule_real_match_60_70_with_learnable_gap_is_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description=(
            "Техническая поддержка пользователей: обработка обращений, консультации по телефону и в чатах. "
            "Нужен уверенный пользователь ПК. Опыт работы с CRM. Работа удалённо. Обучение и наставник."
        ),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    ratio = evaluation.details["components"]["skills"]["ratio"]
    assert 0.60 <= ratio <= 0.70  # реальное совпадение ~63%: поддержка + клиентский сервис
    assert evaluation.decision == Decision.SUITABLE.value
    assert evaluation.score >= 60
    assert "CRM-системы" in evaluation.missing_skills
    assert "CRM-системы" in evaluation.details["learnable_skills"]
    assert any("реальное совпадение" in reason for reason in evaluation.reasons)


def test_ai_tools_vacancy_without_experience_is_not_confirmed(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Специалист по работе с AI-инструментами",
        description=(
            "Работа с AI-инструментами и нейросетями, промпт-инжиниринг, ChatGPT. "
            "Можно удалённо, без опыта, обучение."
        ),
        key_skills=["AI", "ChatGPT", "Промпты"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert "AI-инструменты" in evaluation.missing_skills
    assert "AI-инструменты" in details["interest_skills"]
    assert "AI-инструменты" in details["learnable_skills"]
    assert evaluation.details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert not any("AI" in skill for skill in evaluation.matched_skills)
    assert evaluation.hard_reject_reasons == []
    assert any("Личные интересы" in reason for reason in evaluation.reasons)


def test_fraud_is_hard_reject(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description="Техническая поддержка. Оплата за трудоустройство 3000 ₽. Удалённо."
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("мошенничества" in reason for reason in evaluation.hard_reject_reasons)


def test_non_target_role_is_not_auto_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Проектный бизнес-аналитик 1С",
        description=(
            "Техническая поддержка пользователей, автоматизация бизнес-процессов, 1С. "
            "Работа удалённо. Зарплата 190 000 ₽."
        ),
        key_skills=["1С", "Автоматизация", "Поддержка"],
        salary=Salary(from_=190000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["role"]["class"] == "other"
    assert evaluation.score <= 55.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("вне целевых направлений" in cap for cap in evaluation.details["caps"])


def test_below_threshold_is_not_suitable_even_without_hard_reject(make_vacancy, snapshot_factory):
    settings = snapshot_factory(min_match_score=95)
    # Не обучаемая вакансия: при пороге выше итога — not_suitable (без hard reject).
    vacancy = make_vacancy(
        description=(
            "Техническая поддержка пользователей: обработка обращений, консультации. Удалённо."
        ),
        key_skills=["Техническая поддержка", "Консультирование"],
    )
    evaluation = evaluate_vacancy(vacancy, settings)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.requires_review is False
    assert any("порог 95%" in reason for reason in evaluation.reasons)


def test_role_classification():
    assert classify_role("Специалист технической поддержки")[0] == "target"
    assert classify_role("Помощник системного администратора")[0] == "target"
    assert classify_role("Специалист по продажам")[0] == "negative"
    assert classify_role("Маркетолог")[0] == "negative"
    assert classify_role("Специалист")[0] == "generic"
    assert classify_role("Машинист печатно-высекательного агрегата")[0] == "other"
    assert classify_role("Программист со знаниями ИИ")[0] == "dev"
    assert classify_role("Python разработчик")[0] == "dev"
    assert classify_role("ML/AI Engineer")[0] == "dev"
    assert classify_role("Junior разработчик чат-ботов (обучение)")[0] == "dev"
    assert classify_role("Technical Support Specialist")[0] == "target"
    assert classify_role("Support Engineer")[0] == "target"


def test_language_detection():
    assert detect_language("Техническая поддержка пользователей") == "ru"
    assert detect_language("Technical Support Specialist. Remote work.") == "en"
    assert detect_language("QA Automation Engineer (Python) на русском проекте") == "ru"
    assert detect_language("") == "ru"


def test_matched_and_missing_skills_are_stored_separately(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description=(
            "Техническая поддержка пользователей, работа с Linux и SQL, английский язык B2. Удалённо."
        ),
        key_skills=["Техническая поддержка", "Linux", "SQL"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert any("техническая поддержка" in skill.lower() for skill in evaluation.matched_skills)
    assert "Linux" in evaluation.missing_skills
    assert "Базы данных и SQL" in evaluation.missing_skills
    assert any("B2" in skill for skill in evaluation.missing_skills)
    details = evaluation.details
    assert details["components"]["skills"]["max"] == 38.0
    assert sum(c["max"] for c in details["components"].values()) == 100.0
    assert VacancyEvaluator.evaluator_name == EVALUATOR_VERSION == "rule_based_v4"
    # Подтверждённые навыки, интересы и осваиваемые навыки разделены.
    assert details["confirmed_skills"]
    assert "Linux" in details["missing_skills"]
    assert "Программирование (Python/JS и др.)" not in evaluation.matched_skills


def test_programmer_with_ai_knowledge_is_not_overrated(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Программист со знаниями ИИ",
        description=PROGRAMMER_AI_DESCRIPTION,
        employer="Архитектурно-строительная компания",
        region="Нальчик",
        area_id="39",
        country_code="RU",
        address="Нальчик",
        work_formats=["ON_SITE"],
        key_skills=[],
        salary=Salary(from_=180000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details

    # 1. Итог не может быть высоким при отсутствии подтверждённого совпадения.
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.requires_review is False
    assert evaluation.score == pytest.approx(38.0, abs=0.1)
    assert evaluation.score < 60
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert details["score_before_caps"] == pytest.approx(evaluation.score)
    # Образование сисадмина не относится к разработке и не даёт 4.2/5.
    assert details["components"]["education"]["raw"] == pytest.approx(0.2)
    assert details["components"]["education"]["score"] == pytest.approx(1.0)

    # 2. Интересы к AI/автоматизации не считаются подтверждённым опытом;
    # менеджерский опыт тоже не засчитан как профильный для разработчика.
    assert details["confirmed_skills"] == []
    assert evaluation.matched_skills == []
    assert details["interest_skills"] == ["AI-инструменты", "автоматизация процессов"]
    assert "операционные задачи" in details["irrelevant_skills"]

    # 3. Требование программиста/разработчика распознано, опыт «от 3 лет» извлечён.
    assert details["role"]["class"] == "dev"
    assert details["role"]["is_dev_role"] is True
    assert details["role"]["trainable"] is False
    assert details["experience"]["min_years"] == 3
    assert details["experience"]["confirmed_commercial_dev_experience"] is False
    for expected in (
        "AI-инструменты",
        "автоматизация процессов",
        "Программирование (Python/JS и др.)",
    ):
        assert expected in evaluation.missing_skills
    assert "Программирование (Python/JS и др.)" in details["long_term_skills"]
    assert "AI-инструменты" in details["learnable_skills"]
    assert "автоматизация процессов" in details["learnable_skills"]

    # 4. В объяснении есть конкретные причины и структура оценки.
    reasons_text = "\n".join(evaluation.reasons)
    assert "реальное совпадение 0%" in reasons_text
    assert "Личные интересы (не считаются подтверждённым опытом)" in reasons_text
    assert "коммерческого опыта разработки нет" in reasons_text
    assert "не связано с профессией" in reasons_text
    assert "Структура оценки:" in reasons_text
    assert "навыки 0.0/38" in reasons_text
    assert "образование 1.0/5" in reasons_text
    assert evaluation.reasons[-1].startswith("Итог: 38% — не подходит")
    # Детализация компонент присутствует и в JSON оценки.
    assert set(details["components"]) == {
        "skills", "experience", "education", "learnability", "english", "format", "conditions"
    }


def test_programmer_without_training_with_adjacent_support_is_still_capped(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Python разработчик",
        description=(
            "Разработка на Python, Django. Дополнительно поддержка пользователей по телефону. "
            "Опыт работы от 2 лет. Удалённо."
        ),
        key_skills=["Python", "Django", "Поддержка пользователей"],
        salary=Salary(from_=150000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["role"]["class"] == "dev"
    assert evaluation.details["role"]["trainable"] is False
    assert evaluation.details["experience"]["min_years"] == 2
    assert evaluation.score <= 40.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    reasons_text = "\n".join(evaluation.reasons)
    assert "коммерческого опыта разработки нет" in reasons_text
    assert "Структура оценки:" in reasons_text
    assert "Программирование (Python/JS и др.)" in evaluation.missing_skills


def test_ml_ai_engineer_requires_confirmed_experience(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="ML/AI Engineer",
        description=(
            "Разработка моделей машинного обучения, Python, ML, MLOps. "
            "Опыт работы от 2 лет. Можно удалённо."
        ),
        key_skills=["Python", "ML", "MLOps"],
        salary=Salary(from_=200000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["role"]["class"] == "dev"
    assert details["experience"]["min_years"] == 2
    assert details["experience"]["confirmed_commercial_dev_experience"] is False
    assert any("ML/AI-разработка" in skill for skill in evaluation.missing_skills)
    assert "Программирование (Python/JS и др.)" in evaluation.missing_skills
    assert "ML/AI-разработка" in details["long_term_skills"]
    assert evaluation.score <= 40.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("коммерческого опыта разработки нет" in reason for reason in evaluation.reasons)


def test_junior_dev_with_training_and_support_overlap_is_not_discarded(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Junior разработчик чат-ботов (обучение)",
        description=(
            "Разработка чат-ботов на Python, техническая поддержка и консультирование пользователей. "
            "Без опыта. Обучение и наставник. Удалённо."
        ),
        key_skills=["Python", "Поддержка пользователей", "Чат-боты"],
        salary=Salary(from_=60000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["role"]["class"] == "dev"
    assert details["role"]["trainable"] is True
    assert evaluation.hard_reject_reasons == []
    assert not any("максимум 40%" in cap for cap in details["caps"])
    # Реальное совпадение даёт подтверждённая поддержка/консультирование, а не интерес к ботам.
    assert 0.40 < details["components"]["skills"]["ratio"] < 0.60
    assert any("техническая поддержка" in skill.lower() for skill in evaluation.matched_skills)
    assert "автоматизация процессов" in details["interest_skills"]
    assert not any("автоматизац" in skill.lower() for skill in evaluation.matched_skills)
    assert "Программирование (Python/JS и др.)" in evaluation.missing_skills
    # Низкое реальное совпадение ограничивает итог (≤50%), но из-за обучения
    # вакансия не отклоняется автоматически, а уходит на ручную проверку.
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert evaluation.requires_review is True
    assert evaluation.score <= 50.0
    assert any("ниже 50%" in cap and "максимум 50%" in cap for cap in details["caps"])
    assert any("готовности работодателя обучать" in reason for reason in evaluation.reasons)
    assert any("не автоматический отказ" in reason for reason in evaluation.reasons)


def test_junior_python_dev_without_overlap_is_evaluated_not_hard_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Junior Python разработчик",
        description="Python, Django. Без опыта, обучение и наставник. Удалённо.",
        key_skills=["Python", "Django"],
        salary=Salary(from_=60000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["role"]["class"] == "dev"
    assert details["role"]["trainable"] is True
    assert evaluation.hard_reject_reasons == []
    assert not any("максимум 40%" in cap for cap in details["caps"])
    assert "Программирование (Python/JS и др.)" in evaluation.missing_skills
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    # Нет подтверждённого совпадения, но работодатель обучает: не not_suitable,
    # а ручная проверка (автоматически не отклоняем).
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert evaluation.requires_review is True
    assert evaluation.score > 35.0
    assert evaluation.score < 60.0
    assert any("готовности работодателя обучать" in reason for reason in evaluation.reasons)
    assert any("Junior/обучение/стажировку" in reason for reason in evaluation.reasons)


def test_non_trainable_role_with_low_real_match_is_capped(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Специалист по сопровождению",
        description=(
            "Сопровождение внутренних систем, системное администрирование, Linux, SQL, Docker. "
            "Опыт работы от 2 лет. Удалённо. ДМС, официальное оформление, компенсации, гибкий график."
        ),
        key_skills=["Linux", "SQL", "Docker", "Системное администрирование"],
        salary=Salary(from_=120000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["role"]["trainable"] is False
    assert evaluation.details["components"]["skills"]["ratio"] < 0.5
    assert evaluation.score <= 55.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("ниже 50%" in cap for cap in evaluation.details["caps"])


def test_optional_requirements_do_not_reduce_score(make_vacancy, snapshot):
    base_description = (
        "Техническая поддержка пользователей: обработка обращений, консультации. "
        "Удалённо. Обучение и наставник."
    )
    base = make_vacancy(
        description=base_description,
        key_skills=["Техническая поддержка", "Консультирование"],
    )
    with_optional = make_vacancy(
        description=(
            base_description
            + "\n\nБудет преимуществом:\n• Docker\n• Kubernetes\n• Python\n• Опыт работы с CRM"
        ),
        key_skills=["Техническая поддержка", "Консультирование"],
    )
    e_base = evaluate_vacancy(base, snapshot)
    e_optional = evaluate_vacancy(with_optional, snapshot)
    details = e_optional.details
    # Необязательные пожелания не входят в обязательные требования и не снижают оценку.
    assert e_optional.score == pytest.approx(e_base.score, abs=0.01)
    assert e_optional.decision == Decision.SUITABLE.value
    for optional in ("Docker", "Kubernetes", "Программирование (Python/JS и др.)", "CRM-системы"):
        assert optional in details["optional_requirements"]
        assert optional not in e_optional.missing_skills
    assert details["components"]["skills"]["ratio"] == pytest.approx(
        e_base.details["components"]["skills"]["ratio"]
    )


def test_inline_optional_sentence_does_not_hide_mandatory_requirement(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description=(
            "Техническая поддержка пользователей. У вас есть опыт поддержки клиентов в чатах. "
            "Опыт входящих продаж будет плюсом. Удалённо. Обучение и наставник."
        ),
        key_skills=["Техническая поддержка"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    detected = {item["key"]: item for item in details["detected"]}
    assert detected["helpdesk"]["status"] == "confirmed"
    assert detected["client_service"]["status"] == "confirmed"
    assert detected["client_service"]["mandatory"] is True
    assert "клиентский сервис" not in details["optional_requirements"]
    assert any("обращениями и клиентами" in skill for skill in evaluation.matched_skills)


def test_soft_skills_are_separate_from_professional_skills(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Сотрудник",
        description=(
            "Коммуникабельность, грамотная речь, ответственность, стрессоустойчивость, "
            "пунктуальность, умение работать в команде. Удалённо."
        ),
        key_skills=["Коммуникабельность", "Ответственность"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["profession"]["relevance"] == "non_target"
    assert details["soft_skills"]
    assert any("soft skills" in reason.lower() for reason in evaluation.reasons)
    assert evaluation.matched_skills == []
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert evaluation.score <= 30.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value


def test_low_real_match_for_non_trainable_role_capped_at_45_or_50(make_vacancy, snapshot):
    # Реальное совпадение < 35% (только база по образованию) и вакансия без обучения.
    vacancy = make_vacancy(
        title="Специалист по сопровождению",
        description=(
            "Сопровождение внутренних систем, системное администрирование, Linux, SQL, Docker. "
            "Опыт работы от 2 лет. Удалённо. ДМС, официальное оформление, компенсации, гибкий график."
        ),
        key_skills=["Linux", "SQL", "Docker", "Системное администрирование"],
        salary=Salary(from_=120000, to=None, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["components"]["skills"]["ratio"] < 0.35
    assert evaluation.score <= 45.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("ниже 50%" in cap and "максимум 45%" in cap for cap in evaluation.details["caps"])


def test_confirmed_education_and_interest_categories_are_separate(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Системный администратор",
        description=(
            "Системное администрирование, настройка сетей, работа с AI-инструментами, "
            "CRM и Linux. Удалённо."
        ),
        key_skills=["Сетевое администрирование", "AI", "Linux"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert any("системное администрирование" in skill.lower() for skill in details["education_skills"])
    assert details["interest_skills"] == ["AI-инструменты"]
    assert "Linux" in details["missing_skills"]
    assert "AI-инструменты" in details["missing_skills"]
    assert "Linux" in details["learnable_skills"]
    assert "Linux" not in details["long_term_skills"]
    # База по образованию не попадает в подтверждённые опытом навыки и интересы.
    assert not any("образованию" in skill for skill in evaluation.matched_skills)
    assert not any("AI" in skill for skill in evaluation.matched_skills)
