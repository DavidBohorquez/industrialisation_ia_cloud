import os
import uuid

import pandas as pd
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from livraison_express.core.learning.ml_trainer import MLTrainer
from livraison_express.infrastructure.dev.order_generator import generate_orders
from livraison_express.infrastructure.postgres.postgres_delivery_store import create_schema
from tests.erp_support import ErpTestTable


@pytest.fixture(scope="session")
def orders():
    return pd.DataFrame(generate_orders(n_rows=1000, random_state=0))


@pytest.fixture(scope="session")
def trained_model(orders):
    return MLTrainer(random_state=0, evaluation_threshold=0.5).train(orders, version="test")


@pytest.fixture
def valid_order():
    return {
        "hour": 10,
        "day_of_week": 1,
        "weekend": 0,
        "distance_km": 2,
        "order_value_eur": 50,
        "weight_kg": 1,
        "stock_available": 1,
        "preparation_time_min": 10,
        "carrier_capacity": 0.9,
        "weather": "normal",
        "delivery_zone": "centre",
        "customer_type": "particulier",
    }


@pytest.fixture(scope="session")
def postgres_dsn():
    """Admin connection to a test server. Tests that use it carry the `postgres` marker."""
    dsn = os.environ.get("TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("TEST_POSTGRES_DSN is not set: no PostgreSQL server to test against")
    return dsn


@pytest.fixture
def erp_table(postgres_dsn):
    """An empty ERP orders table in a schema of its own, dropped after the test."""
    table = ErpTestTable.create(postgres_dsn)
    yield table
    table.drop()


@pytest.fixture
def deliveries_dsn(postgres_dsn):
    """An empty deliveries database, in a schema of its own, dropped after the test."""
    schema = f"test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_dsn, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
    dsn = make_conninfo(postgres_dsn, options=f"-c search_path={schema}")
    create_schema(dsn)
    yield dsn
    with psycopg.connect(postgres_dsn, autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture(scope="session")
def rabbitmq_url():
    """A test broker. Tests that use it carry the `rabbitmq` marker."""
    url = os.environ.get("TEST_RABBITMQ_URL")
    if not url:
        pytest.skip("TEST_RABBITMQ_URL is not set: no RabbitMQ broker to test against")
    return url
