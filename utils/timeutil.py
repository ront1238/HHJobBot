"""Работа с датой и временем.

Все временные метки хранятся в локальном часовом поясе в формате ISO 8601
(``YYYY-MM-DDTHH:MM:SS+HH:MM``). Это позволяет сравнивать строки и получать
локальную дату простым срезом ``[:10]``.
"""

from __future__ import annotations

from datetime import datetime


def now_local() -> datetime:
    """Текущее локальное время с часовым поясом."""
    return datetime.now().astimezone()


def _as_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.astimezone()
    return dt


def now_iso(dt: datetime | None = None) -> str:
    """ISO-строка локального времени (с секундами и смещением)."""
    value = _as_local(dt) if dt is not None else now_local()
    return value.isoformat(timespec="seconds")


def today_str(dt: datetime | None = None) -> str:
    """Локальная дата в формате ``YYYY-MM-DD``."""
    value = _as_local(dt) if dt is not None else now_local()
    return value.date().isoformat()


def parse_iso(value: str | None) -> datetime | None:
    """Разобрать ISO-строку. Возвращает ``None`` при ошибке."""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.astimezone()
    return parsed


def format_dt_short(value: str | None) -> str:
    """Короткое представление даты для интерфейса: ``24.12.2026 10:30``."""
    parsed = parse_iso(value)
    if parsed is None:
        return value or "—"
    return parsed.strftime("%d.%m.%Y %H:%M")
