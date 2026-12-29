import pytest

from halopy.operations.agents import get_agentlist
from halopy.operations.ticket import list_tickets


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeAgentClient:
    def __init__(self, total):
        self.total = total

    def list(self, resource, page_no, page_size, **kwargs):
        start = (page_no - 1) * page_size
        ids = range(start, min(start + page_size, self.total))
        return FakeResponse({"record_count": self.total, "results": [{"id": i} for i in ids]})


@pytest.mark.parametrize("total", [0, 20, 50, 60, 120, 130])
def test_get_agentlist_returns_every_agent(total):
    # Regression: the page count used to round down, dropping a short last page
    assert [a["id"] for a in get_agentlist(FakeAgentClient(total))] == list(range(total))


def test_list_tickets_unwraps_records_by_default():
    class Client:
        def list(self, resource, **kwargs):
            return FakeResponse({"record_count": 1, "tickets": [{"id": 7}], "columns": []})

    assert list_tickets(Client()) == [{"id": 7}]
