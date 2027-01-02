from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from typing import Any

OrderHandler = Callable[[dict[str, Any]], None]


class OrderPublisher(ABC):
    @abstractmethod
    def publish(self, orders: Sequence[Mapping[str, Any]]) -> None:
        """Returns only once the queue has confirmed every order; raises otherwise.

        After an error, some of the orders may have been queued: publish them all again. The
        consumer must therefore accept the same order twice.
        """


class OrderConsumer(ABC):
    @abstractmethod
    def consume(self, handle: OrderHandler) -> None:
        """Call `handle` for each order, forever. An order leaves the queue once handled.

        What an exception raised by `handle` means:
        - ValueError: this order can never be processed. It goes to the dead-letter queue.
        - TemporaryFailure: a dependency is down. The same order is retried after a pause.
        - anything else: a bug. It propagates, and the order goes back to the queue.
        """
