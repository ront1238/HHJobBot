"""Тесты генерации сопроводительных писем."""

import re

from config.defaults import DEFAULT_COVER_LETTER_TEMPLATE_RU, TEMPLATE_PLACEHOLDERS
from database.models import Salary
from engine.cover_letter import CoverLetterGenerator, generate_cover_letter
from engine.evaluator import evaluate_vacancy

FORBIDDEN_CLICHES = (
    "уважаемые работодатели",
    "очень заинтересован",
    "идеальный кандидат",
    "коммуникабелен",
    "стрессоустойчив",
    "быстро обучаюсь",
    "готов(а)",
    "являюсь экспертом",
)


def test_letter_for_support_vacancy_uses_confirmed_facts_only(make_vacancy, snapshot):
    vacancy = make_vacancy()
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation)
    assert letter.startswith("Здравствуйте!")
    assert "«Специалист технической поддержки»" in letter
    assert "ООО Тест" in letter
    assert "Яндекс Доставке" in letter
    assert "L1" in letter
    assert "Спасибо за рассмотрение отклика." in letter
    assert len(letter) < 1400
    low = letter.lower()
    for cliche in FORBIDDEN_CLICHES:
        assert cliche not in low
    # Не приписываем опыт, которого нет в исходных данных.
    for invented in ("python", "linux", "excel", "1с", "docker", "sql"):
        assert invented not in low


def test_letter_mentions_only_matched_experience(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Системный администратор",
        description=(
            "Системное администрирование, настройка сетей, Linux, SQL. Требуется опыт от 2 лет. Удалённо."
        ),
        key_skills=["Linux", "SQL", "Сетевое администрирование"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation)
    assert "КБГТК, 2025" in letter
    assert "сетевому и системному администрированию" in letter
    assert "Linux" in letter  # упомянут только как недостающее требование
    assert "Яндекс Доставке" not in letter  # этот факт не просили и он не выбран
    assert len(letter) < 1400


def test_letter_for_moderation_vacancy(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Модератор сообществ",
        description="Модерация Discord-сообществ, работа с жалобами и спамом. Удалённо, без опыта.",
        key_skills=["Discord", "Модерация"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation)
    assert "Story Protocol, Movement и Blast" in letter
    assert "модерации Discord-сообществ" in letter


def test_letter_for_english_vacancy_is_in_english(make_vacancy, snapshot):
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
    letter = generate_cover_letter(vacancy, evaluation)
    assert letter.startswith("Hello!")
    assert "Technical Support Specialist" in letter
    assert "Yandex Delivery" in letter
    assert "Thank you for your time." in letter
    assert "Здравствуйте" not in letter
    assert "Спасибо" not in letter
    assert len(letter) < 1200


def test_letter_mentions_learnable_gaps_without_inventing_experience(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Специалист по автоматизации бизнес-процессов",
        description=(
            "Автоматизация бизнес-процессов, Make.com, n8n, интеграции с CRM, Python. Опыт от 1 года. Удалённо."
        ),
        key_skills=["Автоматизация", "CRM", "Python"],
        salary=Salary(from_=80000, to=100000, currency="RUB", gross=False, period="MONTH"),
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation)
    assert "автоматизацией процессов" in letter.lower()
    assert "Часть требований выходит за рамки" in letter
    assert "CRM-системы" in letter
    assert "Программирование" in letter
    assert "опыт" not in letter.lower().split("часть требований")[0]


def test_english_vacancy_gaps_are_in_english(make_vacancy, snapshot):
    vacancy = make_vacancy(
        title="Technical Support Specialist",
        description=(
            "We are looking for a Technical Support Specialist with Linux, SQL and CRM experience. "
            "English B2 is required. Remote work."
        ),
        key_skills=["Linux", "SQL", "CRM"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation)
    assert "outside my confirmed experience" in letter
    assert "Linux" in letter and "databases / SQL" in letter
    assert "English level B2" in letter
    assert "CRM" in letter
    assert "CRM-системы" not in letter


def test_custom_template_is_used(make_vacancy, snapshot):
    vacancy = make_vacancy()
    evaluation = evaluate_vacancy(vacancy, snapshot)
    custom_ru = "== {greeting} ==\n{intro}\n{skills}\n{gaps}\n{closing}"
    letter = generate_cover_letter(vacancy, evaluation, template_ru=custom_ru)
    assert letter.startswith("== Здравствуйте! ==")
    assert "Откликаюсь на вакансию" in letter


def test_invalid_template_falls_back_to_default(make_vacancy, snapshot):
    vacancy = make_vacancy()
    evaluation = evaluate_vacancy(vacancy, snapshot)
    letter = generate_cover_letter(vacancy, evaluation, template_ru="{unknown} broken {")
    assert letter.startswith("Здравствуйте!")
    assert "{unknown}" not in letter


def test_optional_signature(make_vacancy, snapshot):
    vacancy = make_vacancy()
    evaluation = evaluate_vacancy(vacancy, snapshot)
    without = generate_cover_letter(vacancy, evaluation, candidate_name="")
    with_name = generate_cover_letter(vacancy, evaluation, candidate_name="Иван")
    assert "С уважением" not in without
    assert "С уважением, Иван." in with_name


def test_generator_reads_templates_from_settings_service(make_vacancy, snapshot, settings_service):
    settings_service.set_template("ru", "Коротко: {intro} {skills}")
    vacancy = make_vacancy()
    evaluation = evaluate_vacancy(vacancy, settings_service.snapshot())
    letter = CoverLetterGenerator(settings_service).generate(vacancy, evaluation)
    assert letter.startswith("Коротко: Откликаюсь на вакансию")
    assert "Спасибо" not in letter


def test_default_templates_use_only_allowed_placeholders():
    for placeholder in re.findall(r"\{([^{}]+)\}", DEFAULT_COVER_LETTER_TEMPLATE_RU):
        assert placeholder in TEMPLATE_PLACEHOLDERS


def test_no_missing_skills_means_no_gaps_paragraph(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description=(
            "Техническая поддержка пользователей: обработка обращений, консультации. "
            "Удалённо. Обучение."
        ),
        key_skills=["Техническая поддержка"],
    )
    evaluation = evaluate_vacancy(vacancy, snapshot)
    assert evaluation.missing_skills == []
    letter = generate_cover_letter(vacancy, evaluation)
    assert "Часть требований" not in letter
    assert "\n\n\n" not in letter
