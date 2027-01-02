"""From the ERP to the logistician, one order at a time (ADR-0019).

    ERP replica ──► relay_new_orders ──► queue ──► DeliveryScorer ──► DeliveryStore ──► dashboard

Each step writes its result BEFORE recording that it is done (position saved, message
acknowledged). A crash in between repeats the step instead of losing an order: delivery is "at
least once". DeliveryStore.add ignores an order it already has, which makes repeats harmless.
"""

import logging
from collections.abc import Mapping
from typing import Any

from livraison_express.abstractions.delivery_store import DeliveryStore, RelayPosition
from livraison_express.abstractions.order_queue import OrderPublisher
from livraison_express.abstractions.order_repository import OrderFeed
from livraison_express.core.domain import Delivery
from livraison_express.core.learning.ml_predict import MLPredict

logger = logging.getLogger(__name__)


def relay_new_orders(
    feed: OrderFeed, publisher: OrderPublisher, position: RelayPosition, limit: int
) -> bool:
    """Publish the orders that follow the saved position. True if more may be waiting."""
    last_published = position.load()
    if last_published is None:
        # First run: the history is not work to prepare, start with the orders to come.
        last_published = feed.last_order_id()
        if last_published is not None:
            position.save(last_published)
            logger.info("Premier démarrage du relais : reprise après %s", last_published)
        return False

    page = feed.get_after(last_published, limit)
    if page.last_order_id is None:
        return False

    if page.orders:
        publisher.publish(page.orders)
    # After publishing, never before: a crash here publishes the page again, it loses nothing.
    position.save(page.last_order_id)
    logger.info("%d commande(s) publiée(s), position %s", len(page.orders), page.last_order_id)
    return True


class DeliveryScorer:
    """Handles one order from the queue: predict, then store."""

    def __init__(self, predictor: MLPredict, store: DeliveryStore):
        self._predictor = predictor
        self._store = store

    def handle(self, order: Mapping[str, Any]) -> None:
        # Raises ValueError for an order the model cannot score (missing field, unknown category).
        prediction = self._predictor.predict_one(order)
        added = self._store.add(Delivery(order=dict(order), prediction=prediction))

        if added:
            logger.info(
                "Commande %s : express=%s (p=%.2f)",
                order["order_id"], prediction.decision, prediction.probability,
            )
        else:
            logger.info("Commande %s déjà enregistrée, ignorée", order["order_id"])
