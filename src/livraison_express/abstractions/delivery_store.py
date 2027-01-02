from abc import ABC, abstractmethod
from datetime import date

from livraison_express.core.domain import DaySummary, Delivery


class DeliveryStore(ABC):
    """The deliveries to prepare. Owned by the application, unlike the ERP (ADR-0012, ADR-0019)."""

    @abstractmethod
    def add(self, delivery: Delivery) -> bool:
        """Store a scored order. False, and nothing changes, if its order_id is already stored.

        The queue can deliver an order twice: the second time must not reset the work of the
        logistician who has already prepared it.
        """

    @abstractmethod
    def days(self) -> list[DaySummary]:
        """Every day that has deliveries, latest first."""

    @abstractmethod
    def for_day(self, day: date) -> list[Delivery]:
        """Deliveries of a day: express first, then by order hour, then by order_id."""

    @abstractmethod
    def set_prepared(self, order_id: str, prepared: bool) -> bool:
        """Mark a delivery as prepared, or undo it. False if the order is unknown."""


class RelayPosition(ABC):
    """Remembers the last ERP order the relay has published (its watermark)."""

    @abstractmethod
    def load(self) -> str | None:
        """None if the relay has never run."""

    @abstractmethod
    def save(self, order_id: str) -> None: ...
