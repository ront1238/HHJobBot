"""Тесты сервиса настроек и валидации."""

import pytest

from config.defaults import (
    ALLOWED_CURRENCIES,
    DEFAULT_COVER_LETTER_TEMPLATE_EN,
    DEFAULT_COVER_LETTER_TEMPLATE_RU,
)
from engine.settings_service import SettingsError


def test_default_snapshot(settings_service):
    snap = settings_service.snapshot()
    assert snap.min_salary == 50000
    assert snap.currency == "RUB"
    assert snap.search_interval_minutes == 30
    assert snap.daily_application_limit == 15
    assert snap.max_sends_per_cycle == 5
    assert snap.min_match_score == 60
    assert snap.automation_mode == "test"
    assert snap.live_mode_confirmed is False
    assert snap.is_live_active is False
    assert snap.search_paused is False
    assert snap.remote_enabled is True
    assert snap.office_nalchik_enabled is True
    assert snap.max_details_per_cycle == 25
    assert snap.request_delay_seconds == 1.0
    assert snap.detail_retry_limit == 3
    assert snap.template_ru == DEFAULT_COVER_LETTER_TEMPLATE_RU
    assert snap.template_en == DEFAULT_COVER_LETTER_TEMPLATE_EN


@pytest.mark.parametrize(
    "method, value, attr, expected",
    [
        ("set_min_salary", "65 000", "min_salary", 65000),
        ("set_min_salary", 70000, "min_salary", 70000),
        ("set_interval", "45", "search_interval_minutes", 45),
        ("set_daily_limit", "20", "daily_application_limit", 20),
        ("set_max_sends_per_cycle", "3", "max_sends_per_cycle", 3),
        ("set_min_score", "70", "min_match_score", 70),
        ("set_max_details_per_cycle", "10", "max_details_per_cycle", 10),
        ("set_request_delay", "1,5", "request_delay_seconds", 1.5),
    ],
)
def test_setters_accept_valid_values(settings_service, method, value, attr, expected):
    snap = getattr(settings_service, method)(value)
    assert getattr(snap, attr) == expected
    assert getattr(settings_service.snapshot(), attr) == expected
    logs = settings_service.repo.list_logs(limit=10)
    assert any(log.event == "settings_changed" for log in logs)


@pytest.mark.parametrize(
    "method, value",
    [
        ("set_min_salary", "abc"),
        ("set_min_salary", ""),
        ("set_min_salary", -1),
        ("set_min_salary", 999999999),
        ("set_interval", "1"),
        ("set_interval", "2000"),
        ("set_interval", "30.5"),
        ("set_daily_limit", "0"),
        ("set_daily_limit", "101"),
        ("set_max_sends_per_cycle", "0"),
        ("set_max_sends_per_cycle", "51"),
        ("set_min_score", "-1"),
        ("set_min_score", "101"),
        ("set_max_details_per_cycle", "0"),
        ("set_max_details_per_cycle", "500"),
        ("set_request_delay", "abc"),
        ("set_request_delay", "-1"),
        ("set_request_delay", "100"),
    ],
)
def test_setters_reject_invalid_values(settings_service, method, value):
    with pytest.raises(SettingsError):
        getattr(settings_service, method)(value)


def test_currency_validation(settings_service):
    snap = settings_service.set_currency("usd")
    assert snap.currency == "USD"
    with pytest.raises(SettingsError):
        settings_service.set_currency("XYZ")
    for code in ALLOWED_CURRENCIES:
        assert settings_service.set_currency(code).currency == code


def test_invalid_db_values_fall_back_to_defaults(settings_service, repo):
    repo.set_setting("currency", "BAD")
    repo.set_setting("automation_mode", "weird")
    repo.set_setting("min_salary", "not-a-number")
    snap = settings_service.snapshot()
    assert snap.currency == "RUB"
    assert snap.automation_mode == "test"
    assert snap.min_salary == 50000


