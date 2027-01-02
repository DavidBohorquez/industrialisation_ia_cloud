from typing import assert_never

from pydantic import SecretStr

from livraison_express.abstractions.delivery_store import DeliveryStore, RelayPosition
from livraison_express.abstractions.experiment_tracker import ExperimentTracker
from livraison_express.abstractions.explanation_generator import ExplanationGenerator
from livraison_express.abstractions.model_repository import ModelRepository
from livraison_express.abstractions.order_queue import OrderConsumer, OrderPublisher
from livraison_express.abstractions.order_repository import OrderFeed, OrderReader
from livraison_express.config import Settings
from livraison_express.core.explanation import TemplateExplanationGenerator
from livraison_express.core.learning.ml_predict import MLPredict
from livraison_express.core.learning.ml_trainer import MLTrainer
from livraison_express.infrastructure.dev.file_model_repository import FileModelRepository
from livraison_express.infrastructure.dev.in_memory_order_repository import (
    InMemoryOrderRepository,
)
from livraison_express.infrastructure.dev.order_generator import generate_orders


def build_order_reader(settings: Settings) -> OrderReader:
    """Where jobs read orders from, chosen by ORDER_SOURCE (ADR-0013)."""
    match settings.order_source:
        case "memory":
            return InMemoryOrderRepository(generate_orders(random_state=settings.random_state))
        case "postgres":
            # Imported here: only jobs that read the ERP need psycopg, the API never imports it.
            from livraison_express.infrastructure.postgres.postgres_order_reader import (
                PostgresOrderReader,
            )

            # Settings guarantee the DSN is set when the source is postgres.
            return PostgresOrderReader(_postgres_dsn(settings.postgres_dsn, "POSTGRES_DSN"))
        case _:
            assert_never(settings.order_source)


def build_model_repository(settings: Settings) -> ModelRepository:
    return FileModelRepository(settings.artifacts_dir)


def build_predictor(settings: Settings) -> MLPredict:
    model = build_model_repository(settings).load(settings.model_version)
    return MLPredict(model, threshold=settings.decision_threshold)


def build_trainer(settings: Settings) -> MLTrainer:
    return MLTrainer(
        random_state=settings.random_state,
        evaluation_threshold=settings.decision_threshold,
    )


def build_explanation_generator() -> ExplanationGenerator:
    return TemplateExplanationGenerator()


def build_experiment_tracker(settings: Settings) -> ExperimentTracker:
    # Imported here: MLflow takes ~2 s to import and only training needs it, not the API.
    from livraison_express.infrastructure.mlflow_tracking import MlflowExperimentTracker

    return MlflowExperimentTracker(
        tracking_uri=settings.mlflow_tracking_uri,
        artifact_location=settings.mlflow_artifact_location,
    )


# ---------- streaming (ADR-0019) ----------
# Drivers are imported inside the functions: the API imports this module but uses neither
# psycopg nor pika.


def build_order_feed(settings: Settings) -> OrderFeed:
    # The generated orders never change: a relay reading them would wait forever.
    if settings.order_source != "postgres":
        raise ValueError("Le relais lit l'ERP : ORDER_SOURCE=postgres est obligatoire.")

    from livraison_express.infrastructure.postgres.postgres_order_reader import (
        PostgresOrderReader,
    )

    return PostgresOrderReader(_postgres_dsn(settings.postgres_dsn, "POSTGRES_DSN"))


def build_order_publisher(settings: Settings) -> OrderPublisher:
    from livraison_express.infrastructure.rabbitmq.rabbitmq_order_queue import (
        RabbitMqOrderPublisher,
    )

    return RabbitMqOrderPublisher(_rabbitmq_url(settings))


def build_order_consumer(settings: Settings) -> OrderConsumer:
    from livraison_express.infrastructure.rabbitmq.rabbitmq_order_queue import (
        RabbitMqOrderConsumer,
    )

    return RabbitMqOrderConsumer(_rabbitmq_url(settings))


def build_delivery_store(settings: Settings) -> DeliveryStore:
    from livraison_express.infrastructure.postgres.postgres_delivery_store import (
        PostgresDeliveryStore,
    )

    return PostgresDeliveryStore(_postgres_dsn(settings.deliveries_dsn, "DELIVERIES_DSN"))


def build_relay_position(settings: Settings) -> RelayPosition:
    from livraison_express.infrastructure.postgres.postgres_delivery_store import (
        PostgresRelayPosition,
    )

    return PostgresRelayPosition(_postgres_dsn(settings.deliveries_dsn, "DELIVERIES_DSN"))


def create_deliveries_schema(settings: Settings) -> None:
    from livraison_express.infrastructure.postgres.postgres_delivery_store import create_schema

    create_schema(_postgres_dsn(settings.deliveries_dsn, "DELIVERIES_DSN"))


# Drivers quote parts of a malformed URL, password included, in their errors. Checked here first,
# with a message that only names the setting ("from None": no original error in a traceback).


def _postgres_dsn(value: SecretStr | None, name: str) -> str:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    dsn = _required(value, name)
    try:
        conninfo_to_dict(dsn)
    except psycopg.Error:
        raise ValueError(f"{name} n'est pas une adresse PostgreSQL valide.") from None
    return dsn


def _rabbitmq_url(settings: Settings) -> str:
    import pika

    url = _required(settings.rabbitmq_url, "RABBITMQ_URL")
    try:
        pika.URLParameters(url)
    except Exception:
        raise ValueError("RABBITMQ_URL n'est pas une adresse AMQP valide.") from None
    return url


def _required(value: SecretStr | None, name: str) -> str:
    if value is None:
        raise ValueError(f"{name} doit être défini pour cette commande (ADR-0019).")
    return value.get_secret_value()
