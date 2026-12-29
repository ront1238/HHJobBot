"""Общие фикстуры тестов. Сеть и Telegram в тестах не используются."""

from __future__ import annotations

import dataclasses
from typing import Callable

import pytest

from config.defaults import DEFAULT_SETTINGS
from database.db import Database
from database.models import Salary, Vacancy
from database.repository import Repository
from engine.settings_service import SettingsService, SettingsSnapshot

FIXED_NOW = "2026-12-24T10:00:00+03:00"


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    database.initialize()
    return database


@pytest.fixture
def make_repo(db):
    def _make(clock: Callable[[], str] | None = None) -> Repository:
        repository = Repository(db, clock=clock or (lambda: FIXED_NOW))
        repository.ensure_default_settings(DEFAULT_SETTINGS)
        repository.seed_search_queries()
        return repository

    return _make


@pytest.fixture
def repo(make_repo):
    return make_repo()


@pytest.fixture
def settings_service(repo) -> SettingsService:
    return SettingsService(repo)


@pytest.fixture
def snapshot(settings_service) -> SettingsSnapshot:
    return settings_service.snapshot()


@pytest.fixture
def snapshot_factory(snapshot):
    def _make(**overrides) -> SettingsSnapshot:
        return dataclasses.replace(snapshot, **overrides)

    return _make


@pytest.fixture
def make_vacancy():
    def _make(**overrides) -> Vacancy:
        defaults = dict(
            hh_id="100000001",
            title="Специалист технической поддержки",
            url="https://hh.ru/vacancy/100000001",
            source="hh_rss",
            employer="ООО Тест",
            region="Москва",
            area_id="1",
            country_code="RU",
            address="Москва",
            salary=Salary(from_=60000, to=80000, currency="RUB", gross=False, period="MONTH", text="от 60 000 до 80 000 ₽"),
            description=(
                "Техническая поддержка пользователей: обработка обращений, консультации по телефону и в чатах. "
                "Нужен уверенный пользователь ПК. Работа удалённо. Обучение и наставник. Официальное трудоустройство."
            ),
            description_html="",
            published_at="2026-12-24T09:00:00+03:00",
            work_formats=["REMOTE"],
            work_schedule="remote",
            experience="noExperience",
            employment="FULL",
            key_skills=["Техническая поддержка", "Грамотная речь", "Пользователь ПК"],
            languages=[],
            response_letter_required=False,
            closed_for_applicants=False,
            details_loaded=True,
            detail_attempts=0,
            status="new",
            search_query="Специалист технической поддержки",
            found_at=FIXED_NOW,
            updated_at=FIXED_NOW,
        )
        defaults.update(overrides)
        return Vacancy(**defaults)

    return _make
