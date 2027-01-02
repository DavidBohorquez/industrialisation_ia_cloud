"""The application's own PostgreSQL database: deliveries to prepare and the relay's position.

Not the ERP's database: that one is read-only for us (ADR-0009, ADR-0012). This one has its own
server, its own DSN (DELIVERIES_DSN), and only this application writes to it (ADR-0019).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from livraison_express.abstractions.delivery_store import DeliveryStore, RelayPosition
from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.core.domain import DaySummary, Delivery, Prediction

CONNECT_TIMEOUT_SECONDS = 5
# A query that waits longer (a locked table) fails as a TemporaryFailure.
STATEMENT_TIMEOUT = "5s"

# Any constant: the relay, the worker and the dashboard start together and create the tables
# at the same time. CREATE TABLE IF NOT EXISTS alone can fail when two sessions race.
SCHEMA_LOCK = 20270102

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    order_id TEXT PRIMARY KEY,
    day DATE NOT NULL,
    hour SMALLINT NOT NULL,
    -- The order as it was scored, in the canonical vocabulary (ADR-0011).
    order_data JSONB NOT NULL,
    express_eligible BOOLEAN NOT NULL,
    probability DOUBLE PRECISION NOT NULL,
    model_version TEXT NOT NULL,
    predicted_at TIMESTAMPTZ NOT NULL,
    prepared_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS deliveries_day ON deliveries (day);
CREATE TABLE IF NOT EXISTS relay_position (
    -- One row only.
    id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
    order_id TEXT NOT NULL
);
"""


@contextmanager
def _transaction(dsn: str) -> Iterator[psycopg.Connection]:
    """One short connection per operation, committed on success."""
    try:
        with psycopg.connect(
            dsn, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_SECONDS
        ) as connection:
            connection.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
            yield connection
    # Before OperationalError, its parent class: a value too large for an index will never fit.
    except (psycopg.DataError, psycopg.errors.ProgramLimitExceeded) as error:
        raise ValueError(f"the database cannot store this value: {error}") from error
    # UndefinedTable: the relay or the worker has not created the tables yet.
    except (psycopg.OperationalError, psycopg.errors.UndefinedTable) as error:
        raise TemporaryFailure(f"deliveries database: {error}") from error


def create_schema(dsn: str) -> None:
    """Create the tables if they do not exist. Safe to call from several processes at once."""
    with _transaction(dsn) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
        connection.execute(SCHEMA)


class PostgresDeliveryStore(DeliveryStore):
    def __init__(self, dsn: str):
        self._dsn = dsn

    def add(self, delivery: Delivery) -> bool:
        prediction = delivery.prediction
        with _transaction(self._dsn) as connection:
            cursor = connection.execute(
                """INSERT INTO deliveries (order_id, day, hour, order_data, express_eligible,
                                           probability, model_version, predicted_at, prepared_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (order_id) DO NOTHING""",
                (
                    delivery.order_id,
                    delivery.day,
                    delivery.order["hour"],
                    Jsonb({**delivery.order, "order_date": delivery.day.isoformat()}),
                    prediction.express_eligible,
                    prediction.probability,
                    prediction.model_version,
                    prediction.prediction_timestamp,
                    delivery.prepared_at,
                ),
            )
            return cursor.rowcount == 1

    def days(self) -> list[DaySummary]:
        with _transaction(self._dsn) as connection:
            rows = connection.execute(
                """SELECT day, count(*) AS total,
                          count(*) FILTER (WHERE prepared_at IS NULL) AS to_prepare
                FROM deliveries GROUP BY day ORDER BY day DESC"""
            ).fetchall()
        return [DaySummary(**row) for row in rows]

    def for_day(self, day: date) -> list[Delivery]:
        with _transaction(self._dsn) as connection:
            rows = connection.execute(
                """SELECT * FROM deliveries WHERE day = %s
                ORDER BY express_eligible DESC, hour, order_id COLLATE "C" """,
                (day,),
            ).fetchall()
        return [_to_delivery(row) for row in rows]

    def set_prepared(self, order_id: str, prepared: bool) -> bool:
        with _transaction(self._dsn) as connection:
            cursor = connection.execute(
                # COALESCE: clicking twice keeps the first time.
                """UPDATE deliveries
                SET prepared_at = CASE WHEN %s THEN COALESCE(prepared_at, now()) END
                WHERE order_id = %s""",
                (prepared, order_id),
            )
            return cursor.rowcount == 1


class PostgresRelayPosition(RelayPosition):
    def __init__(self, dsn: str):
        self._dsn = dsn

    def load(self) -> str | None:
        with _transaction(self._dsn) as connection:
            row = connection.execute("SELECT order_id FROM relay_position").fetchone()
        return None if row is None else row["order_id"]

    def save(self, order_id: str) -> None:
        with _transaction(self._dsn) as connection:
            connection.execute(
                """INSERT INTO relay_position (order_id) VALUES (%s)
                ON CONFLICT (id) DO UPDATE SET order_id = EXCLUDED.order_id""",
                (order_id,),
            )


def _to_delivery(row: dict[str, Any]) -> Delivery:
    eligible = row["express_eligible"]
    return Delivery(
        order={**row["order_data"], "order_date": row["day"]},
        prediction=Prediction(
            express_eligible=eligible,
            decision="oui" if eligible else "non",
            probability=row["probability"],
            model_version=row["model_version"],
            prediction_timestamp=row["predicted_at"].isoformat(),
        ),
        prepared_at=row["prepared_at"],
    )
