from datetime import date, timedelta

import psycopg
import pytest

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.core.domain import DaySummary, Delivery, Prediction
from livraison_express.infrastructure.dev.in_memory_delivery_store import (
    InMemoryDeliveryStore,
    InMemoryRelayPosition,
)
from livraison_express.infrastructure.postgres import postgres_delivery_store
from livraison_express.infrastructure.postgres.postgres_delivery_store import (
    PostgresDeliveryStore,
    PostgresRelayPosition,
    create_schema,
)
from tests.erp_support import ORDER

# Contract tests: every implementation must pass all of them.
STORES = ["memory", pytest.param("postgres", marks=pytest.mark.postgres)]
TODAY = ORDER["order_date"]


@pytest.fixture(params=STORES)
def store(request):
    if request.param == "memory":
        return InMemoryDeliveryStore()
    return PostgresDeliveryStore(request.getfixturevalue("deliveries_dsn"))


@pytest.fixture(params=STORES)
def position(request):
    if request.param == "memory":
        return InMemoryRelayPosition()
    return PostgresRelayPosition(request.getfixturevalue("deliveries_dsn"))


def delivery(order_id: str, eligible: bool = True, day: date = TODAY, hour: int = 10) -> Delivery:
    return Delivery(
        order={**ORDER, "order_id": order_id, "order_date": day, "hour": hour},
        prediction=Prediction(
            express_eligible=eligible,
            decision="oui" if eligible else "non",
            probability=0.75,
            model_version="2.0.0",
            prediction_timestamp="2026-11-20T10:00:00+00:00",
        ),
    )


def test_a_delivery_is_read_back_unchanged(store):
    assert store.add(delivery("ERP-1")) is True

    assert store.for_day(TODAY) == [delivery("ERP-1")]


def test_the_same_order_twice_changes_nothing(store):
    store.add(delivery("ERP-1", eligible=True))
    store.set_prepared("ERP-1", True)

    assert store.add(delivery("ERP-1", eligible=False)) is False

    [stored] = store.for_day(TODAY)
    assert stored.prepared_at is not None  # the logistician's work is kept
    assert stored.prediction.express_eligible is True


def test_express_first_then_by_hour_then_by_id(store):
    store.add(delivery("ERP-1", eligible=False, hour=8))
    store.add(delivery("ERP-4", eligible=True, hour=9))
    store.add(delivery("ERP-3", eligible=True, hour=9))
    store.add(delivery("ERP-2", eligible=True, hour=12))

    assert [d.order_id for d in store.for_day(TODAY)] == ["ERP-3", "ERP-4", "ERP-2", "ERP-1"]


def test_days_latest_first_with_what_remains(store):
    tomorrow = TODAY + timedelta(days=1)
    store.add(delivery("ERP-1"))
    store.add(delivery("ERP-2"))
    store.add(delivery("ERP-3", day=tomorrow))
    store.set_prepared("ERP-1", True)

    assert store.days() == [DaySummary(tomorrow, 1, 1), DaySummary(TODAY, 2, 1)]
    assert [d.order_id for d in store.for_day(tomorrow)] == ["ERP-3"]


def test_prepared_can_be_undone_and_keeps_its_first_time(store):
    store.add(delivery("ERP-1"))

    assert store.set_prepared("ERP-1", True) is True
    first = store.for_day(TODAY)[0].prepared_at
    store.set_prepared("ERP-1", True)
    assert store.for_day(TODAY)[0].prepared_at == first

    store.set_prepared("ERP-1", False)
    assert store.for_day(TODAY)[0].prepared_at is None


def test_unknown_order_cannot_be_prepared(store):
    assert store.set_prepared("ERP-404", True) is False


def test_empty_store(store):
    assert store.days() == []
    assert store.for_day(TODAY) == []


def test_position_is_remembered(position):
    assert position.load() is None

    position.save("ERP-1")
    position.save("ERP-2")

    assert position.load() == "ERP-2"


@pytest.mark.postgres
def test_schema_can_be_created_again(deliveries_dsn):
    PostgresDeliveryStore(deliveries_dsn).add(delivery("ERP-1"))

    create_schema(deliveries_dsn)

    assert len(PostgresDeliveryStore(deliveries_dsn).for_day(TODAY)) == 1


def test_an_unreachable_database_is_a_temporary_failure():
    with pytest.raises(TemporaryFailure):
        PostgresDeliveryStore("postgresql://nobody@127.0.0.1:1/none").days()


@pytest.mark.postgres
@pytest.mark.parametrize("order_id", ["A\x00B", "".join(map(chr, range(0x4E00, 0x4E00 + 9000)))])
def test_a_value_the_database_can_never_store_is_not_temporary(deliveries_dsn, order_id):
    # Retried forever, it would block every order behind it.
    with pytest.raises(ValueError):
        PostgresDeliveryStore(deliveries_dsn).add(delivery(order_id))


@pytest.mark.postgres
def test_missing_tables_are_a_temporary_failure(postgres_dsn):
    with pytest.raises(TemporaryFailure):
        PostgresDeliveryStore(postgres_dsn).days()


@pytest.mark.postgres
def test_a_locked_table_is_a_temporary_failure(deliveries_dsn, monkeypatch):
    monkeypatch.setattr(postgres_delivery_store, "STATEMENT_TIMEOUT", "100ms")

    with psycopg.connect(deliveries_dsn) as blocker:
        blocker.execute("LOCK TABLE deliveries")
        with pytest.raises(TemporaryFailure):
            PostgresDeliveryStore(deliveries_dsn).days()
