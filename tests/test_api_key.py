import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from livraison_express.api.app import create_app
from livraison_express.config import Settings
from livraison_express.core.explanation import TemplateExplanationGenerator
from livraison_express.core.learning.ml_predict import MLPredict

CURRENT_KEY = "current-key-" + "0" * 32
NEXT_KEY = "next-key-" + "1" * 32


@pytest.fixture
def client(trained_model):
    keys = (SecretStr(CURRENT_KEY), SecretStr(NEXT_KEY))
    return TestClient(create_app(MLPredict(trained_model), TemplateExplanationGenerator(), keys))


@pytest.mark.parametrize("key", [CURRENT_KEY, NEXT_KEY])
def test_every_configured_key_is_accepted(client, valid_order, key):
    # Two keys at once: clients move to the new one before the old one is removed.
    response = client.post("/v1/predictions", json=valid_order, headers={"X-API-Key": key})

    assert response.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-API-Key": ""},
        {"X-API-Key": "wrong"},
        {"X-API-Key": CURRENT_KEY[:-1]},
        {"X-API-Key": f"{CURRENT_KEY},{NEXT_KEY}"},
        # Header bytes outside ASCII: compare_digest refuses such str, hence the comparison on bytes.
        {"X-API-Key": "é".encode("latin-1")},
        {"Authorization": f"Bearer {CURRENT_KEY}"},
    ],
)
def test_missing_or_wrong_key_gets_401(client, valid_order, headers):
    response = client.post("/v1/predictions", json=valid_order, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Missing or invalid API key (header X-API-Key)."}
    assert response.headers["WWW-Authenticate"] == "ApiKey"


def test_the_key_is_checked_before_the_order(client):
    # No validation details for someone without a key.
    assert client.post("/v1/predictions", json={"unknown": 1}).status_code == 401


def test_a_key_in_the_url_is_not_accepted(client):
    # URLs end up in access logs.
    assert client.get("/v1/model", params={"X-API-Key": CURRENT_KEY}).status_code == 401


def test_health_endpoints_need_no_key(client):
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200


def test_every_v1_endpoint_declares_and_requires_the_key(client):
    spec = client.get("/openapi.json").json()

    assert spec["components"]["securitySchemes"]["ApiKey"]["name"] == "X-API-Key"
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            if path.startswith("/v1/"):
                assert operation["security"] == [{"ApiKey": []}]
                assert "401" in operation["responses"]
                assert client.request(method, path).status_code == 401
            else:
                assert "security" not in operation


@pytest.fixture
def start_app(monkeypatch, tmp_path, caplog):
    """Build the app as uvicorn does, with the given API_KEYS, no .env file and no model."""
    from livraison_express.api import main

    def start(api_keys: str) -> TestClient:
        monkeypatch.setenv("ARTIFACTS_DIR", str(tmp_path))
        monkeypatch.setenv("API_KEYS", api_keys)
        monkeypatch.setattr(main, "load_settings", lambda: Settings(_env_file=None))
        caplog.set_level(logging.INFO)
        caplog.clear()
        return TestClient(main.build_app())

    return start


def test_configured_keys_reach_the_app_but_not_the_logs(start_app, caplog):
    client = start_app(f"{CURRENT_KEY},{NEXT_KEY}")

    assert client.get("/v1/model", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/v1/model", headers={"X-API-Key": CURRENT_KEY}).status_code == 503
    assert "API key required on /v1/* (2 accepted)" in caplog.text
    assert CURRENT_KEY not in caplog.text
    assert NEXT_KEY not in caplog.text


def test_without_keys_the_api_is_open_and_warns(start_app, caplog):
    client = start_app("")

    assert client.get("/v1/model").status_code == 503
    assert "API_KEYS is not set" in caplog.text
