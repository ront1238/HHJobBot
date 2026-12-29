"""Тесты жёстких фильтров вакансий."""

from database.models import Salary
from engine.filters import (
    apply_hard_filters,
    detect_fraud,
    is_nalchik,
    resolve_work_formats,
)


def _salary(value_from, value_to, currency="RUB", period="MONTH", gross=False):
    return Salary(from_=value_from, to=value_to, currency=currency, gross=gross, period=period)


def test_salary_below_minimum_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(40000, None))
    result = apply_hard_filters(vacancy, snapshot)
    assert not result.passed
    assert result.salary_relation == "below"
    assert any("ниже минимальной" in reason for reason in result.rejections)


def test_salary_range_below_minimum_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(30000, 45000))
    result = apply_hard_filters(vacancy, snapshot)
    assert not result.passed
    assert result.salary_relation == "below"


def test_salary_range_straddling_minimum_passes_with_note(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(46000, 70000))
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed  # диапазон не исключается, а уходит на доп. проверку
    assert result.salary_relation == "straddles"
    assert any("пересекает минимум" in reason for reason in result.review_reasons)
    assert result.requires_review is True
    assert any("диапазон зарплаты пересекает минимум" in note for note in result.notes)


def test_salary_equal_to_minimum_passes(make_vacancy, snapshot):
    result = apply_hard_filters(make_vacancy(salary=_salary(50000, None)), snapshot)
    assert result.passed
    assert result.salary_relation == "ok"


def test_unknown_salary_is_not_excluded_but_needs_review(make_vacancy, snapshot):
    for salary in (None, _salary(None, None)):
        vacancy = make_vacancy(salary=salary)
        result = apply_hard_filters(vacancy, snapshot)
        assert result.passed is True
        assert result.salary_relation == "unknown"
        assert result.requires_review is True
        assert any("зарплата не указана" in reason for reason in result.review_reasons)


def test_foreign_currency_salary_goes_to_review(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(None, 8000, currency="EUR"))
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.salary_relation == "foreign"
    assert result.requires_review is True


def test_currency_mismatch_with_settings_goes_to_review(make_vacancy, snapshot_factory):
    settings = snapshot_factory(currency="USD")
    vacancy = make_vacancy(salary=_salary(60000, 80000, currency="RUB"))
    result = apply_hard_filters(vacancy, settings)
    assert result.passed is True
    assert result.salary_relation == "foreign"


def test_hourly_salary_goes_to_review(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(300, None, period="HOUR"))
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.salary_relation == "non_monthly"
    assert result.requires_review is True


def test_remote_anywhere_in_russia_passes(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=["REMOTE"],
        region="Владивосток",
        area_id="22",
        description="Удалённая работа.",
    )
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.format_class == "remote"
    assert result.review_reasons == []


def test_remote_disabled_in_settings_is_rejected(make_vacancy, snapshot_factory):
    settings = snapshot_factory(remote_enabled=False)
    result = apply_hard_filters(make_vacancy(work_formats=["REMOTE"]), settings)
    assert result.passed is False
    assert any("удалённый формат" in reason for reason in result.rejections)


def test_remote_foreign_country_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(work_formats=["REMOTE"], country_code="KZ", region="Алматы")
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is False
    assert any("не по России" in reason for reason in result.rejections)


def test_office_in_nalchik_is_allowed(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=["ON_SITE"], region="Нальчик", area_id="39", address="Нальчик, Ленина 1"
    )
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.format_class == "office_nalchik"
    assert result.review_reasons == []


def test_hybrid_in_nalchik_is_allowed(make_vacancy, snapshot):
    vacancy = make_vacancy(work_formats=["HYBRID"], region="Нальчик", area_id="39")
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.format_class == "office_nalchik"


def test_office_outside_nalchik_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=["ON_SITE"], region="Москва", area_id="1", address="Москва"
    )
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is False
    assert result.format_class == "office_other"
    assert any("вне Нальчика" in reason for reason in result.rejections)


