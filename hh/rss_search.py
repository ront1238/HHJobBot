"""Поиск вакансий через публичный RSS HeadHunter.

Проверено на реальном RSS (декабрь 2026):
- ``text``, ``area``, ``schedule=remote``, ``order_by=publication_time``,
  ``experience``, ``search_field`` влияют на выдачу;
- ``salary``, ``currency``, ``per_page``, ``page`` игнорируются (выдача всегда
  содержит 20 элементов, поэтому зарплата фильтруется на стороне Python).

Клиент не обходит CAPTCHA и ограничения: при 403/429 он сообщает об ошибке.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import requests

from database.models import Vacancy
from hh.vacancy_parser import RSSParseError, parse_rss_xml

logger = logging.getLogger(__name__)

RSS_URL = "https://hh.ru/search/vacancy/rss"
RSS_PAGE_SIZE = 20


class HHSearchError(RuntimeError):
    """Ошибка RSS-поиска HeadHunter."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "hh_error",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable


class HHRSSClient:
    """Клиент RSS-поиска вакансий."""

    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 30.0,
        session: Any | None = None,
        delay_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        max_retries: int = 1,
        retry_backoff: float = 2.0,
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = session if session is not None else requests.Session()
        self.delay_seconds = max(0.0, float(delay_seconds))
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: float | None = None
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))

    @staticmethod
    def build_params(query: str, area: str, remote: bool) -> dict[str, str]:
        """Параметры запроса, реально поддерживаемые RSS HH.

        ``salary``/``currency``/``per_page``/``page`` сознательно не передаются:
        RSS их игнорирует. Зарплата проверяется в ``engine.filters``.
        """
        params: dict[str, str] = {
            "text": query,
            "area": str(area),
            "order_by": "publication_time",
        }
        if remote:
            params["schedule"] = "remote"
        return params

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    def _throttle(self) -> None:
        if self.delay_seconds <= 0:
            return
        now = self._monotonic()
        if self._last_request_at is not None:
            wait = self.delay_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._monotonic()

    def search(self, query: str, area: str, remote: bool = False) -> list[Vacancy]:
        """Получить до 20 вакансий по одному запросу RSS."""
        params = self.build_params(query, area, remote)
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
        }
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._session.get(
                    RSS_URL, params=params, headers=headers, timeout=self.timeout
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    attempt += 1
                    logger.warning("RSS network error (%s), retry %s", type(exc).__name__, attempt)
                    self._sleep(self.retry_backoff)
                    continue
                raise HHSearchError(
                    f"Сетевая ошибка при запросе RSS: {type(exc).__name__}",
                    code="network_error",
                    retryable=True,
                ) from exc

            status = getattr(response, "status_code", 0)
            if status == 200:
                try:
                    return parse_rss_xml(response.text)
                except RSSParseError as exc:
                    raise HHSearchError(
                        f"Не удалось разобрать RSS: {exc}",
                        status_code=200,
                        code="parse_error",
                    ) from exc

            if status == 429 or status in (500, 502, 503, 504):
                if attempt < self.max_retries:
                    attempt += 1
                    retry_after = 0.0
                    headers_obj = getattr(response, "headers", {}) or {}
                    try:
                        retry_after = float(headers_obj.get("Retry-After", 0) or 0)
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    self._sleep(min(max(retry_after, self.retry_backoff), 15.0))
                    continue
                if status == 429:
                    raise HHSearchError(
                        "RSS HeadHunter ограничил частоту запросов (HTTP 429)",
                        status_code=429,
                        code="rate_limited",
                        retryable=True,
                    )
                raise HHSearchError(
                    f"Временная ошибка RSS HeadHunter (HTTP {status})",
                    status_code=status,
                    code="http_error",
                    retryable=True,
                )

            if status in (401, 403):
                raise HHSearchError(
                    f"Доступ к RSS HeadHunter запрещён (HTTP {status}); обход защиты не выполняется",
                    status_code=status,
                    code="forbidden",
                )
            raise HHSearchError(
                f"Неожиданный ответ RSS HeadHunter (HTTP {status})",
                status_code=status,
                code="http_error",
            )
