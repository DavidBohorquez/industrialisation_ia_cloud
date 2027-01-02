"""An order as a message body: JSON, canonical vocabulary, ISO date. Pure functions."""

import json
from collections.abc import Mapping
from datetime import date
from typing import Any


def encode(order: Mapping[str, Any]) -> bytes:
    message = {**order, "order_date": order["order_date"].isoformat()}
    return json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")


def decode(body: bytes) -> dict[str, Any]:
    """ValueError if the body is not an order: whoever can reach the queue can write to it."""
    order = json.loads(body)  # JSONDecodeError and UnicodeDecodeError are ValueErrors
    if not isinstance(order, dict):
        raise ValueError("the message is not a JSON object")
    if not isinstance(order.get("order_id"), str) or not order["order_id"]:
        raise ValueError("order_id is missing")
    if not isinstance(order.get("order_date"), str):
        raise ValueError("order_date is missing")
    hour = order.get("hour")
    if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
        raise ValueError(f"invalid hour {hour!r}")
    return {**order, "order_date": date.fromisoformat(order["order_date"])}
