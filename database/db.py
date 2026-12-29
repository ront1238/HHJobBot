"""Подключение к SQLite и инициализация схемы."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vacancies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hh_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    employer TEXT,
    region TEXT,
    area_id TEXT,
    country_code TEXT,
    address TEXT,
    salary_from INTEGER,
    salary_to INTEGER,
    salary_currency TEXT,
    salary_gross INTEGER,
    salary_period TEXT,
    salary_text TEXT,
    description TEXT,
    description_html TEXT,
    published_at TEXT,
    valid_through TEXT,
    source TEXT NOT NULL DEFAULT 'hh_rss',
    work_formats TEXT NOT NULL DEFAULT '[]',
    work_schedule TEXT,
    experience TEXT,
    employment TEXT,
    key_skills TEXT NOT NULL DEFAULT '[]',
    languages TEXT NOT NULL DEFAULT '[]',
    response_letter_required INTEGER NOT NULL DEFAULT 0,
    closed_for_applicants INTEGER NOT NULL DEFAULT 0,
    details_loaded INTEGER NOT NULL DEFAULT 0,
    detail_attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    search_query TEXT,
    found_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id INTEGER NOT NULL UNIQUE REFERENCES vacancies(id) ON DELETE CASCADE,
    score REAL NOT NULL,
    decision TEXT NOT NULL,
    reasons TEXT NOT NULL DEFAULT '[]',
    matched_skills TEXT NOT NULL DEFAULT '[]',
    missing_skills TEXT NOT NULL DEFAULT '[]',
    hard_reject_reasons TEXT NOT NULL DEFAULT '[]',
    requires_review INTEGER NOT NULL DEFAULT 0,
    details TEXT NOT NULL DEFAULT '{}',
    evaluator TEXT NOT NULL DEFAULT 'rule_based_v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id INTEGER NOT NULL UNIQUE REFERENCES vacancies(id) ON DELETE CASCADE,
    hh_vacancy_id TEXT NOT NULL,
    resume_id TEXT,
    cover_letter TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'prepared',
    mode TEXT NOT NULL DEFAULT 'test',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_error_code TEXT,
    retryable INTEGER NOT NULL DEFAULT 0,
    hh_negotiation_url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    prepared_at TEXT NOT NULL,
    sent_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT NOT NULL UNIQUE,
    query TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,
    event TEXT NOT NULL,
    message TEXT NOT NULL,
    vacancy_hh_id TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vacancies_status ON vacancies(status);
CREATE INDEX IF NOT EXISTS idx_vacancies_found_at ON vacancies(found_at);
CREATE INDEX IF NOT EXISTS idx_vacancies_details_loaded ON vacancies(details_loaded);
CREATE INDEX IF NOT EXISTS idx_evaluations_decision ON evaluations(decision);
CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
CREATE INDEX IF NOT EXISTS idx_applications_sent_at ON applications(sent_at);
CREATE INDEX IF NOT EXISTS idx_logs_created_at ON logs(created_at);
CREATE INDEX IF NOT EXISTS idx_logs_level ON logs(level);
"""


class Database:
    """Фабрика короткоживущих соединений SQLite.

    Каждая операция открывает собственное соединение, поэтому репозиторий
    безопасно использовать из потока планировщика и из event loop Telegram-бота.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Создать таблицы и включить WAL (восстановление после перезапуска)."""
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA_SQL)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
