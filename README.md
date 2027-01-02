# Express Delivery Eligibility

[![CI](https://github.com/DavidBohorquez/industrialisation_ia_cloud/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/DavidBohorquez/industrialisation_ia_cloud/actions/workflows/ci.yml)

Predicts whether an order can be delivered express (same day), as a decision aid alongside business rules.

This project turns an experimental Jupyter notebook into a production-ready Python application. It is the practical work for the course *Industrialisation de l'IA dans le cloud* (YNOV Toulouse, M2 Data & IA).

## Problem

| | |
|---|---|
| Task | Binary classification |
| Target | `express_eligible` (1 = eligible, 0 = not eligible) |
| Model | Logistic regression (scikit-learn pipeline) |
| Data | Generated orders (default), or the company's ERP database read-only (`ORDER_SOURCE=postgres`) |

Features used by the model:

- **Order:** `hour`, `day_of_week`, `weekend`, `order_value_eur`, `weight_kg`, `customer_type`
- **Logistics:** `distance_km`, `delivery_zone`, `carrier_capacity`, `weather`
- **Warehouse:** `stock_available`, `preparation_time_min`

Categories use the application's own vocabulary; each data source is translated into it by an adapter ([ADR-0011](docs/adr/0011-canonical-vocabulary-and-source-adapters.md)):

| Feature | Allowed values |
|---|---|
| `weather` | `normal`, `pluie`, `neige`, `orage` (storm), `vent` (strong wind, no storm) |
| `delivery_zone` | `centre`, `banlieue` (any suburb), `rurale` |
| `customer_type` | `particulier` (individual, B2C), `professionnel` (business, B2B) |

## Getting started

Requirements: Python 3.13+.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-train.lock -r requirements-dev.lock  # app, training and test tools
pip install --no-deps -e .             # the livraison_express package, editable
python -m livraison_express train      # train model MODEL_VERSION (needed once)
```

Add `-r requirements-notebook.lock` to the first `pip install` to run the notebook.

### Dependencies

`pyproject.toml` lists compatible version ranges. The `*.lock` files, generated from `uv.lock`, pin the exact versions (with hashes) that every environment installs, one file per install profile:

| File | Contents | Used by |
|---|---|---|
| `requirements.lock` | API, CLI, predictions, PostgreSQL driver | serving |
| `requirements-train.lock` | serving + `train` extra (MLflow) | training job |
| `requirements-dev.lock` | `dev` group: pytest, ruff, httpx2 | tests and lint |
| `requirements-notebook.lock` | `notebook` group: jupyter, matplotlib, seaborn | notebook |

To change a dependency, edit `pyproject.toml`, run `scripts/update-locks.sh` (needs [uv](https://docs.astral.sh/uv/)) and commit `pyproject.toml`, `uv.lock` and the `*.lock` files together. CI fails when they are out of sync.

## HTTP API

```bash
python -m livraison_express serve                        # http://127.0.0.1:8000 (--host, --port)
uvicorn livraison_express.api.main:app --reload          # during development: restarts on file changes
```

- Swagger UI (try the endpoints in the browser): http://127.0.0.1:8000/docs
- OpenAPI contract: http://127.0.0.1:8000/openapi.json, with a committed copy in [`docs/openapi.json`](docs/openapi.json)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/predictions` | One order -> prediction + explanation (`?explain=false` to skip it) |
| `POST` | `/v1/predictions/batch` | `{"orders": [...]}`, up to 1000 orders (`?explain=true` to add explanations) |
| `GET` | `/v1/model` | Loaded model: version, training date, threshold, features, metrics |
| `GET` | `/health` | Liveness: always `200` while the process runs |
| `GET` | `/health/ready` | Readiness: `200` when a model is loaded, `503` otherwise |

Example:

```bash
curl -X POST http://127.0.0.1:8000/v1/predictions \
     -H "Content-Type: application/json" -d @examples/order.json
```

```json
{
  "express_eligible": true,
  "decision": "oui",
  "probability": 0.932,
  "model_version": "2.0.0",
  "prediction_timestamp": "2026-11-20T17:26:06.836102+00:00",
  "explanation": {
    "text": "Cette commande est éligible à la livraison express (probabilité estimée : 93 %). Ce qui joue en sa faveur : la distance (3,5 km), la capacité du transporteur (0,85) et la zone de livraison (centre).",
    "source": "template",
    "top_factors": ["distance_km", "carrier_capacity", "delivery_zone"]
  }
}
```

The explanation text is generated from the model's exact contributions by a template today (`"source": "template"`). An LLM generator can replace it later without changing this contract (see ADR-0003).

**Authentication:** when `API_KEYS` is set (always in production), every `/v1/*` request needs one of its keys: `curl -H "X-API-Key: <key>" ...`, or the **Authorize** button of Swagger UI. `/health` and `/health/ready` need none. Without `API_KEYS`, as on a developer's machine, the API is open and says so in its logs ([ADR-0018](docs/adr/0018-security.md)).

Errors:

| Code | When | Body |
|---|---|---|
| `401` | `API_KEYS` is set and the request has no valid key | `Missing or invalid API key (header X-API-Key).` |
| `422` | Missing field, value out of range, unknown category or field, `weekend` inconsistent with `day_of_week` | Every problem at once, with field, received value and rule |
| `413` | Batch over 1000 orders | `Batch limited to 1000 orders (received N).` |
| `429` | Production only, from nginx: over 10 requests per second per client, after a burst of 20 | `Too many requests. Retry later.` |
| `503` | No model loaded | `Prediction service temporarily unavailable: no model is loaded.` |
| `500` | Unexpected error | Generic message + `reference`; details only in server logs |

## Command line

```bash
python -m livraison_express serve                                        # start the HTTP API
python -m livraison_express train                                        # train and save model MODEL_VERSION
ORDER_SOURCE=postgres POSTGRES_DSN=postgresql://ml_reader:...@erp-postgres:5432/livraison_express \
  python -m livraison_express train                                      # train on the ERP's labelled orders
python -m livraison_express predict examples/order.json                  # one order -> JSON result
python -m livraison_express predict-batch examples/orders.csv out.csv    # CSV of orders -> CSV with predictions
python -m livraison_express.api.export_openapi                           # regenerate docs/openapi.json
python -m pytest                                                         # run the tests
TEST_POSTGRES_DSN=postgresql://postgres:test@127.0.0.1:55440/livraison_express \
  python -m pytest -m postgres                                           # PostgreSQL tests (see below)
TEST_RABBITMQ_URL=amqp://test:test@127.0.0.1:55672/ \
  python -m pytest -m rabbitmq                                           # queue tests (see Streaming)
ruff check .                                                             # lint (rules in pyproject.toml)
```

## Run with Docker

Two images built from one `Dockerfile` ([ADR-0008](docs/adr/0008-docker-images.md)): `train` writes a model into a volume, `serve` (the API) reads it.

```bash
docker compose run --rm train      # train MODEL_VERSION into the "models" volume (once per version)
docker compose up -d --wait api    # API on http://127.0.0.1:8000 (Swagger UI: /docs), returns once healthy
docker compose logs -f api         # follow the logs
docker compose down                # stop (add --volumes to delete the models and MLflow runs)
docker build --target test .       # run lint and tests inside the image
```

```
                 docker compose run --rm train          docker compose up -d --wait api
                 ┌──────────────────────────┐           ┌──────────────────────────┐
                 │ train image (+ mlflow)   │  writes   │ serve image (no mlflow)  │──► 127.0.0.1:8000
                 │ python -m ... train      │ ───────►  │ python -m ... serve      │
                 └──────────────────────────┘ "models"  └──────────────────────────┘
                                               volume      reads it read-only
```

- **Settings** come from environment variables, e.g. `MODEL_VERSION=2.1.0 docker compose run --rm train`. Compose also reads a `.env` file next to `docker-compose.yml`; no `.env` is ever copied into an image.
- **Security:** the containers run as a non-root user (uid 10001); the API has a read-only filesystem, a read-only model volume, no Linux capabilities, and only port 8000, published on `127.0.0.1`.
- **Size:** the serving image is about 160 MB compressed (most of it scipy, pandas, numpy and scikit-learn). The final images only receive the virtual environment built in earlier stages: no pip cache, tests or build tools.
- The CI job `docker image` runs these same steps on every pull request.

### Environments: local, test, production

| File | Orders come from | Images | Use |
|---|---|---|---|
| `docker-compose.yml` | generated in memory (`ORDER_SOURCE=memory`) | built locally | develop, CI |
| `docker-compose.test.yml` | the ERP simulator's PostgreSQL **read replica** (`ml_reader`) | built locally | test the whole chain with fake ERP data |
| `docker-compose.prod.yml` | the company's read replica, `POSTGRES_DSN` from `.env.prod` | released on ghcr.io | production, through `scripts/deploy.sh` |

```
 test:   ERP simulator ──> PostgreSQL primary ──streaming──> replica (erp-postgres) ──ml_reader──> train ──> models ──> api :8001
 prod:   company ERP ───> PostgreSQL primary ──────────────> replica ─────────── POSTGRES_DSN ──> train ──> models ──> api-blue | api-green ──> nginx :8000
```

Test environment, step by step:

```bash
docker network create livraison-net                                   # once (shared with Airflow)
docker compose -f docker-compose.test.yml up -d --build --wait postgres postgres-replica mongodb
docker compose -f docker-compose.test.yml up -d erp-simulator         # history, then a live batch every 5 s
docker compose -f docker-compose.test.yml run --rm train              # trains MODEL_VERSION on labelled ERP orders
docker compose -f docker-compose.test.yml up -d --wait api            # http://127.0.0.1:8001/docs
docker compose -f docker-compose.test.yml --profile train down -v     # delete everything
```

### Production

Blue/green on one Linux server ([ADR-0017](docs/adr/0017-deployment-strategy.md)): the new version starts beside the live one, is checked, then nginx sends it the traffic. Nothing is built and no database runs there; missing settings stop Compose with a message.

```
 client ──HTTPS──> TLS proxy of the host ──> 127.0.0.1:8000 nginx ──┬──> api-blue    live
                   (yours, not provided)     429 above 10 req/s     └ ─> api-green   idle, stopped
```

```bash
cp .env.prod.example .env.prod && chmod 600 .env.prod                                    # fill it in
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm train            # a first model
scripts/deploy.sh deploy 2.1.0 2.0.0      # APP_VERSION MODEL_VERSION: start, check, switch, stop the old
scripts/deploy.sh rollback                # back to the previous pair of versions
scripts/deploy.sh status                  # live colour, versions, containers
```

- **If the new version fails a check**, the script stops it and exits with an error; the live one keeps serving.
- **New model only:** `... run --rm -e MODEL_VERSION=2.0.1 train`, then `scripts/deploy.sh deploy 2.1.0 2.0.1`. The checks prove that the model is loaded, **not that it is good**: read its model card first, and roll back if its answers are wrong.
- **Rotate an API key:** set `API_KEYS=<old>,<new>` and deploy the same versions again; move the clients; remove `<old>` and deploy again.
- **After `docker compose down` or on a new server**, run `deploy`. Do not use a plain `up` for the API: only the script knows which versions each colour runs (`deploy/state/`).
- **TLS:** the published port speaks plain HTTP on loopback. The host's reverse proxy terminates HTTPS and must append the client's address to `X-Forwarded-For`.

### Published images

Pushing a version tag `vX.Y.Z` on `main` runs `.github/workflows/release.yml`: it checks that the tag matches `pyproject.toml` and `CHANGELOG.md`, publishes both images on GitHub Container Registry for `linux/amd64` and `linux/arm64` (Apple Silicon), then creates the GitHub release with the changelog section.

| Image | Tags |
|---|---|
| `ghcr.io/davidbohorquez/industrialisation_ia_cloud` (API) | `X.Y.Z`, `X.Y`, `latest` |
| `ghcr.io/davidbohorquez/industrialisation_ia_cloud-train` (training job) | `X.Y.Z`, `X.Y`, `latest` |

Run a released version without the source code:

```bash
docker volume create models
docker run --rm -v models:/app/artifacts ghcr.io/davidbohorquez/industrialisation_ia_cloud-train:2.0.0
docker run -d --name livraison-api -p 127.0.0.1:8000:8000 -v models:/app/artifacts:ro --read-only \
  ghcr.io/davidbohorquez/industrialisation_ia_cloud:2.0.0
docker ps --filter name=livraison-api   # wait until STATUS shows "(healthy)" instead of "(health: starting)"
curl http://127.0.0.1:8000/health/ready
```

The API needs a few seconds to start: until `docker ps` shows `(healthy)`, a request can get an empty reply (`curl: (52)`). The image's `HEALTHCHECK` calls `/health` every 2 seconds while the container starts. In a script, wait for it instead of retrying:

```bash
until [ "$(docker inspect --format '{{.State.Health.Status}}' livraison-api)" = healthy ]; do sleep 1; done
```

## Orchestration (Airflow)

Training is an execution process, not a build step ([ADR-0014](docs/adr/0014-airflow-retraining.md)): a new model is trained when enough new labelled orders have arrived, not when the code changes. Apache Airflow 3.4.0 (the official multi-container compose file, CeleryExecutor) checks the ERP database every 10 minutes. Airflow only orchestrates: the training runs in the training image, as with `docker compose run --rm train`.

```
 scheduler, every 10 minutes
        │
        v
 count_labelled_orders ──► enough_new_labels ──► train_model ───────────► record_labelled_count
 SQL, role ml_reader       >= 1000 new labels?   DockerOperator, via the   Airflow Variable: the
        │                  no: skip the rest     host's Docker socket      count at this training
        │                                              │ starts
        v                                              v
 erp-postgres:5432  <─────── livraison-net ───── livraison-express-train:local
 (ERP read replica)                              MODEL_VERSION=2.0.0+<UTC date and time of the run>
                                                       │ writes
                                                       v
                                  volume livraison-express-test_models ──> API, after a manual promotion
```

1. **Prerequisites**, at the repository root: Docker with at least 4 GB of memory; the training image, `docker compose -f docker-compose.test.yml build train`; the network `docker network create livraison-net`; the test environment running (see [Environments](#environments-local-test-production): `postgres`, `postgres-replica`, `mongodb`, `erp-simulator`), which puts the ERP read replica on that network as `erp-postgres` (read-only role `ml_reader`).
2. **Settings:** `cd orchestration/airflow && cp .env.example .env` (the official compose file requires a `.env`). On Linux, also set `AIRFLOW_UID=$(id -u)` and `DOCKER_GID=$(stat -c %g /var/run/docker.sock)` in `.env`.
3. **Once:** `docker compose up airflow-init` (creates Airflow's database and the admin account).
4. **Start:** `docker compose up -d --wait` (7 containers, returns once they are healthy, about a minute).
5. **UI:** http://127.0.0.1:8080, login `airflow` / `airflow` (`_AIRFLOW_WWW_USER_*` in `.env`). New DAGs start paused: switch `retrain_express_model` on in the UI, or run `docker compose exec airflow-worker airflow dags unpause retrain_express_model`.
6. **Run now** instead of waiting for the schedule: the UI's Trigger button, or `docker compose exec airflow-worker airflow dags trigger retrain_express_model --conf '{"min_new_labelled_orders": 1}'`. Below the threshold, `train_model` and `record_labelled_count` are skipped and the run still succeeds. Each task's log is in the UI (run, task, Logs), the training's included.
7. **Trained versions:** `docker run --rm -v livraison-express-test_models:/app/artifacts --entrypoint ls livraison-express-train:local /app/artifacts`.
8. **Promote** a version (manual, never done by the DAG): read its model card, then set the API's `MODEL_VERSION` to it (e.g. `2.0.0+20261120T173815`) and restart the API. In production, `scripts/deploy.sh deploy <APP_VERSION> <MODEL_VERSION>` does it without interruption; the version must be in that server's `models` volume.
9. **Stop:** `docker compose down`. Adding `-v` also deletes Airflow's database (run history and the label count), so the next run trains.

Settings, in `orchestration/airflow/.env` (the first three can also be changed for one run in the Trigger form):

| Variable | Default | Meaning |
|---|---|---|
| `MIN_NEW_LABELLED_ORDERS` | `1000` | New labelled orders since the last training needed to train (the simulator writes about one per second) |
| `MODEL_VERSION_PREFIX` | `2.0.0` | Trained versions are `<prefix>+<UTC date and time of the run>` |
| `TRAIN_IMAGE` | `livraison-express-train:local` | Image run by the DAG |
| `RETRAIN_SCHEDULE` | `*/10 * * * *` | When the DAG checks the database (cron, UTC) |
| `MODELS_VOLUME`, `MLRUNS_VOLUME` | `livraison-express-test_models`, `livraison-express-test_mlruns` | Volumes the training writes to |
| `ML_READER_PASSWORD` | `ml_reader` | Password of the read-only role, used by the connection `erp_postgres` |

**Security:** the Airflow worker mounts the host's Docker socket to start the training container, which is root-equivalent on the host. This is acceptable on a developer machine (UI on `127.0.0.1` only); in the cloud, the `KubernetesPodOperator` runs the same image without a socket (ADR-0014).

## Streaming: the logistician's screen

New ERP orders appear, already scored, on a web page where the logistician marks them as prepared ([ADR-0019](docs/adr/0019-streaming-orders-to-the-logistician.md)). Three commands of the serving image, around a RabbitMQ queue:

```
 ERP replica ──► relay ──► RabbitMQ ──► worker ──► deliveries-db ──► dashboard ══► browser
              new orders,   one order   scores,     (our own          live updates
              every 2 s     at a time   stores      PostgreSQL)       (Server-Sent Events)
```

Try it in the test environment. The first two settings make a simulated day last a few minutes (60 orders, 2 at a time); without them, a day is one batch of 5 orders:

```bash
export BATCH_SIZE=2 ORDERS_PER_DAY=60
docker network create livraison-net                                   # once
docker compose -f docker-compose.test.yml up -d --build --wait postgres postgres-replica mongodb
docker compose -f docker-compose.test.yml up -d erp-simulator
docker compose -f docker-compose.test.yml run --rm train              # the worker needs a model
docker compose -f docker-compose.test.yml up -d --wait relay worker dashboard
```

- **Screen:** http://127.0.0.1:8002. Set `DASHBOARD_PASSWORD` to require a password (any user name).
- **Queues:** http://127.0.0.1:15672 (`livraison` / `livraison`). `orders.to-score` holds the orders waiting, `orders.to-score.dead` those that could not be scored.
- **See the decoupling:** `docker compose -f docker-compose.test.yml stop worker`, watch the orders pile up in the queue, then `start worker`: they are all scored, none is lost.

**Production:** fill in the last section of `.env.prod` (three passwords), then `docker compose -f docker-compose.streaming.prod.yml --env-file .env.prod up -d --wait`. It reads the company's replica and uses the models trained with `docker-compose.prod.yml`; the screen is on `127.0.0.1:8002`, behind the host's TLS proxy.

The tests marked `rabbitmq` need a throwaway broker; they are skipped when `TEST_RABBITMQ_URL` is not set:

```bash
docker run -d --name mqtest -e RABBITMQ_DEFAULT_USER=test -e RABBITMQ_DEFAULT_PASS=test -p 127.0.0.1:55672:5672 rabbitmq:4.4-management
TEST_RABBITMQ_URL=amqp://test:test@127.0.0.1:55672/ python -m pytest -m rabbitmq    # once it has started, ~10 s
docker rm -f mqtest
```

## Configuration

Settings are read by `src/livraison_express/config.py` (`pydantic-settings`), in this priority order: environment variables, then a `.env` file at the project root, then the defaults below. Copy `.env.example` to `.env` to change them locally. Invalid values (e.g. `DECISION_THRESHOLD=abc`, or `ORDER_SOURCE=postgres` without `POSTGRES_DSN`) stop the program at startup with a clear message.

Each dependency has its own setting, not one environment name for all of them ([ADR-0013](docs/adr/0013-per-dependency-settings.md)): the training job can read the ERP while the API, in the same environment, reads no orders.

| Variable | Default | Meaning |
|---|---|---|
| `ORDER_SOURCE` | `memory` | Where jobs read orders from: `memory` (generated) or `postgres` (the ERP database, read-only) |
| `POSTGRES_DSN` | none | Required when `ORDER_SOURCE=postgres`: `postgresql://<user>:<password>@<host>:5432/<database>`, with the read-only role. A secret: never logged, never committed |
| `ARTIFACTS_DIR` | `<project>/artifacts` | Where model versions are stored |
| `MODEL_VERSION` | `2.0.0` | Version to train (must be new) or to load |
| `DECISION_THRESHOLD` | `0.5` | Probability from which an order is eligible (0 to 1) |
| `RANDOM_STATE` | `42` | Seed for data generation, split and model |
| `API_KEYS` | none | Keys the API accepts on `/v1/*`, comma-separated, at least 32 characters each (`openssl rand -hex 32`). Secrets. None: no authentication, with a warning at startup |
| `LOG_LEVEL` | `INFO` | Minimum level of log messages shown: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `RABBITMQ_URL` | none | Required by `relay` and `worker`: `amqp://<user>:<password>@<host>:5672/`. A secret |
| `DELIVERIES_DSN` | none | Required by `relay`, `worker` and `dashboard`: the application's own PostgreSQL database, not the ERP's. A secret |
| `RELAY_INTERVAL_SECONDS` | `2` | Pause between two reads of the ERP by the relay |
| `RELAY_BATCH_SIZE` | `100` | Most orders published per read |
| `DASHBOARD_PASSWORD` | none | Password of the logistician's screen (ASCII); none = open |
| `MLFLOW_TRACKING_URI` | `sqlite:///<project>/mlflow.db` | Where training runs are recorded (`mlflow ui --backend-store-uri sqlite:///mlflow.db`) |
| `MLFLOW_ARTIFACT_LOCATION` | `<project>/mlruns` | Where MLflow stores run files (model, model card) |

### Reading orders from the ERP (PostgreSQL)

With `ORDER_SOURCE=postgres`, the training job reads the labelled orders (`express_eligible` not NULL) of the ERP's `public.orders` table through `PostgresOrderReader` ([ADR-0012](docs/adr/0012-read-only-order-reader.md)). It can only read: the class has no `save` method, its connection runs every transaction `READ ONLY`, and the DSN names the read-only role `ml_reader`. Each row is translated into the application's vocabulary by `erp_order_mapper.py` (`rain` -> `pluie`, `suburb` -> `banlieue`, capacity in slots out of 50 -> share between 0 and 1...). A row with a value the mapper does not know is skipped and counted in a warning.

The tests marked `postgres` need a throwaway server; they are skipped when `TEST_POSTGRES_DSN` is not set. Each test creates its own schema and drops it afterwards:

```bash
docker run -d --name pgtest -e POSTGRES_PASSWORD=test -e POSTGRES_DB=livraison_express -p 127.0.0.1:55440:5432 postgres:17-alpine
TEST_POSTGRES_DSN=postgresql://postgres:test@127.0.0.1:55440/livraison_express python -m pytest -m postgres
docker rm -f pgtest
```

## Project structure

```
.
├── pyproject.toml                    # package definition, dependency ranges (pip install --no-deps -e .)
├── uv.lock                           # exact versions of every dependency (generated)
├── requirements*.lock                # one install profile per file (generated from uv.lock)
├── scripts/update-locks.sh           # regenerates uv.lock and the requirements*.lock files
├── scripts/deploy.sh                 # production: blue/green deployment, rollback, status
├── deploy/nginx/api.conf             # production reverse proxy: live colour, rate limit, timeouts
├── deploy/state/                     # live colour and versions on this host (written by deploy.sh, git-ignored)
├── .github/workflows/ci.yml          # CI: lint, tests per install profile, lock files check, images
├── .github/workflows/release.yml     # on a version tag: publish the images, create the release
├── .github/ISSUE_TEMPLATE/           # bug report and feature request forms (+ pull_request_template.md)
├── CONTRIBUTING.md                   # how to report, set up, branch, commit and release
├── SECURITY.md                       # supported versions, private vulnerability reporting
├── CODE_OF_CONDUCT.md                # community rules (Contributor Covenant 3.0)
├── CHANGELOG.md                      # notable changes per version (Keep a Changelog)
├── LICENSE                           # MIT
├── Dockerfile                        # multi-stage: test, train and serve images
├── .dockerignore                     # allow-list of the files the images may contain
├── docker-compose.yml                # train job + API sharing a model volume
├── docker-compose.test.yml           # test environment: ERP simulator + replica + train + API
├── docker-compose.prod.yml           # production: released images, nginx + blue/green API, train
├── docker-compose.streaming.prod.yml # production: relay, worker, dashboard, RabbitMQ, deliveries database
├── erp-simulator/                    # course ERP simulator (TP4): fills PostgreSQL and MongoDB
├── orchestration/airflow/            # Airflow: official compose file (changes in its header), .env.example
│   └── dags/retrain_express_model.py # retraining DAG: count labels -> threshold -> training image
├── src/livraison_express/
│   ├── __main__.py                   # entry point: python -m livraison_express
│   ├── cli.py                        # commands serve / train / predict / predict-batch / relay / worker / dashboard
│   ├── config.py                     # settings: environment variables, .env, defaults
│   ├── logging_config.py             # LOG_LEVEL and log format
│   ├── factory.py                    # picks the implementation for each abstraction (from settings)
│   ├── api/
│   │   ├── app.py                    # FastAPI endpoints and error handling
│   │   ├── security.py               # API key check (X-API-Key)
│   │   ├── schemas.py                # Pydantic models = OpenAPI contract
│   │   ├── main.py                   # app instance for uvicorn
│   │   └── export_openapi.py         # writes docs/openapi.json
│   ├── dashboard/                    # the logistician's screen (FastAPI + index.html)
│   ├── abstractions/
│   │   ├── model_repository.py       # ModelRepository (ABC)
│   │   ├── order_repository.py       # OrderReader, OrderFeed, OrderWriter, OrderRepository (ABCs): orders as dicts
│   │   ├── order_queue.py            # OrderPublisher, OrderConsumer (ABCs)
│   │   ├── delivery_store.py         # DeliveryStore, RelayPosition (ABCs)
│   │   ├── errors.py                 # TemporaryFailure: a dependency is down, retry
│   │   ├── explanation_generator.py  # ExplanationGenerator (ABC)
│   │   └── experiment_tracker.py     # ExperimentTracker (ABC)
│   ├── core/
│   │   ├── domain.py                 # TrainedModel, ModelEntity (model card), Prediction, Factor
│   │   ├── features.py               # feature contract: lists and allowed categories
│   │   ├── data_quality.py           # validation and cleaning
│   │   ├── training.py               # run_training: the training job (data -> save -> track)
│   │   ├── streaming.py              # relay_new_orders, DeliveryScorer
│   │   ├── explanation.py            # contributions + TemplateExplanationGenerator
│   │   └── learning/
│   │       ├── ml_pipeline.py            # MLPipeline: preprocessing + logistic regression
│   │       ├── train_test_splitter.py    # TrainTestSplitter: stratified 80/20 split
│   │       ├── ml_trainer.py             # MLTrainer: fit, evaluate, model card
│   │       └── ml_predict.py             # MLPredict: probability -> decision
│   └── infrastructure/
│       ├── mlflow_tracking.py        # MlflowExperimentTracker (any environment)
│       ├── dev/
│       │   ├── order_generator.py            # generate_orders(): synthetic labelled orders
│       │   ├── in_memory_order_repository.py # InMemoryOrderRepository (read + write)
│       │   └── file_model_repository.py      # FileModelRepository
│       ├── rabbitmq/                 # queue, message format, dead letters
│       └── postgres/
│           ├── erp_order_mapper.py           # ERP row -> canonical order (anti-corruption layer)
│           ├── postgres_order_reader.py      # PostgresOrderReader: reads the ERP, cannot write
│           └── postgres_delivery_store.py    # our own database: deliveries, relay position
├── tests/
├── examples/                         # sample inputs
├── docs/
│   ├── adr/                          # architecture decision records
│   └── openapi.json                  # API contract (generated)
└── notebooks/                        # original experiment (reference only)
```

## Architecture

Business code (`core/`) depends only on abstractions. Entry points (CLI, API) and the implementations in `infrastructure/` are connected in one place, `factory.py`, which picks each implementation from its own setting (dependency inversion, the "D" in SOLID). Code that only reads orders, like training, receives an `OrderReader`: it cannot write, whatever the source (interface segregation, the "I").

```
  terminal ──> cli.py ───────┐
                             ├──> factory.py ──> core/ (learning/, training, explanation)
  HTTP ──────> api/ ─────────┘                      │
               (Pydantic, OpenAPI)                  v
                                       abstractions/ (ABC contracts)
                                                    ^
                                                    │ implemented by
    infrastructure/ (dev/, postgres/, mlflow_tracking.py)  +  core/explanation.py (template)
```

Decisions are recorded in `docs/adr/`:

- [ADR-0000](docs/adr/0000-model-artifact-storage.md): model artifacts in a local directory, one folder per version
- [ADR-0001](docs/adr/0001-order-data-source.md): training data source abstracted per environment (superseded by ADR-0005 and ADR-0013)
- [ADR-0002](docs/adr/0002-notebook-scope.md): which notebook code goes into the application
- [ADR-0003](docs/adr/0003-http-api.md): HTTP API, OpenAPI contract and explanations
- [ADR-0004](docs/adr/0004-mlflow-tracking-and-model-card.md): MLflow experiment tracking and model card
- [ADR-0005](docs/adr/0005-align-with-correction.md): orders as dicts in an `OrderRepository`, learning classes aligned with the course correction
- [ADR-0006](docs/adr/0006-branching-model.md): GitFlow branches, semantic version tags and Docker image tags
- [ADR-0007](docs/adr/0007-dependency-management.md): dependency ranges, `train` extra, dev/notebook groups, `uv.lock` exported to one lock file per install profile, CI per profile
- [ADR-0008](docs/adr/0008-docker-images.md): one multi-stage Dockerfile for the train and serve images, the model in a volume, rootless and read-only containers
- [ADR-0009](docs/adr/0009-read-orders-from-postgres-replica.md): orders read from PostgreSQL (full history) through a read-only role on a streaming replica, never the production primary; MongoDB as fallback
- [ADR-0010](docs/adr/0010-labels-in-the-erp-simulator.md): the order outcome (`express_eligible`) simulated in the ERP simulator with the course heuristic, revealed after a simulated delay
- [ADR-0011](docs/adr/0011-canonical-vocabulary-and-source-adapters.md): the application's own category vocabulary, adjusted so every source maps into it, and one adapter per source in `infrastructure/`
- [ADR-0012](docs/adr/0012-read-only-order-reader.md): `OrderReader` and `OrderWriter` split; `PostgresOrderReader` reads the ERP and cannot write (no `save`, read-only connection and role)
- [ADR-0013](docs/adr/0013-per-dependency-settings.md): one setting per dependency (`ORDER_SOURCE`, `POSTGRES_DSN`) instead of the `APP_ENV` profile
- [ADR-0014](docs/adr/0014-airflow-retraining.md): Airflow (official CeleryExecutor compose) retrains the model when enough new labelled orders arrived, by running the training image; promotion stays manual
- [ADR-0015](docs/adr/0015-deployment-platform.md): Docker Compose on one Linux server, and when to move to Kubernetes or a managed platform
- [ADR-0016](docs/adr/0016-hosting.md): hosted on the company's premises, next to the data; what would trigger a move to the cloud
- [ADR-0017](docs/adr/0017-deployment-strategy.md): blue/green deployment; rolling back the code and rolling back the model are different problems
- [ADR-0018](docs/adr/0018-security.md): API key, rate limit and TLS; every threat with its measure, and what is not covered
- [ADR-0019](docs/adr/0019-streaming-orders-to-the-logistician.md): new orders streamed through RabbitMQ, scored, and shown live to the logistician; no distributed computing

## Status

- [x] Experimental notebook
- [x] Project structure
- [x] Notebook logic moved into `src/`
- [x] Model repository (abstraction + local file implementation)
- [x] Tests
- [x] Prediction API with OpenAPI contract
- [x] Template explanation (LLM-ready abstraction)
- [x] Model card and MLflow experiment tracking
- [ ] LLM explanation generator
- [x] Continuous integration (GitHub Actions) and locked dependencies
- [x] Collaboration files: license, contributing guide, security policy, code of conduct, changelog
- [x] Docker images (test, train, serve) and docker-compose
- [x] Release pipeline (images published on each version tag)
- [x] ERP data source (PostgreSQL read replica) and test / production compose files
- [x] Retraining orchestrated by Airflow
- [x] Blue/green deployment with rollback, API key and rate limiting
- [x] Streaming: live screen of the deliveries to prepare (RabbitMQ)

## Limitations

- The dataset is synthetic; performance on real data may differ.
- The model is a decision aid and must not replace business rules.
- Explanations describe each feature's effect compared with an average order; they explain the model, not the real-world cause.

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for the setup, the branching model and the checks a pull request must pass. Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md). Notable changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Security

Report vulnerabilities privately, never in a public issue: see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE): you may use, copy, modify and distribute the code, including commercially, as long as the copyright and license notice stay with it. It comes without warranty.