def test_format_toggles_and_pause_resume(settings_service):
    assert settings_service.set_remote_enabled(False).remote_enabled is False
    assert settings_service.set_office_nalchik_enabled(False).office_nalchik_enabled is False
    paused = settings_service.pause_search()
    assert paused.search_paused is True
    resumed = settings_service.resume_search()
    assert resumed.search_paused is False
    events = [log.event for log in settings_service.repo.list_logs(limit=20)]
    assert events.count("settings_changed") >= 4


def test_resume_id_and_candidate_name_validation(settings_service):
    assert settings_service.set_resume_id("abc123_DEF-456").hh_resume_id == "abc123_DEF-456"
    assert settings_service.set_resume_id("").hh_resume_id == ""
    with pytest.raises(SettingsError):
        settings_service.set_resume_id("плохой id!")
    assert settings_service.set_candidate_name("  Иван   Иванов ").candidate_name == "Иван Иванов"


def test_enable_live_mode_requires_confirmation_oauth_and_resume(settings_service):
    with pytest.raises(SettingsError) as exc:
        settings_service.enable_live_mode(confirmed=False, oauth_ready=True, resume_id="r1")
    assert "подтвержд" in str(exc.value).lower()

    with pytest.raises(SettingsError):
        settings_service.enable_live_mode(confirmed=True, oauth_ready=False, resume_id="r1")

    with pytest.raises(SettingsError):
        settings_service.enable_live_mode(confirmed=True, oauth_ready=True, resume_id="")

    assert settings_service.snapshot().is_live_active is False

    snap = settings_service.enable_live_mode(confirmed=True, oauth_ready=True, resume_id="resume-123")
    assert snap.automation_mode == "live"
    assert snap.live_mode_confirmed is True
    assert snap.is_live_active is True
    assert snap.hh_resume_id == "resume-123"
    logs = settings_service.repo.list_logs(limit=5)
    assert any(log.event == "settings_changed" and log.level == "WARNING" for log in logs)

    test_snap = settings_service.set_test_mode()
    assert test_snap.automation_mode == "test"
    assert test_snap.live_mode_confirmed is False
    assert test_snap.is_live_active is False


def test_live_mode_flag_without_confirmation_is_not_active(settings_service, repo):
    repo.set_setting("automation_mode", "live")
    snap = settings_service.snapshot()
    assert snap.automation_mode == "live"
    assert snap.live_mode_confirmed is False
    assert snap.is_live_active is False


def test_live_mode_can_use_saved_resume_id(settings_service):
    settings_service.set_resume_id("saved-resume-1")
    snap = settings_service.enable_live_mode(confirmed=True, oauth_ready=True)
    assert snap.hh_resume_id == "saved-resume-1"
    assert snap.is_live_active is True


def test_template_validation(settings_service):
    valid = "Здравствуйте!\n{intro}\n{skills}\n{gaps}\n{closing}"
    assert settings_service.set_template("ru", valid).template_ru == valid

    for bad in (
        "",
        "   ",
        "Текст без плейсхолдеров",
        "{unknown} {skills}",
        "{skills} и {незакрытая",
        "{skills}}",
        "a" * 4000,
    ):
        with pytest.raises(SettingsError):
            settings_service.validate_template(bad)


def test_template_set_and_reset(settings_service):
    settings_service.set_template("en", "Hello! {intro} {skills}")
    assert settings_service.get_template("en") == "Hello! {intro} {skills}"
    assert settings_service.get_template("ru") == DEFAULT_COVER_LETTER_TEMPLATE_RU
    snap = settings_service.reset_template("en")
    assert snap.template_en == DEFAULT_COVER_LETTER_TEMPLATE_EN
    logs = settings_service.repo.list_logs(limit=10)
    template_logs = [log for log in logs if log.event == "settings_changed" and log.details.get("key") == "cover_letter_template_en"]
    assert template_logs
    assert "Hello!" not in template_logs[0].message  # текст письма не попадает в лог
