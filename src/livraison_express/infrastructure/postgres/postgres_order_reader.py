"""Reads orders from the ERP's PostgreSQL database (a read replica, ADR-0009). Never writes.

PostgresOrderReader implements OrderReader and OrderFeed, not OrderWriter: it has no `save` method, so
the application cannot write into the company's database by construction (ADR-0012).
"""

import logging
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.abstractions.order_repository import (
    OrderFeed,
    OrderPage,
    OrderReader,
)
from livraison_express.infrastructure.postgres.erp_order_mapper import (
    ERP_COLUMNS,
    erp_row_to_order,
)

logger = logging.getLogger(__name__)

TABLE = "orders"
CONNECT_TIMEOUT_SECONDS = 10
MAX_IDS_LOGGED = 3

# COLLATE "C": byte order, the same as Python's sorted() and the same on every server,
# whatever its locale (the contract sorts by order_id).
ORDER_BY_ID = sql.SQL(' ORDER BY order_id COLLATE "C"')

# PostgreSQL dates go beyond Python's ('infinity', year 10000), and psycopg then fails on the
# whole result. Read as NULL, such a date only rejects its own row (erp_order_mapper).
READABLE_DATE = sql.SQL(
    "CASE WHEN order_date BETWEEN DATE '0001-01-01' AND DATE '9999-12-31' "
    "THEN order_date END AS order_date"
)


def connect_read_only(dsn: str) -> psycopg.Connection:
    """Open a connection whose transactions are all READ ONLY: PostgreSQL rejects any write.

    Defense in depth: the database role is read-only too (ADR-0009, ADR-0012).
    """
    connection = psycopg.connect(
        dsn, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_SECONDS
    )
    # Each transaction now starts with BEGIN READ ONLY.
    connection.read_only = True
    return connection


class PostgresOrderReader(OrderReader, OrderFeed):
    """One short connection per call: nothing is held open between the steps of a job."""

    def __init__(self, dsn: str, schema: str = "public"):
        # The DSN holds a password: kept private, never logged, not part of repr().
        self._dsn = dsn
        table = sql.Identifier(schema, TABLE)
        columns = sql.SQL(", ").join(
            READABLE_DATE if column == "order_date" else sql.Identifier(column)
            for column in ERP_COLUMNS
        )
        # Explicit columns: a column the ERP adds later does not change what is read.
        self._select = sql.SQL("SELECT {columns} FROM {table}").format(
            columns=columns, table=table
        )
        self._count = sql.SQL("SELECT count(*) AS orders FROM {table}").format(table=table)
        self._last_id = sql.SQL(
            'SELECT max(order_id COLLATE "C") AS last_id FROM {table}'
        ).format(table=table)

    def get(self, order_id: str) -> dict[str, Any] | None:
        rows = self._fetch(self._select + sql.SQL(" WHERE order_id = %s"), (order_id,))
        # An order that cannot be translated is not returned, as in get_all().
        orders = self._translate(rows)
        return orders[0] if orders else None

    def get_all(self) -> list[dict[str, Any]]:
        return self._translate(self._fetch(self._select + ORDER_BY_ID))

    def count(self) -> int:
        return self._fetch(self._count)[0]["orders"]

    def get_training_data(self) -> list[dict[str, Any]]:
        labelled = sql.SQL(" WHERE express_eligible IS NOT NULL")
        return self._translate(self._fetch(self._select + labelled + ORDER_BY_ID))

    def get_after(self, order_id: str, limit: int) -> OrderPage:
        query = self._select + sql.SQL(' WHERE order_id COLLATE "C" > %s') + ORDER_BY_ID
        rows = self._poll(query + sql.SQL(" LIMIT %s"), (order_id, limit))
        return OrderPage(
            orders=self._translate(rows),
            last_order_id=rows[-1]["order_id"] if rows else None,
        )

    def last_order_id(self) -> str | None:
        return self._poll(self._last_id)[0]["last_id"]

    def _poll(self, query: sql.Composable, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        """For the relay, which runs forever: an unreachable replica is retried, not fatal."""
        try:
            return self._fetch(query, params)
        except psycopg.OperationalError as error:
            raise TemporaryFailure(f"ERP replica: {error}") from error

    def _fetch(self, query: sql.Composable, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        # The context manager ends the transaction and closes the connection.
        with connect_read_only(self._dsn) as connection:
            return connection.execute(query, params).fetchall()

    @staticmethod
    def _translate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        orders: list[dict[str, Any]] = []
        # Problem (field and value) -> ids of the orders that have it.
        rejected: dict[str, list[str]] = {}
        for row in rows:
            try:
                orders.append(erp_row_to_order(row))
            except ValueError as error:
                rejected.setdefault(str(error), []).append(row["order_id"])

        if rejected:
            # One line, whatever the number of rows: each distinct problem with its count and
            # a few order ids (ADR-0011: field, value and order id).
            problems = "; ".join(
                f"{problem}: {len(ids)} order(s), e.g. {', '.join(ids[:MAX_IDS_LOGGED])}"
                for problem, ids in rejected.items()
            )
            logger.warning(
                "Skipped %d of %d ERP orders that cannot be translated: %s",
                sum(len(ids) for ids in rejected.values()),
                len(rows),
                problems,
            )
        return orders
