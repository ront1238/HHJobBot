"""OAuth2-авторизация HeadHunter (официальный способ без пароля).

Документация HH:
- авторизация: ``https://hh.ru/oauth/authorize`` (response_type=code);
- токены: ``POST https://api.hh.ru/token`` (authorization_code / refresh_token);
- доступ к API: ``Authorization: Bearer <access_token>``.

Токены сохраняются в ``.env`` (``HH_ACCESS_TOKEN``, ``HH_REFRESH_TOKEN``,
``HH_TOKEN_EXPIRES_AT``) и никогда не пишутся в логи. Пароль от HH не
используется и не хранится.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import requests

from config.settings import update_env_file

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://hh.ru/oauth/authorize"
TOKEN_URL = "https://api.hh.ru/token"
ME_URL = "https://api.hh.ru/me"

# Обновлять access_token заранее, за сутки до истечения (токен живёт 2 недели).
_REFRESH_MARGIN_SECONDS = 24 * 60 * 60


class OAuthError(RuntimeError):
    """Ошибка OAuth-авторизации HeadHunter."""

    def __init__(self, message: str, *, status_code: int | None = None, error: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.error = error


@dataclass
class TokenPair:
    access_token: str
    refresh_token: str = ""
    expires_in: int = 0
    expires_at: float = 0.0
    token_type: str = "bearer"


class HHOAuthManager:
    """Управление OAuth-токенами соискателя."""

    def __init__(
        self,
        *,
        client_id: str = "",
        client_secret: str = "",
        redirect_uri: str = "",
        access_token: str = "",
        refresh_token: str = "",
        expires_at: float = 0.0,
        env_path: Path | None = None,
        user_agent: str = "HHJobBot/1.0 (personal job search bot)",
        timeout: float = 30.0,
        session: Any | None = None,
        clock: Callable[[], float] = time.time,
        persist: bool = True,
    ):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.redirect_uri = (redirect_uri or "").strip()
        self.access_token = (access_token or "").strip()
        self.refresh_token = (refresh_token or "").strip()
        self.expires_at = float(expires_at or 0.0)
        self.env_path = Path(env_path) if env_path else None
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = session if session is not None else requests.Session()
        self._clock = clock
        self.persist = persist

    # ------------------------------------------------------------ properties
    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    @property
    def has_access_token(self) -> bool:
        return bool(self.access_token)

    @property
    def has_refresh_token(self) -> bool:
        return bool(self.refresh_token)

    @property
    def token_ready(self) -> bool:
        """Есть access_token или возможность получить его по refresh_token."""
        return self.has_access_token or (self.has_refresh_token and self.configured)

    def readiness(self) -> dict[str, bool]:
        return {
            "oauth_configured": self.configured,
            "has_access_token": self.has_access_token,
            "has_refresh_token": self.has_refresh_token,
            "token_ready": self.token_ready,
        }

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()

    # ----------------------------------------------------------- authorize
    def build_authorize_url(self, state: str | None = None) -> str:
        if not self.configured:
            raise OAuthError(
                "OAuth HeadHunter не настроен: задайте HH_CLIENT_ID, HH_CLIENT_SECRET и HH_REDIRECT_URI в .env."
            )
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
        }
        if state:
            params["state"] = state
        return f"{AUTHORIZE_URL}?{urlencode(params)}"

    # --------------------------------------------------------------- tokens
    @staticmethod
    def _extract_error(response: Any) -> tuple[str, str]:
        status = getattr(response, "status_code", 0)
        default_message = f"HTTP {status}"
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
                    item_code = str(item.get("type") or item.get("value") or "error")
                    description = str(item.get("description") or item.get("value") or "").strip()
                    if index == 0:
                        code = item_code
                    parts.append(f"{item_code}: {description}".strip(": ").strip())
            if parts:
                return code, "; ".join(parts)
        if payload.get("error_description") or payload.get("error"):
            code = str(payload.get("error") or "oauth_error")
            description = str(payload.get("error_description") or "").strip()
            return code, description or default_message
        return "http_error", default_message

    def _persist(self) -> None:
        if not self.persist or self.env_path is None:
            return
        update_env_file(
            {
                "HH_ACCESS_TOKEN": self.access_token,
                "HH_REFRESH_TOKEN": self.refresh_token,
                "HH_TOKEN_EXPIRES_AT": str(int(self.expires_at)) if self.expires_at else "",
            },
            self.env_path,
        )

    def _token_request(self, data: dict[str, str]) -> TokenPair:
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        try:
            response = self._session.post(
                TOKEN_URL, data=data, headers=headers, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise OAuthError(
                f"Сетевая ошибка при запросе токена HeadHunter: {type(exc).__name__}"
            ) from exc
        if getattr(response, "status_code", 0) != 200:
            code, description = self._extract_error(response)
            raise OAuthError(
                f"HeadHunter отклонил запрос токена (HTTP {getattr(response, 'status_code', 0)}): {description}",
                status_code=getattr(response, "status_code", None),
                error=code,
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise OAuthError("Некорректный JSON в ответе сервера токенов HeadHunter") from exc
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise OAuthError("В ответе HeadHunter отсутствует access_token")
        access_token = str(payload["access_token"])
        refresh_token = str(payload.get("refresh_token") or self.refresh_token or "")
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        expires_at = float(self._clock()) + expires_in if expires_in > 0 else 0.0
        pair = TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            expires_at=expires_at,
            token_type=str(payload.get("token_type") or "bearer"),
        )
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.expires_at = expires_at
        self._persist()
        logger.info("OAuth-токены HeadHunter обновлены (срок действия: %s сек.)", expires_in)
        return pair

    def exchange_code(self, code: str) -> TokenPair:
        """Обменять authorization_code на access/refresh токены (POST /token)."""
        if not self.configured:
            raise OAuthError(
                "OAuth HeadHunter не настроен: задайте HH_CLIENT_ID, HH_CLIENT_SECRET и HH_REDIRECT_URI в .env."
            )
        cleaned = (code or "").strip()
        if not cleaned:
            raise OAuthError("Пустой код авторизации.")
        data = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri,
            "code": cleaned,
        }
        return self._token_request(data)

    def refresh(self) -> TokenPair:
        """Обновить пару токенов по refresh_token."""
        if not self.refresh_token:
            raise OAuthError("Нет refresh_token — требуется повторная авторизация HeadHunter.")
        # По OpenAPI AuthRefreshToken принимает только grant_type и refresh_token.
        return self._token_request(
            {"grant_type": "refresh_token", "refresh_token": self.refresh_token}
        )

    def get_access_token(self) -> str:
        """Вернуть действующий access_token, при необходимости обновив его."""
        if self.refresh_token and self.expires_at:
            if self._clock() >= self.expires_at - _REFRESH_MARGIN_SECONDS:
                self.refresh()
        if not self.access_token:
            raise OAuthError(
                "Нет access_token HeadHunter — выполните авторизацию (python main.py --oauth-url)."
            )
        return self.access_token

    def invalidate(self) -> None:
        """Инвалидировать токен на стороне HH (DELETE /token) и очистить хранилище."""
        if self.access_token:
            headers = {
                "User-Agent": self.user_agent,
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json",
            }
            try:
                response = self._session.delete(TOKEN_URL, headers=headers, timeout=self.timeout)
                if getattr(response, "status_code", 0) not in (200, 204):
                    logger.warning(
                        "HeadHunter вернул HTTP %s при инвалидации токена",
                        getattr(response, "status_code", 0),
                    )
            except requests.RequestException as exc:
                logger.warning("Не удалось инвалидировать токен на стороне HH: %s", type(exc).__name__)
        self.access_token = ""
        self.refresh_token = ""
        self.expires_at = 0.0
        self._persist()
