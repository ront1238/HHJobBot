"""Тесты официального отправителя откликов HeadHunter (без сети)."""

import pytest
import requests

from hh.applications import API_BASE_URL, OfficialHHApplicationSender
from hh.oauth import OAuthError
from tests.helpers import FakeResponse, FakeSession

APPLY_URL = API_BASE_URL + "/negotiations"


def _sender(session, token="access-token-123456", token_provider=None):
    provider = token_provider if token_provider is not None else (lambda: token)
    return OfficialHHApplicationSender(
        provider, "HHJobBot/1.0", session=session, timeout=15.0
    )


def test_send_success_confirmed_by_201():
    session = FakeSession([FakeResponse(201, headers={"Location": "/negotiations/555"})])
    sender = _sender(session)
    result = sender.send("123456", "resume-abc", "Здравствуйте! Текст письма.")
    assert result.success is True
    assert result.outcome == "success"
    assert result.status_code == 201
    assert result.negotiation_url == "https://api.hh.ru/negotiations/555"

    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == APPLY_URL
    assert call["allow_redirects"] is False
    assert call["timeout"] == 15.0
    assert call["headers"]["Authorization"] == "Bearer access-token-123456"
    assert call["headers"]["User-Agent"] == "HHJobBot/1.0"
    files = call["files"]
    assert files["vacancy_id"] == (None, "123456")
    assert files["resume_id"] == (None, "resume-abc")
    assert files["message"] == (None, "Здравствуйте! Текст письма.")


def test_send_success_without_location():
    session = FakeSession([FakeResponse(201)])
    result = _sender(session).send("1", "2", "text")
    assert result.success is True
    assert result.negotiation_url is None


def test_send_direct_vacancy_303_is_not_success():
    session = FakeSession(
        [FakeResponse(303, headers={"Location": "https://employer.example/respond/42"})]
    )
    result = _sender(session).send("1", "2", "text")
    assert result.success is False
    assert result.outcome == "direct"
    assert result.direct is True
    assert result.status_code == 303
    assert result.external_url == "https://employer.example/respond/42"
    assert result.retryable is False


@pytest.mark.parametrize(
    "status, payload, expected_code",
    [
        (400, {"errors": [{"type": "already_responded", "description": "Вы уже откликались"}]}, "already_responded"),
        (403, {"errors": [{"type": "forbidden", "value": "already responded"}]}, "forbidden"),
        (400, {"errors": [{"type": "limit_exceeded", "description": "Дневной лимит"}]}, "limit_exceeded"),
        (409, {"errors": [{"type": "conflict", "description": "Конфликт"}]}, "conflict"),
    ],
)
def test_send_error_responses_are_not_success(status, payload, expected_code):
    session = FakeSession([FakeResponse(status, json_data=payload)])
    result = _sender(session).send("1", "2", "text")
    assert result.success is False
    assert result.outcome == "error"
    assert result.status_code == status
    assert result.error_code == expected_code
    assert result.retryable is False
    assert result.error_message
    assert "access-token-123456" not in (result.error_message or "")


def test_send_429_and_5xx_are_retryable_errors():
    for status in (429, 500, 502, 503, 504):
        session = FakeSession([FakeResponse(status, text="<html>error</html>")])
        result = _sender(session).send("1", "2", "text")
        assert result.success is False
        assert result.retryable is True
        assert result.status_code == status


def test_send_unauthorized_is_not_retryable_but_marks_code():
    session = FakeSession([FakeResponse(401, json_data={"errors": [{"type": "oauth_error"}]})])
    result = _sender(session).send("1", "2", "text")
    assert result.success is False
    assert result.error_code == "unauthorized"
    assert result.retryable is False


def test_send_network_error_is_retryable():
    session = FakeSession(exc=requests.ConnectionError("reset"))
    result = _sender(session).send("1", "2", "text")
    assert result.success is False
    assert result.error_code == "network_error"
    assert result.retryable is True
    assert "ConnectionError" in (result.error_message or "")


def test_send_without_token_makes_no_request():
    session = FakeSession([])
    result = _sender(session, token="").send("1", "2", "text")
    assert result.success is False
    assert result.error_code == "auth_error"
    assert session.calls == []


def test_send_token_provider_error_makes_no_request():
    def broken_provider():
        raise OAuthError("Нет refresh_token")

    session = FakeSession([])
    result = _sender(session, token_provider=broken_provider).send("1", "2", "text")
    assert result.success is False
    assert result.error_code == "auth_error"
    assert "Нет refresh_token" in (result.error_message or "")
    assert session.calls == []


def test_error_description_is_extracted_from_oauth_style_payload():
    session = FakeSession(
        [FakeResponse(400, json_data={"error": "invalid_request", "error_description": "bad resume"})]
    )
    result = _sender(session).send("1", "2", "text")
    assert result.error_code == "invalid_request"
    assert result.error_message == "bad resume"
