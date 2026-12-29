"""Тесты RSS-клиента: параметры запроса, ретраи, запрет обхода ограничений."""

from pathlib import Path

import pytest
import requests

from hh.rss_search import HHRSSClient, HHSearchError, RSS_URL
from tests.helpers import FakeResponse, FakeSession

FIXTURES = Path(__file__).parent / "fixtures"


def _xml() -> str:
    return (FIXTURES / "rss_sample.xml").read_text(encoding="utf-8")


def test_build_params_only_supported_fields():
    remote = HHRSSClient.build_params("системный администратор", "113", remote=True)
    assert remote == {
        "text": "системный администратор",
        "area": "113",
        "order_by": "publication_time",
        "schedule": "remote",
    }
    # Параметры, которые RSS игнорирует (salary, currency, per_page, page), не отправляются.
    for ignored in ("salary", "currency", "per_page", "page", "only_with_salary"):
        assert ignored not in remote

    office = HHRSSClient.build_params("модератор", "39", remote=False)
    assert office["area"] == "39"
    assert "schedule" not in office
    assert office["order_by"] == "publication_time"


def test_search_success_parses_vacancies():
    session = FakeSession([FakeResponse(200, _xml())])
    client = HHRSSClient("HHJobBot/1.0", session=session, delay_seconds=0)
    vacancies = client.search("специалист поддержки", "113", remote=True)
    assert len(vacancies) == 4
    call = session.calls[0]
    assert call["url"] == RSS_URL
    assert call["params"]["text"] == "специалист поддержки"
    assert call["params"]["schedule"] == "remote"
    assert call["headers"]["User-Agent"] == "HHJobBot/1.0"
    assert call["timeout"] == 30.0


def test_search_403_does_not_retry_or_bypass():
    session = FakeSession([FakeResponse(403, "forbidden")])
    client = HHRSSClient("HHJobBot/1.0", session=session, delay_seconds=0, max_retries=2)
    with pytest.raises(HHSearchError) as exc_info:
        client.search("тест", "113")
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "forbidden"
    assert len(session.calls) == 1  # никаких обходов и повторов при 403


def test_search_429_retries_once_with_backoff():
    sleeps: list[float] = []
    session = FakeSession([FakeResponse(429, "", {"Retry-After": "3"}), FakeResponse(200, _xml())])
    client = HHRSSClient(
        "HHJobBot/1.0",
        session=session,
        delay_seconds=0,
        sleep=sleeps.append,
        max_retries=1,
        retry_backoff=1.0,
    )
    vacancies = client.search("тест", "113")
    assert len(vacancies) == 4
    assert len(session.calls) == 2
    assert sleeps == [3.0]


def test_search_429_after_retries_raises():
    session = FakeSession([FakeResponse(429, ""), FakeResponse(429, "")])
    client = HHRSSClient(
        "HHJobBot/1.0", session=session, delay_seconds=0, sleep=lambda _: None, max_retries=1
    )
    with pytest.raises(HHSearchError) as exc_info:
        client.search("тест", "113")
    assert exc_info.value.code == "rate_limited"
    assert exc_info.value.retryable is True
    assert len(session.calls) == 2


def test_search_network_error_retries_then_raises():
    session = FakeSession(
        responses=[], exc=requests.ConnectionError("boom")
    )
    client = HHRSSClient(
        "HHJobBot/1.0", session=session, delay_seconds=0, sleep=lambda _: None, max_retries=1
    )
    # FakeSession с exc всегда бросает исключение, поэтому после retry будет ошибка.
    with pytest.raises(HHSearchError) as exc_info:
        client.search("тест", "113")
    assert exc_info.value.code == "network_error"
    assert len(session.calls) == 2


def test_search_parse_error():
    session = FakeSession([FakeResponse(200, "<html>not rss</html>")])
    client = HHRSSClient("HHJobBot/1.0", session=session, delay_seconds=0)
    with pytest.raises(HHSearchError) as exc_info:
        client.search("тест", "113")
    assert exc_info.value.code == "parse_error"


def test_throttle_sleeps_between_requests():
    sleeps: list[float] = []
    clock = {"now": 100.0}

    def fake_monotonic() -> float:
        return clock["now"]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    session = FakeSession([FakeResponse(200, _xml()), FakeResponse(200, _xml())])
    client = HHRSSClient(
        "HHJobBot/1.0",
        session=session,
        delay_seconds=1.5,
        sleep=fake_sleep,
        monotonic=fake_monotonic,
    )
    client.search("a", "113")
    clock["now"] += 0.5
    client.search("b", "113")
    assert sleeps == [1.0]  # 1.5 - 0.5
    assert len(session.calls) == 2


def test_close_is_safe():
    session = FakeSession([])
    client = HHRSSClient("HHJobBot/1.0", session=session, delay_seconds=0)
    client.close()
