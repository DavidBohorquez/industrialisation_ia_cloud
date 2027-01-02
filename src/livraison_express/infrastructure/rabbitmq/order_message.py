"""An order as a message body: JSON, canonical vocabulary, ISO date. Pure functions."""

import json
from collections.abc import Mapping
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from livraison_express.core.features import CustomerType, DeliveryZone, Weather

Flag = Literal[0, 1]
Positive = Annotated[float, Field(ge=0)]


class OrderMessage(BaseModel):
    """What the worker accepts. Anyone who can reach the queue can write to it: an order that
    fails here is set aside at once, instead of crashing the worker further on.
    """

    # strict: "5" is not a number. Unknown fields are dropped, so a newer relay can add some.
    # Errors are logged: they name the field, not what it contained.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)

    order_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    order_date: date
    hour: int = Field(ge=0, le=23)
    day_of_week: int = Field(ge=0, le=6)
    weekend: Flag
    distance_km: Positive
    order_value_eur: Positive
    weight_kg: Positive
    stock_available: Flag
    # None: unknown, the model's pipeline imputes it.
    preparation_time_min: Positive | None
    carrier_capacity: float = Field(ge=0, le=1)
    weather: Weather
    delivery_zone: DeliveryZone
    customer_type: CustomerType
    express_eligible: Flag | None = None


def encode(order: Mapping[str, Any]) -> bytes:
    message = {**order, "order_date": order["order_date"].isoformat()}
    return json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")


def decode(body: bytes) -> dict[str, Any]:
    """ValueError (pydantic's ValidationError is one) if the body is not a valid order."""
    return OrderMessage.model_validate_json(body).model_dump()
