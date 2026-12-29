"""Вспомогательные функции обработки текста."""

from __future__ import annotations

import re

_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_LATIN_RE = re.compile(r"[a-z]", re.IGNORECASE)
_SPACES_RE = re.compile(r"[\s\u00a0\u202f\u2009]+")


def normalize_text(text: str | None) -> str:
    """Нижний регистр, ``ё -> е``, единичные пробелы."""
    if not text:
        return ""
    value = str(text).lower().replace("ё", "е")
    return _SPACES_RE.sub(" ", value).strip()


def detect_language(text: str | None) -> str:
    """Определить язык текста вакансии: ``ru`` или ``en``.

    Смешанные тексты (русское описание с английскими терминами) считаются
    русскими. Английским считается текст, где латиница явно преобладает.
    """
    if not text:
        return "ru"
    cyrillic = len(_CYRILLIC_RE.findall(text))
    latin = len(_LATIN_RE.findall(text))
    if cyrillic == 0 and latin >= 10:
        return "en"
    if latin >= 40 and cyrillic < 30 and latin / max(1, latin + cyrillic) >= 0.65:
        return "en"
    return "ru"
