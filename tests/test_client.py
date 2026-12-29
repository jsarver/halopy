import json
import logging
import threading
from types import SimpleNamespace

import pytest
import requests

from halopy import client as client_module
from halopy.api.paths import Agent, Automation, Endpoint, Field
from halopy.client import DEFAULT_TIMEOUT, HaloClient, MAX_RETRY_ATTEMPTS, _retry_after_seconds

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
        self.headers = {"Authorization": "Bearer old"}

    def request(self, method, url, params=None, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, params=params, kwargs=kwargs))
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_client(session):
    # Bypass __init__ (and its real login() call) entirely - request() only needs
    # self.config.base_url and self.session.
    client = HaloClient.__new__(HaloClient)
    client.config = SimpleNamespace(base_url="https://halo.test")
    client.session = session
    client.refresh_token = None
    client._login_lock = threading.Lock()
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


# ---------------------------------------------------------------- expired logins

def fake_login(client):
    """Replace login() with one that just swaps the token; returns the list of calls."""
    logins = []

    def login():
        logins.append(1)
        client.session.headers["Authorization"] = "Bearer new"

    client.login = login
    return logins


def test_401_logs_in_again_and_retries_once():
    client = make_client(FakeSession([make_response(401), make_response(200, json_body={"ok": True})]))
    logins = fake_login(client)

    assert client.request(TEST_ENDPOINT, id=1).status_code == 200
    assert len(logins) == 1
    assert len(client.session.calls) == 2


def test_second_401_raises():
    client = make_client(FakeSession([make_response(401), make_response(401)]))
    logins = fake_login(client)

    with pytest.raises(requests.exceptions.HTTPError):
        client.request(TEST_ENDPOINT, id=1)

    assert len(logins) == 1
    assert len(client.session.calls) == 2


def test_no_second_login_if_another_thread_already_renewed():
    client = make_client(FakeSession([]))
    logins = fake_login(client)

    client._renew_login("Bearer old")
    client._renew_login("Bearer old")  # a second thread, rejected with the same old token

    assert len(logins) == 1


def test_failed_relogin_raises_the_login_error():
    client = make_client(FakeSession([make_response(401)]))
    client.session.post = lambda *a, **k: make_response(400, reason="bad login")
    client.config = SimpleNamespace(base_url="https://halo.test", client_id="a", client_secret="b",
                                    scope="all", grant_type="client_credentials")

    with pytest.raises(requests.exceptions.HTTPError) as e:
        client.request(TEST_ENDPOINT, id=1)

    assert e.value.response.status_code == 400


def test_login_drops_the_old_token_and_has_a_timeout():
    client = make_client(FakeSession([]))
    client.config = SimpleNamespace(base_url="https://halo.test", client_id="a", client_secret="b",
                                    scope="all", grant_type="client_credentials")
    sent = {}

    def post(url, **kwargs):
        sent.update(kwargs)
        return make_response(200, json_body={"access_token": "new"})

    client.session.post = post
    client.login()

    assert sent["headers"] == {"Authorization": None}
    assert sent["timeout"] == DEFAULT_TIMEOUT
    assert client.session.headers["Authorization"] == "Bearer new"


@pytest.mark.parametrize("status", [401, 429])
def test_file_uploads_are_not_resent(status, no_real_sleep):
    # The first attempt reads the file to the end, so a retry would upload nothing
    client = make_client(FakeSession([make_response(status)]))

    with pytest.raises(requests.exceptions.HTTPError):
        client.request(TEST_ENDPOINT, id=1, files={"f": object()})

    assert len(client.session.calls) == 1


# ---------------------------------------------------------------- timeouts

def test_default_timeout_and_override():
    client = make_client(FakeSession([make_response(200), make_response(200)]))

    client.request(TEST_ENDPOINT, id=1)
    client.request(TEST_ENDPOINT, id=1, timeout=5)

    assert [c.kwargs["timeout"] for c in client.session.calls] == [DEFAULT_TIMEOUT, 5]


def test_timed_out_post_is_sent_once():
    client = make_client(FakeSession([requests.exceptions.ReadTimeout("slow")]))

    with pytest.raises(requests.exceptions.ReadTimeout):
        client.create(Agent, json=[{"id": 1}])

    assert len(client.session.calls) == 1


# ---------------------------------------------------------------- parameters

@pytest.mark.parametrize("name", ["excludeAgent", "excludeagent"])
def test_mixed_case_query_param_uses_the_spec_spelling(name, caplog):
    client = make_client(FakeSession([make_response(200)]))

    client.list(Agent, **{name: 5})

    assert client.session.calls[0].params == {"excludeAgent": 5}
    assert caplog.records == []


def test_mixed_case_path_param():
    client = make_client(FakeSession([make_response(200)]))

    client.request(Automation.CREATE_POST, runbookid=7.0)

    assert client.session.calls[0].url.endswith("/Automation/7")


def test_undeclared_param_is_sent_with_a_warning(caplog):
    client = make_client(FakeSession([make_response(200)]))

    client.request(TEST_ENDPOINT, id=1, not_in_spec=True)

    assert client.session.calls[0].params == {"not_in_spec": True}
    assert "not_in_spec" in caplog.text


def test_override_param_is_sent_without_a_warning(caplog):
    client = make_client(FakeSession([make_response(200)]))

    client.get(Field, id=1, getlookupvalues=True)

    assert client.session.calls[0].params == {"getlookupvalues": True}
    assert caplog.records == []


def test_requests_options_are_not_sent_as_query_params():
    client = make_client(FakeSession([make_response(200)]))

    client.request(TEST_ENDPOINT, id=1, json=[1], verify=False)

    call = client.session.calls[0]
    assert call.params == {}
    assert call.kwargs["json"] == [1] and call.kwargs["verify"] is False


# ---------------------------------------------------------------- logging

def test_response_body_is_only_logged_at_debug(caplog):
    client = make_client(FakeSession([make_response(400, json_body={"customer": "secret"})]))

    with caplog.at_level(logging.DEBUG), pytest.raises(requests.exceptions.HTTPError):
        client.request(TEST_ENDPOINT, id=1)

    assert [r.levelname for r in caplog.records if "secret" in r.getMessage()] == ["DEBUG"]
