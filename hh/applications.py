"""Официальная отправка откликов HeadHunter.

Исследование (декабрь 2026):
- в документации hhru/api (docs/negotiations.md, раздел «Откликнуться на
  вакансию», перенесён в OpenAPI как ``apply-to-vacancy``) описан метод
  ``POST https://api.hh.ru/negotiations`` с ``multipart/form-data``:
  ``vacancy_id``, ``resume_id``, ``message``;
- требуется OAuth-токен соискателя (``Authorization: Bearer ...``) и заголовок
  ``User-Agent``;
- успех подтверждается только HTTP ``201 Created`` (в ``Location`` — ссылка на
  отклик); для вакансий с прямым откликом приходит ``303 See Other`` на внешний
  сайт работодателя — такой отклик НЕ считается отправленным и требует ручного
  действия;
- ошибки: 400 (нет вакансии/резюме, нужен тест/письмо, лимит HH, отклики
  закрыты), 403 (уже был отклик или нет доступа), 401 (токен недействителен).

Клиент не имитирует успех: при любом не-201/303 ответе возвращается ошибка.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urljoin

import requests

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.hh.ru"
APPLY_PATH = "/negotiations"


@dataclass
class SendResult:
    outcome: str  # success | direct | error
    status_code: int | None = None
    negotiation_url: str | None = None
    external_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False

    @property
    def success(self) -> bool:
        return self.outcome == "success"

    @property
    def direct(self) -> bool:
        return self.outcome == "direct"


def _get_header(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None) or {}
    value = headers.get(name)
    if value is None:
        value = headers.get(name.lower())
    return str(value) if value else ""


class OfficialHHApplicationSender:
    """Отправка отклика через официальный API HH (только при наличии OAuth-токена)."""

    def __init__(
        self,
        token_provider: Callable[[], str],
        user_agent: str,
        *,
        timeout: float = 30.0,
        session: Any | None = None,
        base_url: str = API_BASE_URL,
    ):
        self._token_provider = token_provider
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = session if session is not None else requests.Session()
        self.base_url = base_url.rstrip("/")

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    @property
    def apply_url(self) -> str:
        return f"{self.base_url}{APPLY_PATH}"

    @staticmethod
    def parse_error(response: Any) -> tuple[str, str]:
        status = getattr(response, "status_code", 0)
        default_message = f"HeadHunter вернул HTTP {status}"
        try:
            payload = response.json()
        except Exception:
            return "http_error", default_message
        if not isinstance(payload, dict):
            return "http_error", default_message
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            parts: list[str] = []
            code = "hh_error"
            for index, item in enumerate(errors):
                if isinstance(item, dict):
                    item_code = str(item.get("type") or "error")
                    description = str(item.get("description") or item.get("value") or "").strip()
                    if index == 0:
                        code = item_code
                    parts.append(f"{item_code}: {description}".strip(": ").strip())
                else:
                    parts.append(str(item))
            if parts:
                return code, "; ".join(parts)
        if payload.get("error_description") or payload.get("error"):
            return str(payload.get("error") or "error"), str(
                payload.get("error_description") or default_message
            )
        return "http_error", default_message

    def send(self, vacancy_id: str, resume_id: str, message: str) -> SendResult:
        try:
            token = self._token_provider()
        except Exception as exc:  # OAuthError и любые ошибки получения токена
            return SendResult(
                outcome="error",
                error_code="auth_error",
                error_message=f"Не удалось получить OAuth-токен: {exc}",
                retryable=False,
            )
        if not token:
            return SendResult(
                outcome="error",
                error_code="auth_error",
                error_message="Отсутствует OAuth-токен HeadHunter",
                retryable=False,
            )
        headers = {
            "User-Agent": self.user_agent,
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        # multipart/form-data: requests кодирует поля files как части формы.
        files = {
            "vacancy_id": (None, str(vacancy_id)),
            "resume_id": (None, str(resume_id)),
            "message": (None, message or ""),
        }
        try:
            response = self._session.post(
                self.apply_url,
                headers=headers,
                files=files,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            return SendResult(
                outcome="error",
                error_code="network_error",
                error_message=f"Сетевая ошибка при отправке отклика: {type(exc).__name__}",
                retryable=True,
            )

        status = getattr(response, "status_code", 0)
        location = _get_header(response, "Location")
        if status == 201:
            negotiation_url = None
            if location:
                negotiation_url = (
                    location
                    if location.startswith("http")
                    else urljoin(self.base_url + "/", location.lstrip("/"))
                )
            logger.info("HH подтвердил отклик на вакансию %s (HTTP 201)", vacancy_id)
            return SendResult(
                outcome="success",
                status_code=201,
                negotiation_url=negotiation_url,
            )
        if status == 303:
            logger.warning(
                "Вакансия %s использует прямой отклик (HTTP 303): требуется отклик на сайте работодателя",
                vacancy_id,
            )
            return SendResult(
                outcome="direct",
                status_code=303,
                external_url=location or None,
                error_code="direct_response",
                error_message="Вакансия с прямым откликом: требуется отклик на сайте работодателя",
                retryable=False,
            )

        error_code, error_message = self.parse_error(response)
        if status == 401:
            error_code = "unauthorized"
        elif status == 403 and error_code == "hh_error":
            error_code = "forbidden"
        elif status == 400 and error_code == "hh_error":
            error_code = "bad_request"
        retryable = status == 429 or status in (500, 502, 503, 504)
        logger.warning(
            "HH не принял отклик на вакансию %s: HTTP %s, код %s, причина: %s",
            vacancy_id,
            status,
            error_code,
            error_message,
        )
        return SendResult(
            outcome="error",
            status_code=status,
            error_code=error_code,
            error_message=error_message,
            retryable=retryable,
        )
