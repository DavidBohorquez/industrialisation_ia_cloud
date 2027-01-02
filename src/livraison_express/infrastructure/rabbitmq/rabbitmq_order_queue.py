"""Orders through RabbitMQ: one durable queue, one consumer per order, one dead-letter queue.

            publish + confirm                deliver                 ack
    relay ───────────────────► orders.to-score ──────► worker ───────────────► deleted
                                     │
                                     └─ reject, or too many crashes ─► orders.to-score.dead
"""

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import pika
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import AMQPError

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.abstractions.order_queue import OrderConsumer, OrderHandler, OrderPublisher
from livraison_express.infrastructure.rabbitmq.order_message import decode, encode

logger = logging.getLogger(__name__)

QUEUE = "orders.to-score"
RETRY_SECONDS = 5
# One unacknowledged order at a time. When a worker dies, RabbitMQ raises the delivery count of
# every order it was holding: with more, a crashing order would take its neighbours with it to
# the dead-letter queue. Scoring takes milliseconds, so waiting for each ack costs little.
PREFETCH = 1
# An order whose processing crashes the worker this many times is set aside.
DELIVERY_LIMIT = 5


def dead_letter_queue(queue: str) -> str:
    return f"{queue}.dead"


@contextmanager
def _channel(url: str, queue: str) -> Iterator[BlockingChannel]:
    connection = None
    try:
        connection = pika.BlockingConnection(pika.URLParameters(url))
        channel = connection.channel()
        # Declared by both sides with the same arguments: whichever starts first creates them.
        # Quorum queues are always durable: messages survive a broker restart.
        channel.queue_declare(
            dead_letter_queue(queue),
            durable=True,
            # -1: no limit. By default RabbitMQ deletes a message returned 20 times, and looking
            # at a queue from the management UI returns its messages.
            arguments={"x-queue-type": "quorum", "x-delivery-limit": -1},
        )
        channel.queue_declare(
            queue,
            durable=True,
            arguments={
                "x-queue-type": "quorum",
                "x-delivery-limit": DELIVERY_LIMIT,
                # "" = the default exchange: it routes to the queue named by the routing key.
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": dead_letter_queue(queue),
                # Removed from this queue only once the dead-letter queue has confirmed it.
                "x-dead-letter-strategy": "at-least-once",
                "x-overflow": "reject-publish",
            },
        )
        yield channel
    # OSError: the broker's host name does not resolve, for example while it restarts.
    except (AMQPError, OSError) as error:
        raise TemporaryFailure(f"RabbitMQ: {str(error) or type(error).__name__}") from error
    finally:
        if connection is not None and connection.is_open:
            connection.close()


class RabbitMqOrderPublisher(OrderPublisher):
    """One short connection per call: nothing to keep alive between two polls of the relay."""

    def __init__(self, url: str, queue: str = QUEUE):
        self._url = url
        self._queue = queue

    def publish(self, orders: Sequence[Mapping[str, Any]]) -> None:
        # All of them before sending any: a page that cannot be encoded must not be half sent.
        messages = [(order["order_id"], encode(order)) for order in orders]
        with _channel(self._url, self._queue) as channel:
            # Each basic_publish now waits for the broker to confirm it has stored the message.
            channel.confirm_delivery()
            for order_id, body in messages:
                channel.basic_publish(
                    exchange="",
                    routing_key=self._queue,
                    body=body,
                    properties=pika.BasicProperties(
                        content_type="application/json",
                        message_id=order_id,
                        delivery_mode=pika.DeliveryMode.Persistent,
                    ),
                    # An error instead of a silent loss if the queue does not exist.
                    mandatory=True,
                )


class RabbitMqOrderConsumer(OrderConsumer):
    def __init__(self, url: str, queue: str = QUEUE, retry_seconds: float = RETRY_SECONDS):
        self._url = url
        self._queue = queue
        self._retry_seconds = retry_seconds

    def consume(self, handle: OrderHandler) -> None:
        with _channel(self._url, self._queue) as channel:
            channel.basic_qos(prefetch_count=PREFETCH)
            # auto_ack=False: RabbitMQ deletes a message when we say so, not when it sends it.
            # If this process dies first, the message goes back to the queue.
            channel.basic_consume(
                self._queue,
                lambda ch, method, _, body: self._process(ch, method.delivery_tag, body, handle),
                auto_ack=False,
            )
            logger.info("En attente de commandes sur %s", self._queue)
            channel.start_consuming()
            # It also returns when the broker cancels the consumer: queue deleted, or an order
            # held longer than the broker's limit (30 minutes) during a long database outage.
            raise TemporaryFailure("RabbitMQ: consumer cancelled by the broker")

    def _process(
        self, channel: BlockingChannel, tag: int, body: bytes, handle: OrderHandler
    ) -> None:
        while True:
            try:
                handle(decode(body))
            except TemporaryFailure as error:
                # Every order would fail the same way: wait here, keep this one. Requeueing it
                # would only loop, and count towards the delivery limit.
                logger.warning("Nouvel essai dans %s s : %s", self._retry_seconds, error)
                # Not time.sleep: this one keeps answering the broker's heartbeats.
                channel.connection.sleep(self._retry_seconds)
            except ValueError as error:
                logger.error("Commande refusée, mise de côté : %s", error)
                channel.basic_reject(tag, requeue=False)
                return
            else:
                channel.basic_ack(tag)
                return
