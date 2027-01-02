import json
import uuid

import pika
import pytest

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.infrastructure.rabbitmq.order_message import decode, encode
from livraison_express.infrastructure.rabbitmq.rabbitmq_order_queue import (
    DELIVERY_LIMIT,
    RabbitMqOrderConsumer,
    RabbitMqOrderPublisher,
    dead_letter_queue,
)
from tests.erp_support import ORDER

# ---------- message format, no broker needed ----------


def test_an_order_survives_the_trip():
    assert decode(encode(ORDER)) == ORDER


@pytest.mark.parametrize(
    "body",
    [
        b"Hello World!",
        b"\xff\xfe",
        b"[]",
        b"{}",
        json.dumps({"order_id": "X", "hour": 1}).encode(),
        json.dumps({"order_id": "X", "order_date": "yesterday", "hour": 1}).encode(),
        b"[" * 100_000,
        *(
            json.dumps(json.loads(encode(ORDER)) | change).encode()
            for change in (
                {"hour": 24},
                {"order_id": 3},
                {"order_id": "A\x00B"},
                {"order_id": "A" * 65},
                {"order_id": "\ud800"},
                {"distance_km": float("nan")},
                {"distance_km": float("inf")},
                {"distance_km": -5},
                {"distance_km": "5"},
                {"distance_km": None},
                {"distance_km": {}},
                {"day_of_week": 99},
                {"hour": 10**400},
                {"weather": ["normal"]},
                {"weather": "hail"},
            )
        ),
    ],
    ids=lambda body: body[:20].decode("ascii", "replace") if len(body) < 50 else None,
)
def test_a_body_that_is_not_an_order_is_a_value_error(body):
    with pytest.raises(ValueError):
        decode(body)


def test_unknown_fields_are_dropped():
    message = json.loads(encode(ORDER)) | {"note": "\x00"}

    assert decode(json.dumps(message).encode()) == ORDER


def test_an_unreachable_broker_is_a_temporary_failure():
    # The reason is never empty: pika's own logs are silenced.
    with pytest.raises(TemporaryFailure, match=r"RabbitMQ: \w+"):
        RabbitMqOrderPublisher("amqp://127.0.0.1:1/").publish([ORDER])


# ---------- against a broker ----------


class Stop(Exception):
    """Ends consume(), which runs forever. Like a crash: the current order is not acknowledged."""


@pytest.fixture
def broker(rabbitmq_url):
    """Connection URL, a queue name of its own, and a channel to look inside."""
    queue = f"test-{uuid.uuid4().hex[:12]}"
    connection = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))
    yield rabbitmq_url, queue, connection.channel()
    channel = connection.channel()
    channel.queue_delete(queue)
    channel.queue_delete(dead_letter_queue(queue))
    connection.close()


def orders(*ids):
    return [{**ORDER, "order_id": order_id} for order_id in ids]


def consume(broker, handle):
    url, queue, _ = broker
    with pytest.raises(Stop):
        RabbitMqOrderConsumer(url, queue, retry_seconds=0.01).consume(handle)


def handled_until(seen, last):
    """A handler that records the orders, and stops when `last` comes."""

    def handle(order):
        if order["order_id"] == last:
            raise Stop
        seen.append(order["order_id"])

    return handle


def dead_letters(broker, expected):
    _, queue, channel = broker
    found = []
    # The broker moves dead letters asynchronously: wait for each one, 5 s at most.
    for _, _, body in channel.consume(dead_letter_queue(queue), auto_ack=True, inactivity_timeout=5):
        if body is None:
            break
        found.append(body)
        if len(found) == expected:
            break
    channel.cancel()
    return found


@pytest.mark.rabbitmq
def test_orders_are_delivered_in_order_and_acknowledged(broker):
    url, queue, _ = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("ERP-1", "ERP-2", "END"))

    first, second = [], []
    consume(broker, handled_until(first, "END"))
    consume(broker, handled_until(second, "END"))

    assert first == ["ERP-1", "ERP-2"]
    assert second == []  # acknowledged: only END, which was not, comes back


