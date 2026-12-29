from types import SimpleNamespace

import pytest

import halopy.api.paths as paths
from halopy.api.overrides import EXTRA_QUERY_PARAMS, RECORD_KEYS
from halopy.api.core import _get_records, list_record

PAGINATING_RESOURCE = SimpleNamespace(
    LIST=SimpleNamespace(query_params=["page_no", "page_size", "pageinate", "search"])
)
NON_PAGINATING_RESOURCE = SimpleNamespace(LIST=SimpleNamespace(query_params=["search"]))


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakePaginatedClient:
    """Serves `total` records, page_size at a time, like a real paginating Halo endpoint."""

    def __init__(self, total):
        self.total = total
        self.calls = []

    def list(self, resource, **kwargs):
        self.calls.append(dict(kwargs))
        page_no = kwargs["page_no"]
        page_size = kwargs["page_size"]
        start = (page_no - 1) * page_size
        end = start + page_size
        results = [{"id": i} for i in range(start, min(end, self.total))]
        return FakeResponse({"record_count": self.total, "results": results})


class FakeUnpaginatedClient:
    """Mimics an endpoint that doesn't support paging: always returns everything in one shot.

    `body` lets a test control the exact shape Halo hands back - usually a bare
    list, occasionally a single dict (one record, not a wrapped list).
    """

    def __init__(self, body):
        self.body = body
        self.calls = []

    def list(self, resource, **kwargs):
        self.calls.append(dict(kwargs))
        return FakeResponse(self.body)


# ---------------------------------------------------------------- _get_records

def test_get_records_finds_the_list_field():
    records, total = _get_records({"record_count": 2, "results": [{"id": 1}, {"id": 2}]})
    assert records == [{"id": 1}, {"id": 2}]
    assert total == 2


def test_get_records_handles_no_list_field():
    records, total = _get_records({"record_count": 0})
    assert records == []
    assert total == 0


# ---------------------------------------------------------------- list_record pagination

def test_explicit_page_no_makes_exactly_one_request():
    client = FakePaginatedClient(total=500)

    result = list_record(client, PAGINATING_RESOURCE, page_no=1, page_size=50)

    assert len(result) == 50
    assert len(client.calls) == 1


def test_omitted_page_no_loops_through_every_page():
    client = FakePaginatedClient(total=120)

    result = list_record(client, PAGINATING_RESOURCE, page_size=50)  # page_no defaults to None

    assert len(result) == 120
    assert len(client.calls) == 3  # 50 + 50 + 20


def test_page_no_zero_is_a_single_request_not_a_loop():
    # Regression test: page_no=0 used to be falsy and silently trigger the
    # fetch-everything loop. It must now be treated as an explicit page.
    client = FakePaginatedClient(total=500)

    result = list_record(client, PAGINATING_RESOURCE, page_no=0, page_size=50)

    assert len(client.calls) == 1
    assert client.calls[0]["page_no"] == 0


def test_non_paginating_endpoint_returns_the_bare_array_as_is():
    body = [{"id": i} for i in range(9000)]
    client = FakeUnpaginatedClient(body)

    result = list_record(client, NON_PAGINATING_RESOURCE, search="foo")

    assert result == body
    assert len(client.calls) == 1
    # pageinate/page_size/page_no are list_record's own params, not forwarded here
    assert client.calls[0] == {"search": "foo"}


def test_pageinate_false_returns_the_bare_array_as_is():
    body = [{"id": i} for i in range(10)]
    client = FakeUnpaginatedClient(body)

    result = list_record(client, PAGINATING_RESOURCE, pageinate=False)

    assert result == body
    assert len(client.calls) == 1


def test_non_paginating_single_dict_is_wrapped_as_one_record():
    # Halo's known exception: some non-paginating endpoints return one bare
    # record dict instead of a list. list_record() must still return a list.
    record = {"id": 1, "name": "only one"}
    client = FakeUnpaginatedClient(record)

    result = list_record(client, NON_PAGINATING_RESOURCE)

    assert result == [record]


def test_non_paginating_none_body_returns_empty_list():
    client = FakeUnpaginatedClient(None)

    result = list_record(client, NON_PAGINATING_RESOURCE)

    assert result == []


# ---------------------------------------------------------------- wrapped responses

RECORDS = [{"id": 1}, {"id": 2}]


def test_declared_key_wins_over_other_lists():
    body = {"record_count": 2, "columns": [{"name": "x"}], "tickets": RECORDS}

    assert list_record(FakeUnpaginatedClient(body), paths.Tickets, pageinate=False) == RECORDS
    assert list_record(FakeUnpaginatedClient(body), paths.Tickets, page_no=1) == RECORDS


def test_declared_key_unwraps_without_record_count():
    assert list_record(FakeUnpaginatedClient({"actions": RECORDS}), paths.Actions, ticket_id=1) == RECORDS


def test_declared_key_null_is_empty():
    body = {"record_count": 0, "tickets": None, "columns": [{"name": "x"}]}
    assert list_record(FakeUnpaginatedClient(body), paths.Tickets, pageinate=False) == []


def test_declared_key_missing_raises():
    body = {"record_count": 2, "something_else": RECORDS}
    with pytest.raises(ValueError, match="tickets"):
        list_record(FakeUnpaginatedClient(body), paths.Tickets, pageinate=False)


def test_undeclared_wrapper_with_one_list_is_unwrapped():
    body = {"record_count": 2, "results": RECORDS}
    assert list_record(FakeUnpaginatedClient(body), NON_PAGINATING_RESOURCE) == RECORDS


def test_undeclared_wrapper_with_several_lists_raises_unless_told():
    client = FakeUnpaginatedClient({"record_count": 2, "columns": [], "things": RECORDS})

    with pytest.raises(ValueError, match="columns.*things"):
        list_record(client, NON_PAGINATING_RESOURCE)
    assert list_record(client, NON_PAGINATING_RESOURCE, records_key="things") == RECORDS


def test_singleton_containing_a_list_is_still_one_record():
    record = {"id": 1, "allowed_ips": ["10.0.0.1"]}
    assert list_record(FakeUnpaginatedClient(record), NON_PAGINATING_RESOURCE) == [record]


def test_shortfall_is_logged_unless_count_was_requested(caplog):
    client = FakeUnpaginatedClient({"record_count": 9, "tickets": RECORDS})

    list_record(client, paths.Tickets, pageinate=False, count=2)
    assert caplog.records == []
    list_record(client, paths.Tickets, pageinate=False)
    assert "2 of 9" in caplog.text


# ---------------------------------------------------------------- overrides

def test_overrides_name_real_endpoints_and_are_applied():
    for name in RECORD_KEYS:
        assert hasattr(getattr(paths, name), "LIST")
    for (name, endpoint), params in EXTRA_QUERY_PARAMS.items():
        assert set(params) <= set(getattr(getattr(paths, name), endpoint).query_params)
