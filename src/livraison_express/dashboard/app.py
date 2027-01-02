"""The logistician's screen: the deliveries of the day, updated live (ADR-0019).

    browser ◄── /events (Server-Sent Events: one HTTP response that never ends) ── this app
    browser ──► PUT /deliveries/{order_id}/prepared ────────────────────────────►  this app

The application reads the deliveries database only: never the ERP, the queue or the model.
"""

import asyncio
import hmac
import json
import logging
from collections.abc import AsyncIterator
from datetime import date
from importlib.resources import files
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict

from livraison_express.abstractions.delivery_store import DeliveryStore
from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.core.domain import Delivery

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 1.0
# A comment line sent when nothing changes: keeps proxies from closing an idle connection, and
# lets the server notice that the browser has gone.
KEEP_ALIVE_SECONDS = 15.0

PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
}


class PreparedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prepared: bool


def create_dashboard(
    store: DeliveryStore,
    password: str | None,
    refresh_seconds: float = REFRESH_SECONDS,
) -> FastAPI:
    app = FastAPI(title="Écran du logisticien", docs_url=None, redoc_url=None, openapi_url=None)
    page = files(__package__).joinpath("index.html").read_text(encoding="utf-8")
    basic = HTTPBasic(auto_error=False)

    def require_password(
        credentials: Annotated[HTTPBasicCredentials | None, Depends(basic)],
    ) -> None:
        if password is None:
            return
        given = credentials.password if credentials else ""
        # Constant time: the duration does not reveal how many characters are right.
        if not hmac.compare_digest(given.encode(), password.encode()):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Mot de passe incorrect.",
                headers={"WWW-Authenticate": 'Basic realm="Livraisons"'},
            )

    protected = [Depends(require_password)]

    @app.exception_handler(TemporaryFailure)
    async def store_unavailable(request: Request, error: TemporaryFailure) -> JSONResponse:
        logger.warning("%s", error)
        return JSONResponse(
            {"detail": "Base des livraisons indisponible."}, status.HTTP_503_SERVICE_UNAVAILABLE
        )

    # async: answered by the event loop itself, even if every thread waits for the database.
    @app.get("/health")
    async def liveness() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready")
    def readiness() -> dict[str, str]:
        store.days()
        return {"status": "ready"}

    @app.get("/", dependencies=protected)
    def index() -> HTMLResponse:
        return HTMLResponse(page, headers=PAGE_HEADERS)

    @app.get("/deliveries", dependencies=protected)
    def deliveries(day: date | None = None) -> dict[str, Any]:
        return _snapshot(store, day)

    @app.put(
        "/deliveries/{order_id}/prepared",
        dependencies=protected,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_prepared(
        order_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_.-]{1,64}$")],
        body: PreparedRequest,
        # Another site open in the same browser cannot add this header to a request (the browser
        # asks this app first, which refuses): it cannot click in the logistician's name (CSRF).
        x_requested_with: Annotated[str, Header()],
    ) -> None:
        if not store.set_prepared(order_id, body.prepared):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Commande inconnue.")

    @app.get("/events", dependencies=protected)
    async def events(day: date | None = None) -> StreamingResponse:
        return StreamingResponse(
            _events(store, day, refresh_seconds),
            media_type="text/event-stream",
            # X-Accel-Buffering: nginx must forward each event at once, not store them up.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return app


async def _events(store: DeliveryStore, day: date | None, refresh: float) -> AsyncIterator[str]:
    """The whole day each time something changed. Starlette cancels this when the browser leaves."""
    previous = None
    silent_for = 0.0
    while True:
        try:
            # In a thread: the store blocks, and this loop serves every connected browser.
            current = json.dumps(await run_in_threadpool(_snapshot, store, day))
            event = f"data: {current}\n\n"
        except TemporaryFailure as error:
            logger.warning("%s", error)
            # An event of its own, so that the page says it is no longer up to date.
            current, event = "unavailable", "event: unavailable\ndata: {}\n\n"

        if current != previous:
            yield event
            previous, silent_for = current, 0.0
        elif silent_for >= KEEP_ALIVE_SECONDS:
            yield ": keep-alive\n\n"
            silent_for = 0.0
        await asyncio.sleep(refresh)
        silent_for += refresh


def _snapshot(store: DeliveryStore, day: date | None) -> dict[str, Any]:
    """The requested day, or the latest one: with the simulator, "today" is its own clock."""
    days = store.days()
    shown = day or (days[0].day if days else None)
    return {
        "day": shown.isoformat() if shown else None,
        "days": [
            {"day": item.day.isoformat(), "total": item.total, "to_prepare": item.to_prepare}
            for item in days
        ],
        "deliveries": [_to_json(item) for item in store.for_day(shown)] if shown else [],
    }


def _to_json(delivery: Delivery) -> dict[str, Any]:
    order, prediction = delivery.order, delivery.prediction
    return {
        "order_id": delivery.order_id,
        "hour": order["hour"],
        "delivery_zone": order["delivery_zone"],
        "distance_km": order["distance_km"],
        "weight_kg": order["weight_kg"],
        "preparation_time_min": order["preparation_time_min"],
        "stock_available": order["stock_available"],
        "customer_type": order["customer_type"],
        "express_eligible": prediction.express_eligible,
        "probability": prediction.probability,
        "model_version": prediction.model_version,
        "prepared_at": delivery.prepared_at.isoformat() if delivery.prepared_at else None,
    }