@pytest.mark.rabbitmq
def test_an_order_being_processed_during_a_crash_comes_back(broker):
    url, queue, _ = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("ERP-1", "END"))

    consume(broker, handled_until([], "ERP-1"))  # crash on ERP-1
    seen = []
    consume(broker, handled_until(seen, "END"))

    assert seen == ["ERP-1"]


@pytest.mark.rabbitmq
def test_an_invalid_order_is_set_aside_and_the_next_ones_go_on(broker):
    url, queue, _ = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("BAD", "ERP-1", "END"))
    seen = []

    def handle(order):
        if order["order_id"] == "BAD":
            raise ValueError("unknown weather")
        handled_until(seen, "END")(order)

    consume(broker, handle)

    assert seen == ["ERP-1"]
    [body] = dead_letters(broker, expected=1)
    assert decode(body)["order_id"] == "BAD"


@pytest.mark.rabbitmq
def test_a_body_that_is_not_an_order_is_set_aside(broker):
    url, queue, channel = broker
    RabbitMqOrderPublisher(url, queue).publish([])  # creates the queues
    channel.basic_publish("", queue, b"Hello World!")
    RabbitMqOrderPublisher(url, queue).publish(orders("END"))

    consume(broker, handled_until([], "END"))

    assert dead_letters(broker, expected=1) == [b"Hello World!"]


@pytest.mark.rabbitmq
def test_a_temporary_failure_retries_the_same_order(broker):
    url, queue, _ = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("ERP-1", "END"))
    attempts = []

    def handle(order):
        if order["order_id"] == "END":
            raise Stop
        attempts.append(order["order_id"])
        # More failures than the delivery limit: waiting must not use it up.
        if len(attempts) <= DELIVERY_LIMIT + 2:
            raise TemporaryFailure("database down")

    consume(broker, handle)

    assert attempts == ["ERP-1"] * (DELIVERY_LIMIT + 3)


@pytest.mark.rabbitmq
def test_an_order_that_keeps_crashing_the_worker_is_set_aside(broker):
    url, queue, _ = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("CRASH", "ERP-1", "END"))
    attempts = 0

    def handle(order):
        assert order["order_id"] == "CRASH"
        nonlocal attempts
        attempts += 1
        raise Stop

    for _ in range(DELIVERY_LIMIT + 1):
        consume(broker, handle)

    [body] = dead_letters(broker, expected=1)
    assert decode(body)["order_id"] == "CRASH"
    assert attempts == DELIVERY_LIMIT + 1

    # Its neighbours are not set aside with it.
    seen = []
    consume(broker, handled_until(seen, "END"))
    assert seen == ["ERP-1"]


@pytest.mark.rabbitmq
def test_a_page_that_cannot_be_encoded_is_not_half_sent(broker):
    url, queue, channel = broker
    publisher = RabbitMqOrderPublisher(url, queue)
    publisher.publish([])  # creates the queues

    with pytest.raises(ValueError):
        publisher.publish([ORDER, {**ORDER, "distance_km": float("nan")}])

    assert channel.queue_declare(queue, passive=True).method.message_count == 0


@pytest.mark.rabbitmq
def test_a_consumer_cancelled_by_the_broker_is_a_temporary_failure(broker):
    url, queue, channel = broker
    RabbitMqOrderPublisher(url, queue).publish(orders("ERP-1"))

    def handle(order):
        channel.queue_delete(queue)  # the broker cancels the consumer

    with pytest.raises(TemporaryFailure, match="cancelled"):
        RabbitMqOrderConsumer(url, queue).consume(handle)


@pytest.mark.rabbitmq
def test_looking_at_a_dead_letter_many_times_does_not_delete_it(broker):
    url, queue, channel = broker
    RabbitMqOrderPublisher(url, queue).publish([])
    channel.basic_publish("", dead_letter_queue(queue), b"bad")

    for _ in range(25):  # RabbitMQ's default limit is 20
        while (got := channel.basic_get(dead_letter_queue(queue)))[0] is None:
            channel.connection.sleep(0.02)
        channel.basic_reject(got[0].delivery_tag, requeue=True)

    assert dead_letters(broker, expected=1) == [b"bad"]
