import pytest

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.abstractions.order_queue import OrderPublisher
from livraison_express.abstractions.order_repository import OrderPage
from livraison_express.core.learning.ml_predict import MLPredict
from livraison_express.core.streaming import DeliveryScorer, relay_new_orders
from livraison_express.infrastructure.dev.in_memory_delivery_store import (
    InMemoryDeliveryStore,
    InMemoryRelayPosition,
)
from livraison_express.infrastructure.dev.in_memory_order_repository import (
    InMemoryOrderRepository,
)
from tests.erp_support import ORDER


class FakePublisher(OrderPublisher):
    def __init__(self):
        self.published = []
        self.broken = False

    def publish(self, orders):
        if self.broken:
            raise TemporaryFailure("broker down")
        self.published += [order["order_id"] for order in orders]


class CrashingPosition(InMemoryRelayPosition):
    def save(self, order_id):
        raise RuntimeError("crash after publishing, before saving")


def erp(*ids):
    return InMemoryOrderRepository({**ORDER, "order_id": order_id} for order_id in ids)


def relay_until_idle(reader, publisher, position, limit=2):
    while relay_new_orders(reader, publisher, position, limit):
        pass


def test_first_run_skips_the_history():
    reader, publisher, position = erp("ERP-1", "ERP-2"), FakePublisher(), InMemoryRelayPosition()

    relay_until_idle(reader, publisher, position)
    reader.save({**ORDER, "order_id": "ERP-3"})
    relay_until_idle(reader, publisher, position)

    assert publisher.published == ["ERP-3"]


def test_first_run_on_an_empty_erp_waits_for_the_history():
    position = InMemoryRelayPosition()

    relay_until_idle(erp(), FakePublisher(), position)

    assert position.load() is None


def test_every_order_is_published_once_in_order():
    publisher, position = FakePublisher(), InMemoryRelayPosition("ERP-1")
    reader = erp("ERP-5", "ERP-2", "ERP-1", "ERP-4", "ERP-3")

    relay_until_idle(reader, publisher, position)
    relay_until_idle(reader, publisher, position)

    assert publisher.published == ["ERP-2", "ERP-3", "ERP-4", "ERP-5"]


def test_position_does_not_move_when_publishing_fails():
    publisher, position = FakePublisher(), InMemoryRelayPosition("ERP-1")
    reader = erp("ERP-1", "ERP-2")
    publisher.broken = True

    with pytest.raises(TemporaryFailure):
        relay_new_orders(reader, publisher, position, limit=2)
    publisher.broken = False
    relay_until_idle(reader, publisher, position)

    assert publisher.published == ["ERP-2"]


def test_crash_before_saving_the_position_repeats_but_never_loses(trained_model):
    reader, publisher = erp("ERP-1", "ERP-2"), FakePublisher()
    with pytest.raises(RuntimeError):
        relay_new_orders(reader, publisher, CrashingPosition("ERP-1"), limit=2)

    relay_until_idle(reader, publisher, InMemoryRelayPosition("ERP-1"))  # restart
    assert publisher.published == ["ERP-2", "ERP-2"]

    store = InMemoryDeliveryStore()
    scorer = DeliveryScorer(MLPredict(trained_model), store)
    for order_id in publisher.published:
        scorer.handle(reader.get(order_id))
    assert [d.order_id for d in store.for_day(ORDER["order_date"])] == ["ERP-2"]


def test_skipped_records_move_the_position_without_publishing():
    class OnlyBadRows(InMemoryOrderRepository):
        def get_after(self, order_id, limit):
            return OrderPage([], "ERP-9" if order_id < "ERP-9" else None)

    publisher, position = FakePublisher(), InMemoryRelayPosition("ERP-1")

    relay_until_idle(OnlyBadRows(), publisher, position)

    assert (publisher.published, position.load()) == ([], "ERP-9")


def test_scored_order_is_stored_with_the_models_prediction(trained_model):
    store, predictor = InMemoryDeliveryStore(), MLPredict(trained_model)

    DeliveryScorer(predictor, store).handle(ORDER)

    [delivery] = store.for_day(ORDER["order_date"])
    assert delivery.order == ORDER
    assert delivery.prediction.probability == predictor.predict_one(ORDER).probability
    assert delivery.prepared_at is None


@pytest.mark.parametrize("change", [{"weather": "hail"}, {"distance_km": "far"}])
def test_order_the_model_cannot_score_is_a_value_error(trained_model, change):
    store = InMemoryDeliveryStore()

    with pytest.raises(ValueError):
        DeliveryScorer(MLPredict(trained_model), store).handle({**ORDER, **change})

    assert store.days() == []


def test_order_with_a_missing_field_is_a_value_error(trained_model):
    order = {key: value for key, value in ORDER.items() if key != "distance_km"}

    with pytest.raises(ValueError, match="distance_km"):
        DeliveryScorer(MLPredict(trained_model), InMemoryDeliveryStore()).handle(order)


def test_unknown_preparation_time_is_imputed(trained_model):
    store = InMemoryDeliveryStore()

    DeliveryScorer(MLPredict(trained_model), store).handle({**ORDER, "preparation_time_min": None})

    assert len(store.for_day(ORDER["order_date"])) == 1