def test_hybrid_outside_nalchik_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(work_formats=["HYBRID"], region="Санкт-Петербург", area_id="2")
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is False
    assert result.format_class == "office_other"


def test_office_nalchik_disabled_in_settings_rejected(make_vacancy, snapshot_factory):
    settings = snapshot_factory(office_nalchik_enabled=False)
    vacancy = make_vacancy(work_formats=["ON_SITE"], region="Нальчик", area_id="39")
    result = apply_hard_filters(vacancy, settings)
    assert result.passed is False
    assert any("Нальчике отключены" in reason for reason in result.rejections)


def test_nalchik_detection_by_area_or_name(make_vacancy):
    assert is_nalchik(make_vacancy(area_id="39", region="Нальчик")) is True
    assert is_nalchik(make_vacancy(area_id=None, region="Нальчик")) is True
    assert is_nalchik(make_vacancy(area_id="1", region="Москва", address="Москва")) is False


def test_remote_option_wins_when_both_remote_and_office(make_vacancy, snapshot):
    vacancy = make_vacancy(work_formats=["ON_SITE", "REMOTE"], region="Москва", area_id="1")
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.format_class == "remote"


def test_field_work_is_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(work_formats=["FIELD_WORK"])
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is False
    assert result.format_class == "field_work"
    assert any("разъездная" in reason for reason in result.rejections)


def test_unknown_format_goes_to_review(make_vacancy, snapshot):
    vacancy = make_vacancy(
        work_formats=[],
        description="Техническая поддержка пользователей, консультации. Обучение и наставник.",
    )
    result = apply_hard_filters(vacancy, snapshot)
    assert result.work_formats == []
    assert result.passed is True
    assert result.format_class == "unknown"
    assert any("формат работы не указан" in reason for reason in result.review_reasons)


def test_format_inferred_from_text_when_missing_in_page(make_vacancy):
    remote = make_vacancy(work_formats=[], description="Можно работать удалённо из любого региона.")
    assert resolve_work_formats(remote) == ["REMOTE"]
    office = make_vacancy(work_formats=[], description="Работа в офисе компании в Нальчике.")
    assert resolve_work_formats(office) == ["ON_SITE"]
    hybrid = make_vacancy(work_formats=[], description="Гибридный формат работы.")
    assert resolve_work_formats(hybrid) == ["HYBRID"]
    both = make_vacancy(work_formats=[], description="Можно работать в офисе или удалённо.")
    assert "REMOTE" in resolve_work_formats(both)


def test_closed_vacancy_rejected(make_vacancy, snapshot):
    vacancy = make_vacancy(closed_for_applicants=True)
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is False
    assert any("закрыта" in reason for reason in result.rejections)


def test_fraud_markers_are_detected(make_vacancy, snapshot):
    cases = [
        "Оплата за трудоустройство 3000 рублей.",
        "Требуется вступительный взнос за доступ к работе.",
        "Обучение платное, стоимость 15 000 руб.",
        "Нужна предоплата за материалы.",
        "Необходимо оформить депозит.",
        "Требуется купить оборудование за свой счёт.",
        "Работа с денежными переводами через личную карту.",
        "Приём платежей на карту физического лица.",
        "Требуются дропперы для обналичивания.",
    ]
    for text in cases:
        vacancy = make_vacancy(description=text)
        result = apply_hard_filters(vacancy, snapshot)
        assert not result.passed, text
        assert result.fraud_markers, text
        assert any("мошенничества" in reason for reason in result.rejections), text


def test_legitimate_training_is_not_fraud():
    assert detect_fraud("Компания оплачивает обучение и предоставляет наставника.") == []
    assert detect_fraud("Бесплатное обучение, официальное трудоустройство, ДМС.") == []
    assert detect_fraud("Обучение за счёт компании, оборудование выдаём.") == []


