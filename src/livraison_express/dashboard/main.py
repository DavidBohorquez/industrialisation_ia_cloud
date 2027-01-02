import logging

from fastapi import FastAPI

from livraison_express.config import load_settings
from livraison_express.dashboard.app import create_dashboard
from livraison_express.factory import build_delivery_store
from livraison_express.logging_config import configure_logging

logger = logging.getLogger(__name__)


def build_app() -> FastAPI:
    settings = load_settings()
    configure_logging(settings.log_level)

    password = settings.dashboard_password
    if password is None:
        logger.warning("DASHBOARD_PASSWORD is not set: the dashboard is open to whoever reaches it")

    # The worker and the relay create the tables; until then the page reports "unavailable".
    return create_dashboard(
        build_delivery_store(settings),
        password=password.get_secret_value() if password else None,
    )


app = build_app()
