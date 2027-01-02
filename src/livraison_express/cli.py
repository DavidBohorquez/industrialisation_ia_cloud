import argparse
import json
import logging
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import uvicorn

from livraison_express.abstractions.errors import TemporaryFailure
from livraison_express.config import Settings, load_settings
from livraison_express.core.streaming import DeliveryScorer, relay_new_orders
from livraison_express.core.training import run_training
from livraison_express.factory import (
    build_delivery_store,
    build_experiment_tracker,
    build_model_repository,
    build_order_consumer,
    build_order_feed,
    build_order_publisher,
    build_order_reader,
    build_predictor,
    build_relay_position,
    build_trainer,
    create_deliveries_schema,
)
from livraison_express.logging_config import configure_logging

logger = logging.getLogger(__name__)

# Pause of the relay and the worker when a database or RabbitMQ cannot be reached.
RETRY_SECONDS = 5


def train(settings: Settings) -> None:
    model = run_training(
        order_reader=build_order_reader(settings),
        model_repository=build_model_repository(settings),
        tracker=build_experiment_tracker(settings),
        trainer=build_trainer(settings),
        version=settings.model_version,
    )

    card = model.card
    logger.info("Modèle %s entraîné et enregistré dans %s.", card.model_version, settings.artifacts_dir)
    for metric_name, metric_value in card.metrics.items():
        logger.info("%10s : %.4f", metric_name, metric_value)


def predict(settings: Settings, order_file: Path) -> None:
    order = json.loads(order_file.read_text(encoding="utf-8"))

    if not isinstance(order, dict):
        raise ValueError("Le fichier doit contenir un objet JSON décrivant une commande.")

    prediction = build_predictor(settings).predict_one(order)
    print(json.dumps(prediction.to_dict(), indent=2, ensure_ascii=False))


def predict_batch(settings: Settings, input_file: Path, output_file: Path) -> None:
    predictions = build_predictor(settings).predict_batch(pd.read_csv(input_file))
    predictions.to_csv(output_file, index=False)

    logger.info("%d prédictions enregistrées dans %s.", len(predictions), output_file)


def serve(host: str, port: int) -> None:
    # Import string, not an app object: uvicorn builds the app itself (needed for reload/workers).
    uvicorn.run("livraison_express.api.main:app", host=host, port=port)


def relay(settings: Settings) -> None:
    """Runs forever: publishes each new ERP order to the queue."""
    feed = build_order_feed(settings)
    publisher = build_order_publisher(settings)
    position = build_relay_position(settings)

    _stop_on_sigterm()
    _retry(lambda: create_deliveries_schema(settings))
    logger.info("Relais démarré, lecture toutes les %s s", settings.relay_interval_seconds)
    while True:
        more = _retry(
            lambda: relay_new_orders(feed, publisher, position, settings.relay_batch_size)
        )
        # Catching up after a stop: read the next page at once.
        if not more:
            time.sleep(settings.relay_interval_seconds)


def worker(settings: Settings) -> None:
    """Runs forever: scores the orders of the queue and stores the deliveries to prepare."""
    consumer = build_order_consumer(settings)
    scorer = DeliveryScorer(build_predictor(settings), build_delivery_store(settings))

    _stop_on_sigterm()
    _retry(lambda: create_deliveries_schema(settings))
    _retry(lambda: consumer.consume(scorer.handle))


def dashboard(host: str, port: int) -> None:
    # The live streams never end by themselves: close them 3 s after a stop request.
    uvicorn.run(
        "livraison_express.dashboard.main:app",
        host=host,
        port=port,
        timeout_graceful_shutdown=3,
    )


def _retry[T](action: Callable[[], T]) -> T:
    while True:
        try:
            return action()
        except TemporaryFailure as error:
            logger.warning("Nouvel essai dans %s s : %s", RETRY_SECONDS, error)
            time.sleep(RETRY_SECONDS)


def _stop_on_sigterm() -> None:
    # `docker stop` sends SIGTERM, which a container's main process ignores by default: Docker
    # would wait 10 s, then kill it. Stopping at any point is safe (see core/streaming.py).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m livraison_express",
        description="Éligibilité d'une commande à la livraison express.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    serve_parser = commands.add_parser("serve", help="Démarrer l'API HTTP.")
    serve_parser.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute (défaut : %(default)s).")
    serve_parser.add_argument("--port", type=int, default=8000, help="Port d'écoute (défaut : %(default)s).")

    commands.add_parser("train", help="Entraîner et enregistrer le modèle.")

    predict_parser = commands.add_parser("predict", help="Prédire pour une commande (JSON).")
    predict_parser.add_argument("order_file", type=Path)

    batch_parser = commands.add_parser("predict-batch", help="Prédire pour un fichier CSV.")
    batch_parser.add_argument("input_file", type=Path)
    batch_parser.add_argument("output_file", type=Path)

    commands.add_parser("relay", help="Publier les nouvelles commandes de l'ERP dans la file.")
    commands.add_parser("worker", help="Évaluer les commandes de la file.")

    dashboard_parser = commands.add_parser("dashboard", help="Démarrer l'écran du logisticien.")
    dashboard_parser.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute (défaut : %(default)s).")
    dashboard_parser.add_argument("--port", type=int, default=8080, help="Port d'écoute (défaut : %(default)s).")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        settings = load_settings()
        configure_logging(settings.log_level)

        if args.command == "serve":
            serve(args.host, args.port)
        elif args.command == "train":
            train(settings)
        elif args.command == "predict":
            predict(settings, args.order_file)
        elif args.command == "relay":
            relay(settings)
        elif args.command == "worker":
            worker(settings)
        elif args.command == "dashboard":
            dashboard(args.host, args.port)
        else:
            predict_batch(settings, args.input_file, args.output_file)
    except (ValueError, FileNotFoundError, FileExistsError) as error:
        logger.error("Erreur : %s", error)
        return 1

    return 0
