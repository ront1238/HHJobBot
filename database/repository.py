"""Репозиторий: все SQL-запросы к SQLite собраны здесь."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable, Iterable

from config.defaults import DEFAULT_SEARCH_DIRECTIONS
from database.db import Database
from database.models import (
    Application,
    ApplicationStatus,
    AutomationMode,
    Decision,
    Evaluation,
    LogEntry,
    Salary,
    SearchQuery,
    Vacancy,
    VacancyDetails,
    VacancyStatus,
)
from utils.timeutil import now_iso, today_str

_SENSITIVE_KEY_PARTS = ("token", "secret", "password", "authorization", "cookie")

EVAL_COLUMNS_ALIASED = """
    e.id AS e_id, e.vacancy_id AS e_vacancy_id, e.score AS e_score,
    e.decision AS e_decision, e.reasons AS e_reasons,
    e.matched_skills AS e_matched_skills, e.missing_skills AS e_missing_skills,
    e.hard_reject_reasons AS e_hard_reject_reasons, e.requires_review AS e_requires_review,
    e.details AS e_details, e.evaluator AS e_evaluator,
    e.created_at AS e_created_at, e.updated_at AS e_updated_at
"""

APP_COLUMNS_ALIASED = """
    a.id AS a_id, a.vacancy_id AS a_vacancy_id, a.hh_vacancy_id AS a_hh_vacancy_id,
    a.resume_id AS a_resume_id, a.cover_letter AS a_cover_letter, a.status AS a_status,
    a.mode AS a_mode, a.attempts AS a_attempts, a.last_error AS a_last_error,
    a.last_error_code AS a_last_error_code, a.retryable AS a_retryable,
    a.hh_negotiation_url AS a_hh_negotiation_url, a.created_at AS a_created_at,
    a.updated_at AS a_updated_at, a.prepared_at AS a_prepared_at, a.sent_at AS a_sent_at
