import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.dashboard.app import _events, create_dashboard
from livraison_express.infrastructure.dev.in_memory_delivery_store import InMemoryDeliveryStore
from tests.test_delivery_store import TODAY, delivery

CLICK = {"X-Requested-With": "dashboard"}


@pytest.fixture
def store():
    store = InMemoryDeliveryStore()
    store.add(delivery("ERP-1", eligible=False))
    store.add(delivery("ERP-2", eligible=True))
    return store


@pytest.fixture
def client(store):
    return TestClient(create_dashboard(store, password=None))


class BrokenStore(InMemoryDeliveryStore):
    def days(self):
        raise TemporaryFailure("connection refused to deliveries-db")


def test_page_is_served_with_a_content_security_policy(client):
    response = client.get("/")

    assert response.status_code == 200
    assert "Livraisons à préparer" in response.text
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_latest_day_is_shown_by_default_express_first(client):
    body = client.get("/deliveries").json()

    assert body["day"] == TODAY.isoformat()
    assert body["days"] == [{"day": TODAY.isoformat(), "total": 2, "to_prepare": 2}]
    assert [d["order_id"] for d in body["deliveries"]] == ["ERP-2", "ERP-1"]


def test_no_delivery_yet():
    client = TestClient(create_dashboard(InMemoryDeliveryStore(), password=None))

    assert client.get("/deliveries").json() == {"day": None, "days": [], "deliveries": []}


def test_marking_a_delivery_as_prepared_and_undoing_it(client, store):
    url = "/deliveries/ERP-1/prepared"

    assert client.put(url, json={"prepared": True}, headers=CLICK).status_code == 204
    assert store.days()[0].to_prepare == 1

    assert client.put(url, json={"prepared": False}, headers=CLICK).status_code == 204
    assert store.days()[0].to_prepare == 2


def test_unknown_order_is_a_404(client):
    response = client.put("/deliveries/X/prepared", json={"prepared": True}, headers=CLICK)

    assert response.status_code == 404


def test_a_click_from_another_site_is_refused(client, store):
    # Without the header that only the page's own script can add.
    response = client.put("/deliveries/ERP-1/prepared", json={"prepared": True})

    assert response.status_code == 422
    assert store.days()[0].to_prepare == 2


@pytest.mark.parametrize("path", ["/", "/deliveries", "/events"])
def test_password_protects_every_page(store, path):
    client = TestClient(create_dashboard(store, password="open-sesame"))

    assert client.get(path).status_code == 401
    assert client.get(path, auth=("x", "wrong")).status_code == 401


def test_password_protects_the_clicks_and_opens_the_page(store):
    client = TestClient(create_dashboard(store, password="open-sesame"))
    url = "/deliveries/ERP-1/prepared"

    assert client.put(url, json={"prepared": True}, headers=CLICK).status_code == 401
    assert client.get("/", auth=("anyone", "open-sesame")).status_code == 200
    assert client.get("/health").status_code == 200


def test_unreachable_database_is_a_503_without_details():
    client = TestClient(create_dashboard(BrokenStore(), password=None))

    for path in ("/deliveries", "/health/ready"):
        response = client.get(path)
        assert response.status_code == 503
        assert "deliveries-db" not in response.text
    assert client.get("/health").status_code == 200


def test_an_event_is_sent_only_when_something_changes(store):
    async def scenario():
        events = _events(store, None, refresh=0.01)
        first = await anext(events)
        pending = asyncio.ensure_future(anext(events))
        await asyncio.sleep(0.1)
        assert not pending.done()  # nothing changed: nothing sent

        store.set_prepared("ERP-2", True)
        second = await asyncio.wait_for(pending, timeout=2)
        await events.aclose()
        return first, second

    first, second = asyncio.run(scenario())

    assert first.startswith("data: ") and first.endswith("\n\n")
    assert json.loads(first[6:])["deliveries"][0]["prepared_at"] is None
    assert json.loads(second[6:])["deliveries"][0]["prepared_at"] is not None


def test_the_page_is_told_when_the_database_is_unreachable():
    event = asyncio.run(anext(_events(BrokenStore(), None, refresh=0.01)))

    assert event.startswith("event: unavailable\n")


def test_an_impossible_order_id_is_refused(client):
    response = client.put("/deliveries/a%00b/prepared", json={"prepared": True}, headers=CLICK)

    assert response.status_code == 422
