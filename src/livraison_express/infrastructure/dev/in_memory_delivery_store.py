from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone

from livraison_express.abstractions.delivery_store import DeliveryStore, RelayPosition
from livraison_express.core.domain import DaySummary, Delivery


class InMemoryDeliveryStore(DeliveryStore):
    """Tests only: lost on restart, not shared between the worker and the dashboard."""

    def __init__(self):
        self._deliveries: dict[str, Delivery] = {}

    def add(self, delivery: Delivery) -> bool:
        if delivery.order_id in self._deliveries:
            return False
        self._deliveries[delivery.order_id] = delivery
        return True

    def days(self) -> list[DaySummary]:
        by_day: dict[date, list[Delivery]] = defaultdict(list)
        for delivery in self._deliveries.values():
            by_day[delivery.day].append(delivery)
        return [
            DaySummary(day, len(items), sum(item.prepared_at is None for item in items))
            for day, items in sorted(by_day.items(), reverse=True)
        ]

    def for_day(self, day: date) -> list[Delivery]:
        return sorted(
            (item for item in self._deliveries.values() if item.day == day),
            key=lambda d: (not d.prediction.express_eligible, d.order["hour"], d.order_id),
        )

    def set_prepared(self, order_id: str, prepared: bool) -> bool:
        delivery = self._deliveries.get(order_id)
        if delivery is None:
            return False
        prepared_at = (delivery.prepared_at or datetime.now(timezone.utc)) if prepared else None
        self._deliveries[order_id] = replace(delivery, prepared_at=prepared_at)
        return True


class InMemoryRelayPosition(RelayPosition):
    def __init__(self, order_id: str | None = None):
        self._order_id = order_id

    def load(self) -> str | None:
        return self._order_id

    def save(self, order_id: str) -> None:
        self._order_id = order_id