def test_conditions_are_collected(make_vacancy, snapshot):
    vacancy = make_vacancy(
        description="Удалённая работа. Обучение и наставник. ДМС. Официальное трудоустройство. Ненормированный график."
    )
    result = apply_hard_filters(vacancy, snapshot)
    assert "обучение" in result.benefits
    assert "ДМС" in result.benefits
    assert "ненормированный рабочий день" in result.drawbacks


# ---------------------------------------------------------------- gross / net
def test_gross_salary_is_converted_to_net_and_passes(make_vacancy, snapshot):
    vacancy = make_vacancy(salary=_salary(60000, 80000, gross=True))
    result = apply_hard_filters(vacancy, snapshot)
    assert result.passed is True
    assert result.salary_relation == "ok"
    assert result.review_reasons == []
    assert "НДФЛ 13%" in result.notes[0]
    assert "52 200" in result.notes[0]
    assert "69 600" in result.notes[0]


def test_gross_to_only_salary_ok_after_ndfl(make_vacancy, snapshot):
    # 72 600 ₽ до вычета налогов ≈ 63 162 ₽ на руки.
    result = apply_hard_filters(make_vacancy(salary=_salary(None, 72600, gross=True)), snapshot)
    assert result.passed is True
    assert result.salary_relation == "ok"
    assert "63 162" in result.notes[0]


def test_gross_range_straddles_after_ndfl_goes_to_review(make_vacancy, snapshot):
    # 55 000–60 000 gross ≈ 47 850–52 200 net: пересекает минимум 50 000.
    result = apply_hard_filters(make_vacancy(salary=_salary(55000, 60000, gross=True)), snapshot)
    assert result.passed is True
    assert result.salary_relation == "straddles"
    assert result.requires_review is True
    assert any("пересекает минимум" in reason for reason in result.review_reasons)


def test_gross_below_after_ndfl_is_rejected(make_vacancy, snapshot):
    # 50 000–55 000 gross ≈ 43 500–47 850 net: максимум ниже 50 000.
    result = apply_hard_filters(make_vacancy(salary=_salary(50000, 55000, gross=True)), snapshot)
    assert result.passed is False
    assert result.salary_relation == "below"
    assert any("ниже минимальной на руки" in reason for reason in result.rejections)


def test_net_salary_minimum_and_range_rules(make_vacancy, snapshot):
    ok = apply_hard_filters(make_vacancy(salary=_salary(50000, 80000, gross=False)), snapshot)
    assert ok.passed and ok.salary_relation == "ok" and ok.review_reasons == []

    straddles = apply_hard_filters(make_vacancy(salary=_salary(45000, 80000, gross=False)), snapshot)
    assert straddles.passed and straddles.salary_relation == "straddles"
    assert straddles.requires_review is True
    assert any("пересекает минимум" in reason for reason in straddles.review_reasons)

    below = apply_hard_filters(make_vacancy(salary=_salary(45000, 49999, gross=False)), snapshot)
    assert below.passed is False and below.salary_relation == "below"


def test_unknown_gross_net_status_requires_review(make_vacancy, snapshot):
    # Неизвестно, до или после вычета налогов: сумму на руки достоверно не определить.
    for value_from, value_to in ((60000, 80000), (50000, 60000), (50000, None)):
        result = apply_hard_filters(make_vacancy(salary=_salary(value_from, value_to, gross=None)), snapshot)
        assert result.passed is True
        assert result.salary_relation == "gross_unknown"
        assert result.requires_review is True
        assert any("до или после вычета налогов" in reason for reason in result.review_reasons)

    # Если даже максимальная сумма меньше минимума, net заведомо ниже — исключаем.
    below = apply_hard_filters(make_vacancy(salary=_salary(30000, 40000, gross=None)), snapshot)
    assert below.passed is False
    assert below.salary_relation == "below"
    assert any("ниже минимальной" in reason for reason in below.rejections)
