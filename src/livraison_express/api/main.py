import logging

from fastapi import FastAPI

from livraison_express.api.app import create_app
from livraison_express.config import load_settings
from livraison_express.factory import build_explanation_generator, build_predictor
from livraison_express.logging_config import configure_logging

logger = logging.getLogger(__name__)


def build_app() -> FastAPI:
    settings = load_settings()
    configure_logging(settings.log_level)

    try:
        predictor = build_predictor(settings)
        logger.info("Model %s loaded from %s", settings.model_version, settings.artifacts_dir)
    except FileNotFoundError as error:
        logger.warning("Starting without a model, predictions will return 503: %s", error)
        predictor = None

    if settings.api_keys:
        logger.info("API key required on /v1/* (%d accepted)", len(settings.api_keys))
    else:
        logger.warning("API_KEYS is not set: /v1/* is open to anyone who can reach this port")

    return create_app(predictor, build_explanation_generator(), settings.api_keys)


app = build_app()
