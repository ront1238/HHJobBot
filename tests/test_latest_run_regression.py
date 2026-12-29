"""Регрессионные тесты на девять вакансий последнего полного запуска.

Фикстура `fixtures/latest_run_9_vacancies.json` содержит точные данные девяти
вакансий, по которым прошлый запуск подготовил отклики (6 «подходит» +
3 «требуется проверка»). Тесты фиксируют исправленную оценку:
- ресторан/повар/кассир и медицина — нерелевантные профессии (≤25%);
- информационная безопасность — без зачёта модерации/поддержки;
- AmoCRM — низкое реальное совпадение не компенсируется зарплатой и условиями;
- мониторинг — поддержка и образование засчитаны, менеджерский опыт нет;
- поддержка 1С — обучение и обязательный 1С, проверка из-за зарплаты;
- Avito — подходящая поддержка, gross-зарплата пересчитана в net;
- бизнес-ассистент — соответствует опыту менеджера и готовности обучать.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.models import ApplicationStatus, Decision, Salary, Vacancy
from engine.evaluator import classify_profession, evaluate_vacancy

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "latest_run_9_vacancies.json"


def _load_items() -> list[dict]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


ITEMS = _load_items()


def _find(title_part: str) -> dict:
    matches = [item for item in ITEMS if title_part in item["title"]]
    assert matches, f"Вакансия не найдена в фикстуре: {title_part}"
    return matches[0]


def _to_vacancy(item: dict) -> Vacancy:
    salary_data = item["salary"]
    salary = Salary(
        from_=salary_data["from"],
        to=salary_data["to"],
        currency=salary_data["currency"],
        gross=salary_data["gross"],
        period=salary_data["period"],
        text=salary_data["text"],
    )
    return Vacancy(
        hh_id=item["hh_id"],
        title=item["title"],
        url=item["url"],
        employer=item["employer"],
        region=item["region"],
        area_id=item["area_id"],
        country_code=item["country_code"],
        address=item["address"],
        salary=salary,
        description=item["description"],
        key_skills=list(item["key_skills"]),
        work_formats=list(item["work_formats"]),
        work_schedule=item["work_schedule"],
        experience=item["experience"],
        employment=item["employment"],
        details_loaded=True,
    )


def _evaluate(item: dict, snapshot):
    return evaluate_vacancy(_to_vacancy(item), snapshot)


def test_fixture_contains_nine_vacancies_from_last_run():
    assert len(ITEMS) == 9
    old_suitable = [item for item in ITEMS if item["old_decision"] == "suitable"]
    old_review = [item for item in ITEMS if item["old_decision"] == "needs_review"]
    assert len(old_suitable) == 6
    assert len(old_review) == 3


EXPECTED = [
    ("чатах Авито", 72.1, Decision.SUITABLE.value, "tech_support", "priority"),
    ("информационной безопасности", 33.0, Decision.NOT_SUITABLE.value, "infosec", "qualified_non_priority"),
    ("AmoCRM", 45.0, Decision.NOT_SUITABLE.value, "tech_support", "priority"),
    ("поддержки 1С", 72.2, Decision.NEEDS_REVIEW.value, "tech_support", "priority"),
    ("группы мониторинга", 62.1, Decision.NEEDS_REVIEW.value, "it_operations", "priority"),
    ("Бизнес-ассистент", 45.0, Decision.NEEDS_REVIEW.value, "business_assistant", "priority"),
    ("Rostic's (ул. Толстого)", 25.0, Decision.NOT_SUITABLE.value, "food_retail_service", "non_target"),
    ("Rostic's / Повар / Кассир", 25.0, Decision.NOT_SUITABLE.value, "food_retail_service", "non_target"),
    ("Ассистент врача-стоматолога", 25.0, Decision.NOT_SUITABLE.value, "medicine", "non_target"),
]


@pytest.mark.parametrize("title_part, expected_score, expected_decision, profession_key, relevance", EXPECTED)
def test_latest_run_nine_vacancies_new_scores(
    title_part, expected_score, expected_decision, profession_key, relevance, snapshot
):
    evaluation = _evaluate(_find(title_part), snapshot)
    details = evaluation.details
    assert evaluation.score == pytest.approx(expected_score, abs=0.1)
    assert evaluation.decision == expected_decision
    assert details["profession"]["key"] == profession_key
    assert details["profession"]["relevance"] == relevance
    assert set(details["components"]) == {
        "skills", "education", "experience", "learnability", "english", "format", "conditions"
    }
    assert details["components"]["skills"]["max"] == 38.0
    assert sum(component["max"] for component in details["components"].values()) == 100.0
    # Категории навыков всегда присутствуют и не смешиваются.
    for key in (
        "confirmed_skills", "education_skills", "interest_skills",
        "missing_skills", "learnable_skills", "long_term_skills",
    ):
        assert isinstance(details[key], list)
    assert evaluation.evaluator == "rule_based_v4"
    assert "Структура оценки:" in "\n".join(evaluation.reasons)
    assert evaluation.reasons[-1].startswith("Итог:")
    # Разделение сущностей: обязательные/необязательные/обучаемые навыки,
    # подтверждённый опыт и общие преимущества вакансии.
    for key in (
        "mandatory_requirements", "mandatory_skills", "optional_requirements",
        "optional_skills", "learnable_skills", "confirmed_experience",
        "vacancy_benefits", "vacancy_drawbacks", "soft_skills", "missing_mandatory_skills",
    ):
        assert key in details


# ---------------------------------------------------------------------------
# Проблема 1: нерелевантные профессии и общие навыки
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title_part",
    ["Rostic's (ул. Толстого)", "Rostic's / Повар / Кассир", "Ассистент врача-стоматолога"],
)
def test_non_relevant_professions_are_capped_and_education_not_credited(title_part, snapshot):
    item = _find(title_part)
    evaluation = _evaluate(item, snapshot)
    details = evaluation.details

    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert evaluation.score == pytest.approx(25.0)
    assert evaluation.score < 60
    assert details["profession"]["relevance"] == "non_target"
    assert any("максимум 25%" in cap for cap in details["caps"])
    assert any("Профессиональная релевантность" in reason for reason in evaluation.reasons)

    # Ни опыт поддержки/менеджера, ни образование сисадмина не засчитываются.
    assert evaluation.matched_skills == []
    assert details["confirmed_skills"] == []
    assert details["education_skills"] == []
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert "системное администрирование (профильное образование, КБГТК 2025)" not in evaluation.matched_skills

    # Общие навыки общения/ответственности распознаны, но не являются квалификацией.
    assert details["soft_skills"], "ожидались общие навыки (soft skills)"
    assert any("soft skills" in reason.lower() for reason in evaluation.reasons)
    assert not any("техническая поддержка" in skill.lower() for skill in evaluation.matched_skills)
    assert not any("менеджер" in skill.lower() for skill in evaluation.matched_skills)

    # Непрофильное образование не даёт 4.2/5: не более 1.0 из 5 (или 0.5 при
    # явном требовании медицинского/профильного образования).
    assert details["components"]["education"]["raw"] <= 0.2
    assert details["components"]["education"]["score"] <= 1.0
    assert any("не связано с профессией" in reason for reason in evaluation.reasons)
    assert "База по образованию" not in "\n".join(
        line for line in evaluation.reasons if line.startswith("Навыки:")
    )
    # Общие преимущества вакансии выделены отдельно и не компенсируют профессию.
    assert isinstance(details["vacancy_benefits"], list)
    assert evaluation.score == pytest.approx(25.0)


def test_high_salary_does_not_make_irrelevant_vacancy_suitable(snapshot):
    item = json.loads(json.dumps(_find("Rostic's (ул. Толстого)")))
    item["salary"].update({"from": 300000, "to": None, "gross": False, "text": "от 300 000 ₽ на руки"})
    evaluation = _evaluate(item, snapshot)
    assert evaluation.details["salary"]["relation"] == "ok"
    assert evaluation.details["components"]["conditions"]["score"] >= 20.0
    assert evaluation.score == pytest.approx(25.0)
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("максимум 25%" in cap for cap in evaluation.details["caps"])


def test_restaurant_salary_gross_converted_to_net_and_does_not_help(snapshot):
    evaluation = _evaluate(_find("Rostic's (ул. Толстого)"), snapshot)
    details = evaluation.details
    # 72 600 ₽ до вычета налогов ≈ 63 162 ₽ на руки >= 50 000 ₽: зарплатное условие выполнено.
    assert details["filters"]["salary_relation"] == "ok"
    assert details["filters"]["review_reasons"] == []
    salary_reasons = [r for r in evaluation.reasons if r.startswith("Зарплата:")]
    assert any("НДФЛ 13%" in reason and "63 162" in reason for reason in salary_reasons)
    # Даже с зарплатой и форматом "офис в Нальчике" итог ограничен нерелевантностью профессии.
    assert details["components"]["conditions"]["score"] > 15
    assert details["components"]["format"]["score"] == 5.0
    assert evaluation.score == pytest.approx(25.0)
    assert evaluation.decision == Decision.NOT_SUITABLE.value


def test_dentist_assistant_salary_range_straddles_minimum_requires_review(snapshot):
    evaluation = _evaluate(_find("Ассистент врача-стоматолога"), snapshot)
    details = evaluation.details
    assert details["filters"]["salary_relation"] == "straddles"
    assert any("пересекает минимум" in reason for reason in details["filters"]["review_reasons"])
    assert any(
        "Требуется дополнительная проверка: диапазон зарплаты пересекает минимум" in reason
        for reason in evaluation.reasons
    )
    # Диапазон 45 000–80 000 на руки не даёт "подходит": профессия нерелевантна, итог 25%.
    assert evaluation.score == pytest.approx(25.0)
    assert evaluation.decision == Decision.NOT_SUITABLE.value


def test_general_soft_skills_alone_do_not_make_a_vacancy_suitable(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Сотрудник",
        description=(
            "Коммуникабельность, ответственность, стрессоустойчивость, пунктуальность, "
            "умение работать в команде. Удалённо."
        ),
        key_skills=["Коммуникабельность", "Ответственность", "Работа в команде"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    details = evaluation.details
    assert details["profession"]["relevance"] == "non_target"
    assert evaluation.matched_skills == []
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert details["soft_skills"]
    assert evaluation.score <= 30.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value


# ---------------------------------------------------------------------------
# Проблема 2: информационная безопасность, AmoCRM, мониторинг
# ---------------------------------------------------------------------------

def test_infosec_does_not_count_moderation_or_support(snapshot):
    evaluation = _evaluate(_find("информационной безопасности"), snapshot)
    details = evaluation.details
    detected = {item["key"]: item for item in details["detected"]}

    assert details["profession"]["key"] == "infosec"
    assert details["profession"]["relevance"] == "qualified_non_priority"
    assert evaluation.matched_skills == []
    assert details["confirmed_skills"] == []
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.0)
    assert "moderation" not in detected
    assert "helpdesk" not in detected
    assert "модерация Discord-сообществ (Story Protocol, Movement, Blast)" not in evaluation.matched_skills
    assert "техническая поддержка пользователей (L1, Яндекс Доставка)" not in evaluation.matched_skills
    assert "Информационная безопасность (ОРД, КИИ, ФСТЭК)" in evaluation.missing_skills
    for irrelevant in ("системное администрирование", "клиентский сервис", "операционные задачи"):
        assert irrelevant in details["irrelevant_skills"]
    reasons_text = "\n".join(evaluation.reasons)
    assert "вне приоритетных направлений" in reasons_text
    assert "требуется профильная квалификация" in reasons_text
    assert "не связано с профессией" in reasons_text
    assert details["components"]["education"]["raw"] == pytest.approx(0.1)
    assert details["components"]["education"]["score"] == pytest.approx(0.5)
    assert evaluation.score <= 35.0
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    # Зарплата не указана — причина проверки сохраняется, но итог ниже порога.
    assert details["filters"]["salary_relation"] == "unknown"
    assert any("зарплата не указана" in reason for reason in evaluation.reasons)


def test_amocrm_low_real_match_cannot_be_compensated_by_salary_or_conditions(
    snapshot, snapshot_factory
):
    item = _find("AmoCRM")
    evaluation = _evaluate(item, snapshot)
    details = evaluation.details

    assert details["profession"]["key"] == "tech_support"
    assert details["role"]["trainable"] is False
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.317, abs=0.01)
    assert evaluation.score == pytest.approx(45.0)
    assert details["score_before_caps"] > 60  # до ограничения зарплата/условия давали 66.7%
    assert evaluation.decision == Decision.NOT_SUITABLE.value
    assert any("ниже 50%" in cap and "максимум 45%" in cap for cap in details["caps"])
    # Ключевые профессиональные требования не подтверждены.
    for required in (
        "CRM-системы", "Базы данных и SQL", "Тестирование ПО / QA",
        "AI-инструменты", "автоматизация процессов",
    ):
        assert required in evaluation.missing_skills
        assert required in details["missing_mandatory_skills"]
    # API упомянут только как пожелание — не снижает оценку.
    assert "API и интеграции" in details["optional_requirements"]
    assert "API и интеграции" in details["optional_skills"]
    assert "API и интеграции" not in evaluation.missing_skills
    assert "API и интеграции" not in details["mandatory_requirements"]
    # Явное разделение сущностей.
    assert "CRM-системы" in details["mandatory_requirements"]
    assert "CRM-системы" in details["mandatory_skills"]
    assert "CRM-системы" in details["learnable_skills"]
    assert details["confirmed_experience"] == evaluation.matched_skills
    assert details["vacancy_benefits"] == ["обучение", "гибкий график"]
    reasons_text = "\n".join(evaluation.reasons)
    assert "Обязательные профессиональные требования без подтверждения" in reasons_text
    assert "Ограничение итоговой оценки" in reasons_text
    assert "Необязательные пожелания (не снижают оценку)" in reasons_text
    assert "Общие преимущества и условия вакансии (не компенсируют отсутствие профессиональных навыков)" in reasons_text
    assert "плюсы: обучение, гибкий график" in reasons_text
    # Зарплата 80 000 на руки и удалённый формат сами по себе не делают вакансию подходящей.
    assert details["components"]["conditions"]["score"] > details["components"]["skills"]["score"]
    assert details["components"]["format"]["score"] == 5.0

    # Даже при зарплате 200 000 ₽ итог остаётся ограниченным — зарплата не компенсирует пробелы.
    high_salary_item = json.loads(json.dumps(item))
    high_salary_item["salary"].update({"from": 200000, "to": None, "gross": False, "text": "от 200 000 ₽ на руки"})
    high_eval = _evaluate(high_salary_item, snapshot)
    assert high_eval.score == pytest.approx(45.0)
    assert high_eval.decision == Decision.NOT_SUITABLE.value
    assert high_eval.details["components"]["conditions"]["score"] >= evaluation.details["components"]["conditions"]["score"]
    assert high_eval.score == pytest.approx(evaluation.score)

    # Формат "офис в Нальчике" и зарплата 150 000 ₽ тоже не компенсируют отсутствие ключевых компетенций.
    office_item = json.loads(json.dumps(item))
    office_item.update({"region": "Нальчик", "area_id": "39", "address": "Нальчик"})
    office_item["work_formats"] = ["ON_SITE"]
    office_item["salary"].update({"from": 150000, "to": None, "gross": False, "text": "от 150 000 ₽ на руки"})
    office_eval = _evaluate(office_item, snapshot)
    assert office_eval.details["components"]["format"]["score"] == 5.0
    assert office_eval.details["components"]["conditions"]["score"] >= evaluation.details["components"]["conditions"]["score"]
    assert office_eval.score == pytest.approx(45.0)
    assert office_eval.decision == Decision.NOT_SUITABLE.value


def test_monitoring_counts_support_and_education_not_unconfirmed_tools(snapshot):
    evaluation = _evaluate(_find("группы мониторинга"), snapshot)
    details = evaluation.details

    assert details["profession"]["key"] == "it_operations"
    assert details["role"]["trainable"] is False
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.589, abs=0.01)
    assert details["components"]["skills"]["ratio"] < 0.65  # уже не 84%
    # Засчитаны профильное образование и L1-поддержка (опыт поддержки допустим вакансией).
    assert evaluation.matched_skills == ["техническая поддержка пользователей (L1, Яндекс Доставка)"]
    education_text = " ".join(details["education_skills"])
    assert "системное администрирование" in education_text
    assert "сети и сетевое администрирование" in education_text
    assert details["components"]["education"]["raw"] == pytest.approx(0.85)
    # Менеджерский опыт не засчитан.
    assert "опыт работы менеджером (PRO100, 2025–2026)" not in evaluation.matched_skills
    assert "операционные задачи" in details["irrelevant_skills"]
    assert not any("менеджер" in skill.lower() for skill in details["education_skills"])
    assert any("Не засчитано как профильный опыт для этой профессии: операционные задачи" in reason for reason in evaluation.reasons)
    # Неподтверждённые инструменты (Grafana, Zabbix, Jira, Kaiten) не засчитаны как навыки,
    # а вынесены в недостающие/осваиваемые.
    tools_gap = "Системы мониторинга и трекеры (Grafana, Zabbix, Jira, Kaiten)"
    assert tools_gap in evaluation.missing_skills
    assert tools_gap in details["mandatory_requirements"]
    assert tools_gap in details["learnable_skills"]
    assert tools_gap not in evaluation.matched_skills
    assert not any("Grafana" in skill or "Zabbix" in skill for skill in evaluation.matched_skills)
    detected = {item["key"]: item for item in details["detected"]}
    assert detected["monitoring_tools"]["status"] == "missing"
    assert detected["monitoring_tools"]["contributes_to_match"] is False
    # Зарплата не указана → дополнительная проверка, а не автоматическое «подходит».
    assert details["filters"]["salary_relation"] == "unknown"
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert evaluation.score == pytest.approx(62.1, abs=0.1)
    assert any("зарплата не указана" in reason for reason in evaluation.reasons)


# ---------------------------------------------------------------------------
# Проблема 3 и 4: зарплата gross/net, 1С-поддержка, Avito, бизнес-ассистент
# ---------------------------------------------------------------------------

def test_1c_support_is_trainable_but_needs_salary_review(snapshot):
    evaluation = _evaluate(_find("поддержки 1С"), snapshot)
    details = evaluation.details

    assert details["profession"]["key"] == "tech_support"
    assert details["role"]["trainable"] is True  # обучение за счёт компании
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.75)
    assert evaluation.matched_skills == [
        "техническая поддержка пользователей (L1, Яндекс Доставка)",
        "работа с обращениями и клиентами (L1 поддержка, опыт менеджера)",
    ]
    assert evaluation.missing_skills == ["1С"]
    assert details["missing_mandatory_skills"] == ["1С"]
    assert "1С" in details["long_term_skills"]
    # Ложное срабатывание на "ML" в описании компании устранено.
    detected_keys = {item["key"] for item in details["detected"]}
    assert "ml_ai_dev" not in detected_keys
    assert "ML/AI-разработка" not in evaluation.missing_skills
    assert details["filters"]["salary_relation"] == "unknown"
    assert evaluation.decision == Decision.NEEDS_REVIEW.value
    assert evaluation.score == pytest.approx(72.2, abs=0.1)
    reasons_text = "\n".join(evaluation.reasons)
    assert "Обязательные профессиональные требования без подтверждения: 1С" in reasons_text
    assert "Требуется дополнительная проверка: зарплата не указана" in reasons_text

    # Если зарплата подтверждена (80 000 ₽ на руки), вакансия с обучением проходит отбор.
    known_salary_item = json.loads(json.dumps(_find("поддержки 1С")))
    known_salary_item["salary"].update(
        {"from": 80000, "to": None, "currency": "RUB", "gross": False, "period": "MONTH", "text": "от 80 000 ₽ на руки"}
    )
    known_eval = _evaluate(known_salary_item, snapshot)
    assert known_eval.details["filters"]["salary_relation"] == "ok"
    assert known_eval.decision == Decision.SUITABLE.value
    assert known_eval.score >= 60.0
    assert "1С" in known_eval.missing_skills
    assert known_eval.details["role"]["trainable"] is True


def test_avito_support_chat_is_suitable_with_gross_salary(snapshot):
    evaluation = _evaluate(_find("чатах Авито"), snapshot)
    details = evaluation.details

    assert details["profession"]["key"] == "tech_support"
    assert details["role"]["trainable"] is False
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.518, abs=0.01)
    assert evaluation.matched_skills == [
        "техническая поддержка пользователей (L1, Яндекс Доставка)",
        "работа с обращениями и клиентами (L1 поддержка, опыт менеджера)",
    ]
    assert "CRM-системы" in evaluation.missing_skills
    assert "CRM-системы" in details["learnable_skills"]
    assert "автоматизация процессов" in details["interest_skills"]
    assert "автоматизация процессов" in evaluation.missing_skills
    assert not any("автоматизац" in skill.lower() for skill in evaluation.matched_skills)
    # Рекомендация "опыт продаж будет плюсом" в той же строке не скрывает обязательный опыт поддержки.
    assert "client_service" not in details["optional_requirements"]
    assert "клиентский сервис" not in details["optional_requirements"]
    assert details["soft_skills"] == ["деловое общение", "навыки переговоров"]
    # 60 000–80 000 ₽ до вычета налогов ≈ 52 200–69 600 ₽ на руки ≥ 50 000 ₽.
    assert details["filters"]["salary_relation"] == "ok"
    assert details["filters"]["review_reasons"] == []
    salary_reasons = [reason for reason in evaluation.reasons if reason.startswith("Зарплата:")]
    assert any("НДФЛ 13%" in reason and "52 200" in reason and "69 600" in reason for reason in salary_reasons)
    assert evaluation.score == pytest.approx(72.1, abs=0.1)
    assert evaluation.decision == Decision.SUITABLE.value


def test_business_assistant_low_real_match_not_high_due_to_salary_and_remote(snapshot):
    evaluation = _evaluate(_find("Бизнес-ассистент"), snapshot)
    details = evaluation.details

    assert details["profession"]["key"] == "business_assistant"
    assert details["profession"]["relevance"] == "priority"
    assert details["role"]["trainable"] is True  # работодатель готов обучать
    assert details["experience"]["min_years"] == pytest.approx(1.5)  # "от 1,5 лет"
    assert evaluation.matched_skills == ["опыт работы менеджером (PRO100, 2025–2026)"]
    assert details["components"]["skills"]["ratio"] == pytest.approx(0.281, abs=0.005)
    assert "клиентский сервис" in details["irrelevant_skills"]
    assert "CRM-системы" in evaluation.missing_skills
    assert "CRM-системы" in details["learnable_skills"]
    assert "CRM-системы" in details["mandatory_requirements"]
    # Soft skills перечислены отдельно и не завышают профессиональное совпадение.
    assert set(details["soft_skills"]) >= {"деловая переписка", "ответственность", "работа в команде"}
    assert not any("soft" in skill.lower() for skill in evaluation.matched_skills)

    # Образование сисадмина не относится к профессии бизнес-ассистента: 1.0/5, а не 4.2/5.
    assert details["components"]["education"]["raw"] == pytest.approx(0.2)
    assert details["components"]["education"]["score"] == pytest.approx(1.0)
    assert any("не связано с профессией" in reason for reason in evaluation.reasons)

    # Зарплата 100 000 ₽ на руки и удалёнка дают 20.1/23 за условия, но итог
    # ограничен 45% из-за низкого реального совпадения навыков (28%).
    assert details["filters"]["salary_relation"] == "ok"
    assert details["components"]["format"]["score"] == 5.0
    assert details["components"]["conditions"]["score"] == pytest.approx(20.12, abs=0.05)
    assert details["components"]["conditions"]["score"] > 2 * details["components"]["skills"]["score"]
    assert evaluation.score == pytest.approx(45.0)
    assert evaluation.score < 60.0
    assert evaluation.decision == Decision.NEEDS_REVIEW.value  # обучение → ручная проверка, не автоотказ
    assert evaluation.decision != Decision.SUITABLE.value
    assert any(
        "ниже 50%" in cap and "максимум 45%" in cap and "не компенсируют" in cap
        for cap in details["caps"]
    )
    reasons_text = "\n".join(evaluation.reasons)
    assert "Ограничение итоговой оценки" in reasons_text
    assert "условия 20.1/23" in reasons_text
    assert "после ограничений 45%" in reasons_text
    assert any(
        "Требуется дополнительная проверка: низкое подтверждённое совпадение профессиональных навыков 28%" in reason
        and "готовности работодателя обучать" in reason
        and "не автоматический отказ" in reason
        for reason in evaluation.reasons
    )
    # Общие преимущества вакансии — отдельный список, не навыки.
    assert details["vacancy_benefits"] == []
    assert isinstance(details["vacancy_drawbacks"], list)

    # Даже при зарплате 300 000 ₽ и офисе в Нальчике итог не превышает 45% и не становится suitable.
    rich_item = json.loads(json.dumps(_find("Бизнес-ассистент")))
    rich_item.update({"region": "Нальчик", "area_id": "39", "address": "Нальчик"})
    rich_item["work_formats"] = ["ON_SITE"]
    rich_item["salary"].update({"from": 300000, "to": None, "gross": False, "text": "от 300 000 ₽ на руки"})
    rich_eval = _evaluate(rich_item, snapshot)
    assert rich_eval.details["components"]["format"]["score"] == 5.0
    assert rich_eval.details["components"]["conditions"]["score"] >= details["components"]["conditions"]["score"]
    assert rich_eval.score == pytest.approx(45.0)
    assert rich_eval.decision == Decision.NEEDS_REVIEW.value


# ---------------------------------------------------------------------------
# Классификация профессиональных направлений
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title, expected_key, expected_relevance",
    [
        ("Специалист технической поддержки", "tech_support", "priority"),
        ("Helpdesk Specialist", "tech_support", "priority"),
        ("AI Support Specialist", "ai_support", "priority"),
        ("Специалист по работе с AI-инструментами", "ai_support", "priority"),
        ("Junior IT Specialist", "junior_it", "priority"),
        ("Системный администратор", "sysadmin", "priority"),
        ("Сетевой инженер", "sysadmin", "priority"),
        ("Специалист по сопровождению ПО", "software_support", "priority"),
        ("QA Manual Engineer", "qa_manual", "priority"),
        ("Специалист по автоматизации бизнес-процессов", "junior_python_automation", "priority"),
        ("Контент-модератор", "moderation_trust_safety", "priority"),
        ("Специалист группы мониторинга", "it_operations", "priority"),
        ("Бизнес-ассистент (Проджект-менеджер)", "business_assistant", "priority"),
        ("Python разработчик", "dev", "priority"),
        ("Консультант по информационной безопасности", "infosec", "qualified_non_priority"),
        ("Менеджер по продажам", "sales_marketing", "non_target"),
        ("Маркетолог", "sales_marketing", "non_target"),
        ("Сотрудник ресторана Rostic's / Повар / Кассир", "food_retail_service", "non_target"),
        ("Ассистент врача-стоматолога", "medicine", "non_target"),
        ("Стоматолог-терапевт", "medicine", "non_target"),
        ("Инженер-сметчик", "other_non_it", "non_target"),
        ("Тестировщик городских локаций (отметка магазинов)", "other_non_it", "non_target"),
        ("Ведущий инженер по эксплуатации", "other_non_it", "non_target"),
    ],
)
def test_profession_classification(title, expected_key, expected_relevance):
    vacancy = Vacancy(
        hh_id="1", title=title, url="https://hh.ru/vacancy/1", description="", details_loaded=True
    )
    profession = classify_profession(vacancy)
    assert profession.key == expected_key
    assert profession.relevance == expected_relevance


def test_adjacent_automation_vacancy_is_not_excluded_only_by_title(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Оператор цифровых сервисов",
        description=(
            "Техническая поддержка пользователей, обработка обращений, консультации. "
            "Работа удалённо. Обучение и наставник."
        ),
        key_skills=["Техническая поддержка", "Консультирование"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.details["profession"]["key"] == "tech_support"
    assert evaluation.decision == Decision.SUITABLE.value
    assert evaluation.score >= 60
