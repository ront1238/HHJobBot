"""Тесты OAuth-менеджера HeadHunter (без сети)."""

import pytest
import requests

from hh.oauth import AUTHORIZE_URL, TOKEN_URL, HHOAuthManager, OAuthError
from tests.helpers import FakeResponse, FakeSession

CLIENT_ID = "client-id-123"
CLIENT_SECRET = "super-secret-value-456"
REDIRECT_URI = "https://example.test/oauth"


def _manager(session, tmp_path=None, **kwargs):
    defaults = dict(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        user_agent="HHJobBot/1.0",
        session=session,
        clock=lambda: 1000.0,
        persist=tmp_path is not None,
        env_path=(tmp_path / ".env") if tmp_path is not None else None,
    )
    defaults.update(kwargs)
    return HHOAuthManager(**defaults)


def test_build_authorize_url_requires_configuration():
    manager = HHOAuthManager(client_id="", client_secret="", redirect_uri="")
    with pytest.raises(OAuthError):
        manager.build_authorize_url()


def test_build_authorize_url_contains_required_params():
    manager = _manager(FakeSession([]))
    url = manager.build_authorize_url(state="xyz")
    assert url.startswith(AUTHORIZE_URL + "?")
    assert "response_type=code" in url
    assert f"client_id={CLIENT_ID}" in url
    assert "redirect_uri=https%3A%2F%2Fexample.test%2Foauth" in url
    assert "state=xyz" in url
    assert CLIENT_SECRET not in url  # секрет не попадает в URL


def test_exchange_code_success_saves_tokens_to_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\nTELEGRAM_BOT_TOKEN=123:abc\nHH_ACCESS_TOKEN=\nHH_REFRESH_TOKEN=\n",
        encoding="utf-8",
    )
    session = FakeSession(
        [
            FakeResponse(
                200,
                json_data={
                    "access_token": "access-token-abcdef",
                    "refresh_token": "refresh-token-abcdef",
                    "expires_in": 1209600,
                    "token_type": "bearer",
                },
            )
        ]
    )
    manager = _manager(session, tmp_path=tmp_path)
    pair = manager.exchange_code("CODE-123")

    assert pair.access_token == "access-token-abcdef"
    assert pair.refresh_token == "refresh-token-abcdef"
    assert pair.expires_in == 1209600
    assert pair.expires_at == 1000.0 + 1209600
    assert manager.has_access_token and manager.has_refresh_token
    assert manager.token_ready is True

    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == TOKEN_URL
    assert call["data"] == {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "redirect_uri": REDIRECT_URI,
        "code": "CODE-123",
    }
    assert call["headers"]["User-Agent"] == "HHJobBot/1.0"

    content = env_file.read_text(encoding="utf-8")
    assert "TELEGRAM_BOT_TOKEN=123:abc" in content
    assert "# comment" in content
    assert "HH_ACCESS_TOKEN=access-token-abcdef" in content
    assert "HH_REFRESH_TOKEN=refresh-token-abcdef" in content
    assert f"HH_TOKEN_EXPIRES_AT={int(1000.0 + 1209600)}" in content


def test_exchange_code_error_does_not_leak_secrets():
    session = FakeSession(
        [
            FakeResponse(
                400,
                json_data={"error": "invalid_request", "error_description": "code expired"},
            )
        ]
    )
    manager = _manager(session)
    with pytest.raises(OAuthError) as exc_info:
        manager.exchange_code("bad")
    message = str(exc_info.value)
    assert "code expired" in message
    assert exc_info.value.status_code == 400
    assert CLIENT_SECRET not in message
    assert manager.has_access_token is False


def test_exchange_code_empty_code_rejected_without_request():
    session = FakeSession([])
    manager = _manager(session)
    with pytest.raises(OAuthError):
        manager.exchange_code("   ")
    assert session.calls == []


def test_exchange_code_network_error():
    session = FakeSession(exc=requests.Timeout("slow"))
    manager = _manager(session)
    with pytest.raises(OAuthError) as exc_info:
        manager.exchange_code("CODE")
    assert "Timeout" in str(exc_info.value)


def test_refresh_sends_only_grant_type_and_refresh_token(tmp_path):
    session = FakeSession(
        [
            FakeResponse(
                200,
                json_data={
                    "access_token": "new-access-123456",
                    "refresh_token": "new-refresh-123456",
                    "expires_in": 1209600,
                },
            )
        ]
    )
    manager = _manager(session, tmp_path=tmp_path, refresh_token="old-refresh-123456")
    pair = manager.refresh()
    assert pair.access_token == "new-access-123456"
    assert pair.refresh_token == "new-refresh-123456"
    call = session.calls[0]
    assert call["data"] == {"grant_type": "refresh_token", "refresh_token": "old-refresh-123456"}
    content = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "HH_ACCESS_TOKEN=new-access-123456" in content
    assert "HH_REFRESH_TOKEN=new-refresh-123456" in content


def test_refresh_without_refresh_token_raises():
    manager = _manager(FakeSession([]))
    with pytest.raises(OAuthError):
        manager.refresh()


def test_get_access_token_refreshes_when_expiring():
    session = FakeSession(
        [
            FakeResponse(
                200,
                json_data={"access_token": "fresh-token-123456", "refresh_token": "fresh-refresh", "expires_in": 100000},
            )
        ]
    )
    manager = _manager(
        session,
        access_token="old-token-123456",
        refresh_token="old-refresh-123456",
        expires_at=1000.0 + 3600,  # истекает менее чем через сутки
    )
    assert manager.get_access_token() == "fresh-token-123456"
    assert len(session.calls) == 1


def test_get_access_token_does_not_refresh_when_valid():
    session = FakeSession([])
    manager = _manager(
        session,
        access_token="valid-token-123456",
        refresh_token="valid-refresh",
        expires_at=1000.0 + 5 * 86400,
    )
    assert manager.get_access_token() == "valid-token-123456"
    assert session.calls == []


def test_get_access_token_without_token_raises():
    manager = _manager(FakeSession([]))
    with pytest.raises(OAuthError):
        manager.get_access_token()


def test_invalidate_calls_delete_and_clears_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "HH_ACCESS_TOKEN=token-to-clear\nHH_REFRESH_TOKEN=refresh-to-clear\nOTHER=1\n",
        encoding="utf-8",
    )
    session = FakeSession([FakeResponse(204)])
    manager = _manager(
        session, tmp_path=tmp_path, access_token="token-to-clear", refresh_token="refresh-to-clear"
    )
    manager.invalidate()
    assert manager.has_access_token is False
    assert manager.has_refresh_token is False
    call = session.calls[0]
    assert call["method"] == "DELETE"
    assert call["url"] == TOKEN_URL
    assert call["headers"]["Authorization"] == "Bearer token-to-clear"
    content = env_file.read_text(encoding="utf-8")
    assert "HH_ACCESS_TOKEN=\n" in content
    assert "HH_REFRESH_TOKEN=\n" in content
    assert "OTHER=1" in content


def test_readiness_flags():
    manager = _manager(FakeSession([]), refresh_token="r")
    assert manager.readiness() == {
        "oauth_configured": True,
        "has_access_token": False,
        "has_refresh_token": True,
        "token_ready": True,
    }