"""


def _loads(value: str | None, default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _sanitize_details(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if any(part in str(key).lower() for part in _SENSITIVE_KEY_PARTS):
                cleaned[str(key)] = "***"
            else:
                cleaned[str(key)] = _sanitize_details(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_details(item) for item in value]
    if isinstance(value, str):
        return value[:4000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:1000]


class Repository:
    """CRUD-операции над таблицами проекта."""

    def __init__(self, db: Database, clock: Callable[[], str] = now_iso):
        self.db = db
        self._clock = clock

    def _now(self) -> str:
        return self._clock()

    # ------------------------------------------------------------------ settings
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        now = self._now()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), now),
            )

    def get_all_settings(self) -> dict[str, str]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def ensure_default_settings(self, defaults: dict[str, str]) -> None:
        now = self._now()
        with self.db.connection() as conn:
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, str(value), now),
                )

    # ------------------------------------------------------------ search_queries
    def seed_search_queries(
        self, directions: Iterable[tuple[str, str]] = DEFAULT_SEARCH_DIRECTIONS
    ) -> None:
        now = self._now()
        with self.db.connection() as conn:
            for direction, query in directions:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO search_queries
                        (direction, query, enabled, created_at, updated_at)
                    VALUES (?, ?, 1, ?, ?)
                    """,
                    (direction, query, now, now),
                )

    def reset_search_queries(
        self, directions: Iterable[tuple[str, str]] = DEFAULT_SEARCH_DIRECTIONS
    ) -> None:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM search_queries")
        self.seed_search_queries(directions)

    def list_search_queries(self, only_enabled: bool = False) -> list[SearchQuery]:
        sql = "SELECT * FROM search_queries"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id ASC"
        with self.db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [
            SearchQuery(
                id=row["id"],
                direction=row["direction"],
                query=row["query"],
                enabled=bool(row["enabled"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def get_search_query(self, query_id: int) -> SearchQuery | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM search_queries WHERE id = ?", (query_id,)).fetchone()
        if row is None:
            return None
        return SearchQuery(
            id=row["id"],
            direction=row["direction"],
            query=row["query"],
            enabled=bool(row["enabled"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def add_search_query(self, direction: str, query: str) -> SearchQuery:
        now = self._now()
        try:
            with self.db.connection() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO search_queries (direction, query, enabled, created_at, updated_at)
                    VALUES (?, ?, 1, ?, ?)
                    """,
                    (direction, query, now, now),
                )
                new_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Направление «{direction}» уже существует") from exc
        result = self.get_search_query(new_id)
        assert result is not None
        return result

    def update_search_query(
        self, query_id: int, query: str | None = None, enabled: bool | None = None
    ) -> SearchQuery | None:
        current = self.get_search_query(query_id)
        if current is None:
            return None
        new_query = current.query if query is None else query
        new_enabled = current.enabled if enabled is None else enabled
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE search_queries SET query = ?, enabled = ?, updated_at = ? WHERE id = ?",
                (new_query, 1 if new_enabled else 0, self._now(), query_id),
            )
        return self.get_search_query(query_id)

    def delete_search_query(self, query_id: int) -> bool:
        with self.db.connection() as conn:
            cursor = conn.execute("DELETE FROM search_queries WHERE id = ?", (query_id,))
            return cursor.rowcount > 0

    # ---------------------------------------------------------------- vacancies
    def _row_to_vacancy(self, row: sqlite3.Row) -> Vacancy:
        salary_fields = (
            row["salary_from"],
            row["salary_to"],
            row["salary_currency"],
            row["salary_gross"],
            row["salary_period"],
            row["salary_text"],
        )
        salary: Salary | None = None
        if any(field is not None for field in salary_fields):
            salary = Salary(
                from_=row["salary_from"],
                to=row["salary_to"],
                currency=row["salary_currency"],
                gross=None if row["salary_gross"] is None else bool(row["salary_gross"]),
                period=row["salary_period"],
                text=row["salary_text"],
            )
        return Vacancy(
            id=row["id"],
            hh_id=row["hh_id"],
            title=row["title"],
            url=row["url"],
            source=row["source"],
            employer=row["employer"],
            region=row["region"],
            area_id=row["area_id"],
            country_code=row["country_code"],
            address=row["address"],
            salary=salary,
            description=row["description"] or "",
            description_html=row["description_html"] or "",
            published_at=row["published_at"],
            valid_through=row["valid_through"],
            work_formats=_loads(row["work_formats"], []),
            work_schedule=row["work_schedule"],
            experience=row["experience"],
            employment=row["employment"],
            key_skills=_loads(row["key_skills"], []),
            languages=_loads(row["languages"], []),
            response_letter_required=bool(row["response_letter_required"]),
            closed_for_applicants=bool(row["closed_for_applicants"]),
            details_loaded=bool(row["details_loaded"]),
            detail_attempts=int(row["detail_attempts"] or 0),
            status=row["status"],
            search_query=row["search_query"],
            found_at=row["found_at"],
            updated_at=row["updated_at"],
        )

    def get_vacancy_by_id(self, vacancy_id: int) -> Vacancy | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM vacancies WHERE id = ?", (vacancy_id,)).fetchone()
        return self._row_to_vacancy(row) if row is not None else None

    def get_vacancy_by_hh_id(self, hh_id: str) -> Vacancy | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM vacancies WHERE hh_id = ?", (hh_id,)).fetchone()
        return self._row_to_vacancy(row) if row is not None else None

    def insert_vacancy_if_new(self, vacancy: Vacancy) -> tuple[Vacancy, bool]:
        """Вставить вакансию, если HH ID ещё не встречался.

        Возвращает ``(сохранённая_вакансия, создана_ли_новая)``. Повторная
        вакансия никогда не перезаписывает уже накопленные данные.
        """
        now = self._now()
        found_at = vacancy.found_at or now
        salary = vacancy.salary or Salary()
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO vacancies (
                    hh_id, title, url, employer, region, area_id, country_code, address,
                    salary_from, salary_to, salary_currency, salary_gross, salary_period,
                    salary_text, description, description_html, published_at, valid_through,
                    source, work_formats, work_schedule, experience, employment, key_skills,
                    languages, response_letter_required, closed_for_applicants, details_loaded,
                    detail_attempts, status, search_query, found_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    vacancy.hh_id,
                    vacancy.title,
                    vacancy.url,
                    vacancy.employer,
                    vacancy.region,
                    vacancy.area_id,
                    vacancy.country_code,
                    vacancy.address,
                    salary.from_,
                    salary.to,
                    salary.currency,
                    None if salary.gross is None else int(bool(salary.gross)),
                    salary.period,
                    salary.text,
                    vacancy.description,
                    vacancy.description_html,
                    vacancy.published_at,
                    vacancy.valid_through,
                    vacancy.source,
                    json.dumps(vacancy.work_formats, ensure_ascii=False),
                    vacancy.work_schedule,
                    vacancy.experience,
                    vacancy.employment,
                    json.dumps(vacancy.key_skills, ensure_ascii=False),
                    json.dumps(vacancy.languages, ensure_ascii=False),
                    int(bool(vacancy.response_letter_required)),
                    int(bool(vacancy.closed_for_applicants)),
                    int(bool(vacancy.details_loaded)),
                    int(vacancy.detail_attempts or 0),
                    vacancy.status,
                    vacancy.search_query,
                    found_at,
                    now,
                ),
            )
            created = cursor.rowcount > 0
        stored = self.get_vacancy_by_hh_id(vacancy.hh_id)
        assert stored is not None
        return stored, created

    def update_vacancy_details(self, vacancy_id: int, details: VacancyDetails) -> Vacancy | None:
        current = self.get_vacancy_by_id(vacancy_id)
        if current is None:
            return None
        now = self._now()
        salary = current.salary
        if details.salary is not None and details.salary.has_amount:
            salary = details.salary
        merged = Vacancy(
            id=current.id,
            hh_id=current.hh_id,
            title=details.title or current.title,
            url=current.url,
            source=current.source,
            employer=details.employer or current.employer,
            region=details.region or current.region,
            area_id=details.area_id or current.area_id,
            country_code=details.country_code or current.country_code,
            address=details.address or current.address,
            salary=salary,
            description=details.description or current.description,
            description_html=details.description_html or current.description_html,
            published_at=details.published_at or current.published_at,
            valid_through=details.valid_through or current.valid_through,
            work_formats=details.work_formats or current.work_formats,
            work_schedule=details.work_schedule or current.work_schedule,
            experience=details.experience or current.experience,
            employment=details.employment or current.employment,
            key_skills=details.key_skills or current.key_skills,
            languages=details.languages or current.languages,
            response_letter_required=details.response_letter_required or current.response_letter_required,
            closed_for_applicants=details.closed_for_applicants or current.closed_for_applicants,
            details_loaded=True,
            detail_attempts=0,
            status=VacancyStatus.NEW.value if current.status == VacancyStatus.DETAILS_FAILED.value else current.status,
            search_query=current.search_query,
            found_at=current.found_at,
            updated_at=now,
        )
        salary_value = merged.salary or Salary()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE vacancies SET
                    title = ?, employer = ?, region = ?, area_id = ?, country_code = ?, address = ?,
                    salary_from = ?, salary_to = ?, salary_currency = ?, salary_gross = ?,
                    salary_period = ?, salary_text = ?, description = ?, description_html = ?,
                    published_at = ?, valid_through = ?, work_formats = ?, work_schedule = ?,
                    experience = ?, employment = ?, key_skills = ?, languages = ?,
                    response_letter_required = ?, closed_for_applicants = ?, details_loaded = 1,
                    detail_attempts = 0, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    merged.title,
                    merged.employer,
                    merged.region,
                    merged.area_id,
                    merged.country_code,
                    merged.address,
                    salary_value.from_,
                    salary_value.to,
                    salary_value.currency,
                    None if salary_value.gross is None else int(bool(salary_value.gross)),
                    salary_value.period,
                    salary_value.text,
                    merged.description,
                    merged.description_html,
                    merged.published_at,
                    merged.valid_through,
                    json.dumps(merged.work_formats, ensure_ascii=False),
                    merged.work_schedule,
                    merged.experience,
                    merged.employment,
                    json.dumps(merged.key_skills, ensure_ascii=False),
                    json.dumps(merged.languages, ensure_ascii=False),
                    int(bool(merged.response_letter_required)),
                    int(bool(merged.closed_for_applicants)),
                    merged.status,
                    now,
                    vacancy_id,
                ),
            )
        return self.get_vacancy_by_id(vacancy_id)

    def register_detail_failure(self, vacancy_id: int, retry_limit: int) -> tuple[int, str]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT detail_attempts FROM vacancies WHERE id = ?", (vacancy_id,)
            ).fetchone()
            attempts = int(row["detail_attempts"] or 0) + 1 if row is not None else 1
            status = VacancyStatus.DETAILS_FAILED.value if attempts >= retry_limit else VacancyStatus.NEW.value
            conn.execute(
                "UPDATE vacancies SET detail_attempts = ?, status = ?, updated_at = ? WHERE id = ?",
                (attempts, status, self._now(), vacancy_id),
            )
        return attempts, status

    def requeue_vacancy(self, vacancy_id: int) -> Vacancy | None:
        """Сбросить счётчик ошибок загрузки описания для повторной попытки."""
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE vacancies
                SET detail_attempts = 0, status = ?, updated_at = ?
                WHERE id = ? AND details_loaded = 0
                """,
                (VacancyStatus.NEW.value, self._now(), vacancy_id),
            )
        return self.get_vacancy_by_id(vacancy_id)

    def mark_vacancy_processed(self, vacancy_id: int) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE vacancies SET status = ?, updated_at = ? WHERE id = ?",
                (VacancyStatus.PROCESSED.value, self._now(), vacancy_id),
            )

    def get_vacancies_pending_details(self, limit: int, retry_limit: int) -> list[Vacancy]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE details_loaded = 0 AND detail_attempts < ?
                ORDER BY found_at ASC, id ASC
                LIMIT ?
                """,
                (retry_limit, limit),
            ).fetchall()
        return [self._row_to_vacancy(row) for row in rows]

    def get_vacancies_ready_for_evaluation(self, limit: int = 100) -> list[Vacancy]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vacancies
                WHERE details_loaded = 1 AND status != ?
                ORDER BY found_at ASC, id ASC
                LIMIT ?
                """,
                (VacancyStatus.PROCESSED.value, limit),
            ).fetchall()
        return [self._row_to_vacancy(row) for row in rows]

    def list_recent_vacancies(self, limit: int = 10) -> list[Vacancy]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM vacancies ORDER BY found_at DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_vacancy(row) for row in rows]

    def list_suitable_vacancies(self, limit: int = 10) -> list[tuple[Vacancy, Evaluation]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT v.*, {EVAL_COLUMNS_ALIASED}
                FROM vacancies v
                JOIN evaluations e ON e.vacancy_id = v.id
                WHERE e.decision IN (?, ?)
                ORDER BY v.found_at DESC, e.score DESC, v.id DESC
                LIMIT ?
                """,
                (Decision.SUITABLE.value, Decision.NEEDS_REVIEW.value, limit),
            ).fetchall()
        return [(self._row_to_vacancy(row), self._eval_from_row(row)) for row in rows]

    def count_vacancies(self) -> int:
        with self.db.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM vacancies").fetchone()
        return int(row["cnt"])

    # -------------------------------------------------------------- evaluations
    def _row_to_evaluation(self, row: sqlite3.Row) -> Evaluation:
        return Evaluation(
            id=row["id"],
            vacancy_id=row["vacancy_id"],
            score=float(row["score"]),
            decision=row["decision"],
            reasons=_loads(row["reasons"], []),
            matched_skills=_loads(row["matched_skills"], []),
            missing_skills=_loads(row["missing_skills"], []),
            hard_reject_reasons=_loads(row["hard_reject_reasons"], []),
            requires_review=bool(row["requires_review"]),
            details=_loads(row["details"], {}),
            evaluator=row["evaluator"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _eval_from_row(self, row: sqlite3.Row) -> Evaluation:
        return Evaluation(
            id=row["e_id"],
            vacancy_id=row["e_vacancy_id"],
            score=float(row["e_score"]),
            decision=row["e_decision"],
            reasons=_loads(row["e_reasons"], []),
            matched_skills=_loads(row["e_matched_skills"], []),
            missing_skills=_loads(row["e_missing_skills"], []),
            hard_reject_reasons=_loads(row["e_hard_reject_reasons"], []),
            requires_review=bool(row["e_requires_review"]),
            details=_loads(row["e_details"], {}),
            evaluator=row["e_evaluator"],
            created_at=row["e_created_at"],
            updated_at=row["e_updated_at"],
        )

    def save_evaluation(self, evaluation: Evaluation) -> Evaluation:
        if evaluation.vacancy_id is None:
            raise ValueError("Для сохранения оценки нужен vacancy_id")
        now = self._now()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO evaluations (
                    vacancy_id, score, decision, reasons, matched_skills, missing_skills,
                    hard_reject_reasons, requires_review, details, evaluator, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vacancy_id) DO UPDATE SET
                    score = excluded.score,
                    decision = excluded.decision,
                    reasons = excluded.reasons,
                    matched_skills = excluded.matched_skills,
                    missing_skills = excluded.missing_skills,
                    hard_reject_reasons = excluded.hard_reject_reasons,
                    requires_review = excluded.requires_review,
                    details = excluded.details,
                    evaluator = excluded.evaluator,
                    updated_at = excluded.updated_at
                """,
                (
                    evaluation.vacancy_id,
                    float(evaluation.score),
                    evaluation.decision,
                    json.dumps(evaluation.reasons, ensure_ascii=False),
                    json.dumps(evaluation.matched_skills, ensure_ascii=False),
                    json.dumps(evaluation.missing_skills, ensure_ascii=False),
                    json.dumps(evaluation.hard_reject_reasons, ensure_ascii=False),
                    int(bool(evaluation.requires_review)),
                    json.dumps(evaluation.details, ensure_ascii=False),
                    evaluation.evaluator,
                    evaluation.created_at or now,
                    now,
                ),
            )
        stored = self.get_evaluation_by_vacancy(evaluation.vacancy_id)
        assert stored is not None
        return stored

    def requeue_stale_evaluations(self, current_evaluator: str) -> list[int]:
        """Вернуть в очередь вакансии, оценённые устаревшей версией оценщика.

        Не затрагивает вакансии с отправленными, ручными или неуспешными
        откликами (их история сохраняется). Для подготовленных откликов
        подготовка удаляется, чтобы решение и письмо были пересчитаны заново.
        """
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT v.id AS vacancy_id, a.id AS app_id
                FROM evaluations e
                JOIN vacancies v ON v.id = e.vacancy_id
                LEFT JOIN applications a ON a.vacancy_id = v.id
                WHERE e.evaluator != ?
                  AND v.details_loaded = 1
                  AND (a.id IS NULL OR a.status = ?)
                """,
                (current_evaluator, ApplicationStatus.PREPARED.value),
            ).fetchall()
            vacancy_ids = [int(row["vacancy_id"]) for row in rows]
            now = self._now()
            for row in rows:
                if row["app_id"] is not None:
                    conn.execute(
                        "DELETE FROM applications WHERE id = ? AND status = ?",
                        (row["app_id"], ApplicationStatus.PREPARED.value),
                    )
                conn.execute("DELETE FROM evaluations WHERE vacancy_id = ?", (row["vacancy_id"],))
                conn.execute(
                    "UPDATE vacancies SET status = ?, updated_at = ? WHERE id = ?",
                    (VacancyStatus.NEW.value, now, row["vacancy_id"]),
                )
        return vacancy_ids

    def get_evaluation_by_vacancy(self, vacancy_id: int) -> Evaluation | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM evaluations WHERE vacancy_id = ?", (vacancy_id,)
            ).fetchone()
        return self._row_to_evaluation(row) if row is not None else None

    def update_evaluation_decision(
        self, vacancy_id: int, decision: str, note: str | None = None
    ) -> Evaluation | None:
        current = self.get_evaluation_by_vacancy(vacancy_id)
        if current is None:
            return None
        reasons = list(current.reasons)
        if note:
            reasons.append(note)
        details = dict(current.details)
        details["manual_decision"] = {"decision": decision, "note": note}
        now = self._now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE evaluations
                SET decision = ?, reasons = ?, requires_review = 0, details = ?, updated_at = ?
                WHERE vacancy_id = ?
                """,
                (
                    decision,
                    json.dumps(reasons, ensure_ascii=False),
                    json.dumps(details, ensure_ascii=False),
                    now,
                    vacancy_id,
                ),
            )
        return self.get_evaluation_by_vacancy(vacancy_id)

    def count_evaluations_by_decision(self) -> dict[str, int]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT decision, COUNT(*) AS cnt FROM evaluations GROUP BY decision"
            ).fetchall()
        return {row["decision"]: int(row["cnt"]) for row in rows}

    # ------------------------------------------------------------- applications
    def _row_to_application(self, row: sqlite3.Row) -> Application:
        return Application(
            id=row["id"],
            vacancy_id=row["vacancy_id"],
            hh_vacancy_id=row["hh_vacancy_id"],
            resume_id=row["resume_id"],
            cover_letter=row["cover_letter"],
            status=row["status"],
            mode=row["mode"],
            attempts=int(row["attempts"] or 0),
            last_error=row["last_error"],
            last_error_code=row["last_error_code"],
            retryable=bool(row["retryable"]),
            hh_negotiation_url=row["hh_negotiation_url"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            prepared_at=row["prepared_at"],
            sent_at=row["sent_at"],
        )

    def _app_from_row(self, row: sqlite3.Row) -> Application:
        return Application(
            id=row["a_id"],
            vacancy_id=row["a_vacancy_id"],
            hh_vacancy_id=row["a_hh_vacancy_id"],
            resume_id=row["a_resume_id"],
            cover_letter=row["a_cover_letter"],
            status=row["a_status"],
            mode=row["a_mode"],
            attempts=int(row["a_attempts"] or 0),
            last_error=row["a_last_error"],
            last_error_code=row["a_last_error_code"],
            retryable=bool(row["a_retryable"]),
            hh_negotiation_url=row["a_hh_negotiation_url"],
            created_at=row["a_created_at"],
            updated_at=row["a_updated_at"],
            prepared_at=row["a_prepared_at"],
            sent_at=row["a_sent_at"],
        )

    def create_prepared_application(
        self,
        vacancy_id: int,
        hh_vacancy_id: str,
        cover_letter: str,
        mode: str = AutomationMode.TEST.value,
        resume_id: str | None = None,
    ) -> tuple[Application, bool]:
        """Создать подготовленный отклик или вернуть существующий.

        Одна вакансия — не более одной записи об отклике. Уже отправленный,
        неуспешный или ручной отклик не перезаписывается.
        """
        existing = self.get_application_by_vacancy(vacancy_id)
        now = self._now()
        if existing is not None:
            if existing.status == ApplicationStatus.PREPARED.value and (
                existing.cover_letter != cover_letter
                or existing.mode != mode
                or existing.resume_id != resume_id
            ):
                with self.db.connection() as conn:
                    conn.execute(
                        """
                        UPDATE applications
                        SET cover_letter = ?, mode = ?, resume_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (cover_letter, mode, resume_id, now, existing.id),
                    )
                updated = self.get_application_by_id(existing.id)
                assert updated is not None
                return updated, False
            return existing, False
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO applications (
                    vacancy_id, hh_vacancy_id, resume_id, cover_letter, status, mode,
                    attempts, retryable, created_at, updated_at, prepared_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)
                """,
                (
                    vacancy_id,
                    hh_vacancy_id,
                    resume_id,
                    cover_letter,
                    ApplicationStatus.PREPARED.value,
                    mode,
                    now,
                    now,
                    now,
                ),
            )
            new_id = int(cursor.lastrowid)
        created = self.get_application_by_id(new_id)
        assert created is not None
        return created, True

    def get_application_by_id(self, app_id: int) -> Application | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        return self._row_to_application(row) if row is not None else None

    def get_application_by_vacancy(self, vacancy_id: int) -> Application | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE vacancy_id = ?", (vacancy_id,)
            ).fetchone()
        return self._row_to_application(row) if row is not None else None

    def get_application_by_hh_id(self, hh_vacancy_id: str) -> Application | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE hh_vacancy_id = ? ORDER BY id DESC LIMIT 1",
                (hh_vacancy_id,),
            ).fetchone()
        return self._row_to_application(row) if row is not None else None

    def list_applications_with_vacancies(self, limit: int = 20) -> list[tuple[Application, Vacancy]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT v.*, {APP_COLUMNS_ALIASED}
                FROM applications a
                JOIN vacancies v ON v.id = a.vacancy_id
                ORDER BY COALESCE(a.sent_at, a.prepared_at) DESC, a.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [(self._app_from_row(row), self._row_to_vacancy(row)) for row in rows]

    def list_sendable_applications(
        self, limit: int = 100, max_attempts: int = 2
    ) -> list[tuple[Application, Vacancy, Evaluation]]:
        """Подготовленные (или повторяемые после сетевой ошибки) отклики для отправки.

        Берутся только вакансии с решением ``suitable``; ``needs_review`` требуют
        ручного одобрения владельцем.
        """
        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT v.*, {APP_COLUMNS_ALIASED}, {EVAL_COLUMNS_ALIASED}
                FROM applications a
                JOIN vacancies v ON v.id = a.vacancy_id
                JOIN evaluations e ON e.vacancy_id = a.vacancy_id
                WHERE e.decision = ?
                  AND (
                      a.status = ?
                      OR (a.status = ? AND a.retryable = 1 AND a.attempts < ?)
                  )
                ORDER BY a.prepared_at ASC, a.id ASC
                LIMIT ?
                """,
                (
                    Decision.SUITABLE.value,
                    ApplicationStatus.PREPARED.value,
                    ApplicationStatus.FAILED.value,
                    max_attempts,
                    limit,
                ),
            ).fetchall()
        return [
            (self._app_from_row(row), self._row_to_vacancy(row), self._eval_from_row(row))
            for row in rows
        ]

    def mark_application_sent(self, app_id: int, sent_at: str, negotiation_url: str | None) -> Application | None:
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE applications
                SET status = ?, retryable = 0, last_error = NULL, last_error_code = NULL,
                    sent_at = ?, hh_negotiation_url = ?, updated_at = ?
                WHERE id = ?
                """,
                (ApplicationStatus.SENT.value, sent_at, negotiation_url, sent_at, app_id),
            )
        return self.get_application_by_id(app_id)

    def mark_application_failed(
        self,
        app_id: int,
        error_message: str,
        error_code: str | None = None,
        retryable: bool = False,
        max_attempts: int = 2,
    ) -> Application | None:
        current = self.get_application_by_id(app_id)
        if current is None:
            return None
        attempts = current.attempts + 1
        can_retry = bool(retryable and attempts < max_attempts)
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE applications
                SET status = ?, attempts = ?, retryable = ?, last_error = ?, last_error_code = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    ApplicationStatus.FAILED.value,
                    attempts,
                    1 if can_retry else 0,
                    (error_message or "")[:1000],
                    error_code,
                    self._now(),
                    app_id,
                ),
            )
        return self.get_application_by_id(app_id)

    def mark_application_manual_required(
        self, app_id: int, external_url: str | None, note: str = ""
    ) -> Application | None:
        current = self.get_application_by_id(app_id)
        if current is None:
            return None
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE applications
                SET status = ?, attempts = ?, retryable = 0, hh_negotiation_url = ?,
                    last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    ApplicationStatus.MANUAL_REQUIRED.value,
                    current.attempts + 1,
                    external_url,
                    note[:1000],
                    self._now(),
                    app_id,
                ),
            )
        return self.get_application_by_id(app_id)

    def count_sent_on_date(self, day: str) -> int:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM applications WHERE status = ? AND substr(sent_at, 1, 10) = ?",
                (ApplicationStatus.SENT.value, day),
            ).fetchone()
        return int(row["cnt"])

    def delete_prepared_application(self, vacancy_id: int) -> bool:
        with self.db.connection() as conn:
            cursor = conn.execute(
                "DELETE FROM applications WHERE vacancy_id = ? AND status = ?",
                (vacancy_id, ApplicationStatus.PREPARED.value),
            )
            return cursor.rowcount > 0

    # --------------------------------------------------------------------- logs
    def add_log(
        self,
        level: str,
        event: str,
        message: str,
        vacancy_hh_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> int:
        now = self._now()
        safe_details = json.dumps(_sanitize_details(details or {}), ensure_ascii=False) if details else None
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO logs (level, event, message, vacancy_hh_id, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (level.upper(), event, (message or "")[:2000], vacancy_hh_id, safe_details, now),
            )
            return int(cursor.lastrowid)

    def list_logs(
        self, limit: int = 20, errors_only: bool = False, level: str | None = None
    ) -> list[LogEntry]:
        sql = "SELECT * FROM logs"
        conditions: list[str] = []
        params: list[Any] = []
        if errors_only:
            conditions.append("level IN ('ERROR', 'WARNING')")
        if level:
            conditions.append("level = ?")
            params.append(level.upper())
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            LogEntry(
                id=row["id"],
                level=row["level"],
                event=row["event"],
                message=row["message"],
                vacancy_hh_id=row["vacancy_hh_id"],
                details=_loads(row["details"], None),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def count_logs(self, level: str | None = None) -> int:
        with self.db.connection() as conn:
            if level:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM logs WHERE level = ?", (level.upper(),)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM logs").fetchone()
        return int(row["cnt"])

    # -------------------------------------------------------------------- stats
    def get_stats(
        self, day: str | None = None, clock: Callable[[], str] | None = None
    ) -> dict[str, Any]:
        """Агрегированная статистика для Telegram (/stats и раздел «Статистика»)."""
        if day is None:
            raw_now = (clock or self._clock)()
            day = raw_now[:10] if raw_now else today_str()
        stats: dict[str, Any] = {}
        with self.db.connection() as conn:
            def scalar(sql: str, params: tuple[Any, ...] = ()) -> int:
                row = conn.execute(sql, params).fetchone()
                return int(row[0] or 0)

            stats["vacancies_total"] = scalar("SELECT COUNT(*) FROM vacancies")
            stats["vacancies_new"] = scalar("SELECT COUNT(*) FROM vacancies WHERE status = 'new'")
            stats["vacancies_processed"] = scalar(
                "SELECT COUNT(*) FROM vacancies WHERE status = 'processed'"
            )
            stats["vacancies_details_failed"] = scalar(
                "SELECT COUNT(*) FROM vacancies WHERE status = 'details_failed'"
            )
            stats["evaluations_total"] = scalar("SELECT COUNT(*) FROM evaluations")
            stats["suitable"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE decision = ?", (Decision.SUITABLE.value,)
            )
            stats["needs_review"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE decision = ?", (Decision.NEEDS_REVIEW.value,)
            )
            stats["not_suitable"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE decision = ?", (Decision.NOT_SUITABLE.value,)
            )
            stats["evaluated_today"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE substr(created_at, 1, 10) = ?", (day,)
            )
            stats["suitable_today"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE decision = ? AND substr(created_at, 1, 10) = ?",
                (Decision.SUITABLE.value, day),
            )
            stats["needs_review_today"] = scalar(
                "SELECT COUNT(*) FROM evaluations WHERE decision = ? AND substr(created_at, 1, 10) = ?",
                (Decision.NEEDS_REVIEW.value, day),
            )
            stats["applications_total"] = scalar("SELECT COUNT(*) FROM applications")
            stats["applications_prepared"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE status = ?",
                (ApplicationStatus.PREPARED.value,),
            )
            stats["applications_sent_total"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE status = ?",
                (ApplicationStatus.SENT.value,),
            )
            stats["applications_failed"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE status = ?",
                (ApplicationStatus.FAILED.value,),
            )
            stats["applications_manual_required"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE status = ?",
                (ApplicationStatus.MANUAL_REQUIRED.value,),
            )
            stats["applications_sent_today"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE status = ? AND substr(sent_at, 1, 10) = ?",
                (ApplicationStatus.SENT.value, day),
            )
            stats["applications_prepared_today"] = scalar(
                "SELECT COUNT(*) FROM applications WHERE substr(prepared_at, 1, 10) = ?", (day,)
            )
            stats["logs_total"] = scalar("SELECT COUNT(*) FROM logs")
            stats["logs_errors"] = scalar("SELECT COUNT(*) FROM logs WHERE level = 'ERROR'")
            stats["logs_warnings"] = scalar("SELECT COUNT(*) FROM logs WHERE level = 'WARNING'")
        stats["today"] = day  # type: ignore[assignment]
        return stats
