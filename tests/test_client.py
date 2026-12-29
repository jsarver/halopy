import json
from types import SimpleNamespace

import pytest
import requests

from halopy import client as client_module
from halopy.api.paths import Endpoint
from halopy.client import HaloClient, MAX_RETRY_ATTEMPTS, _retry_after_seconds

TEST_ENDPOINT = Endpoint(path="/Test/{id}", method="GET", path_params=["id"])


def make_response(status_code, headers=None, json_body=None, reason="error"):
    resp = requests.Response()
    resp.status_code = status_code
    resp.reason = reason
    resp.headers.update(headers or {})
    resp._content = json.dumps(json_body).encode() if json_body is not None else b""
    return resp


class FakeSession:
    """Returns one canned response per call, in order; records every call made."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def request(self, method, url, params=None, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, params=params, kwargs=kwargs))
        return self._responses.pop(0)


def make_client(session):
    # Bypass __init__ (and its real login() call) entirely - request() only needs
    # self.config.base_url and self.session.
    client = HaloClient.__new__(HaloClient)
    client.config = SimpleNamespace(base_url="https://halo.test")
    client.session = session
    client.refresh_token = None
    return client


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    """Every test runs instantly; backoff delays are recorded instead of slept."""
    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


# ---------------------------------------------------------------- _retry_after_seconds

def test_retry_after_missing_header_returns_none():
    resp = make_response(429)
    assert _retry_after_seconds(resp) is None


def test_retry_after_numeric_seconds():
    resp = make_response(429, headers={"Retry-After": "2"})
    assert _retry_after_seconds(resp) == 2.0


def test_retry_after_http_date():
    resp = make_response(429, headers={"Retry-After": "Tue, 01 Jan 2030 00:00:00 GMT"})
    seconds = _retry_after_seconds(resp)
    assert seconds is not None and seconds > 0


def test_retry_after_garbage_returns_none():
    resp = make_response(429, headers={"Retry-After": "not-a-date"})
    assert _retry_after_seconds(resp) is None


# ---------------------------------------------------------------- request() retry behavior

def test_success_on_first_try_makes_one_call(no_real_sleep):
    session = FakeSession([make_response(200, json_body={"ok": True})])
    client = make_client(session)

    response = client.request(TEST_ENDPOINT, id=1)

    assert response.status_code == 200
    assert len(session.calls) == 1
    assert no_real_sleep == []


def test_429_honors_retry_after_then_succeeds(no_real_sleep):
    session = FakeSession([
        make_response(429, headers={"Retry-After": "3"}),
        make_response(200, json_body={"ok": True}),
    ])
    client = make_client(session)

    response = client.request(TEST_ENDPOINT, id=1)

    assert response.status_code == 200
    assert len(session.calls) == 2
    assert no_real_sleep == [3.0]


def test_429_falls_back_to_exponential_backoff(no_real_sleep):
    session = FakeSession([
        make_response(429),
        make_response(429),
        make_response(200, json_body={"ok": True}),
    ])
    client = make_client(session)

    response = client.request(TEST_ENDPOINT, id=1)

    assert response.status_code == 200
    assert len(session.calls) == 3
    assert no_real_sleep == [1.0, 2.0]  # BASE_BACKOFF_SECONDS * 2**attempt


def test_429_exhausts_retry_cap_then_raises(no_real_sleep):
    session = FakeSession([make_response(429) for _ in range(MAX_RETRY_ATTEMPTS + 1)])
    client = make_client(session)

    with pytest.raises(requests.exceptions.HTTPError):
        client.request(TEST_ENDPOINT, id=1)

    assert len(session.calls) == MAX_RETRY_ATTEMPTS + 1
    assert len(no_real_sleep) == MAX_RETRY_ATTEMPTS  # no sleep after the final attempt


def test_non_429_error_raises_immediately_without_retry(no_real_sleep):
    session = FakeSession([make_response(400, reason="Bad Request")])
    client = make_client(session)

    with pytest.raises(requests.exceptions.HTTPError):
        client.request(TEST_ENDPOINT, id=1)

    assert len(session.calls) == 1
    assert no_real_sleep == []


def test_create_raises_on_http_error(no_real_sleep):
    session = FakeSession([make_response(400, reason="Bad Request")])
    client = make_client(session)

    with pytest.raises(requests.exceptions.HTTPError):
        client.create(SimpleNamespace(CREATE=TEST_ENDPOINT), id=1)
