from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

# Where the orders are read from (ADR-0013): generated in memory, or the ERP's PostgreSQL.
OrderSource = Literal["memory", "postgres"]

# `openssl rand -hex 32` gives 64 characters. Also rejects a placeholder left in .env.prod.
MIN_API_KEY_LENGTH = 32


class Settings(BaseSettings):
    """Priority: environment variables, then the project's .env file, then these defaults.

    One setting per dependency (ADR-0013): each one chooses its own implementation in
    factory.py, instead of a single environment name choosing all of them.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        # A validation error would print the raw input, secrets included: it names the setting only.
        hide_input_in_errors=True,
    )

    order_source: OrderSource = "memory"
    # SecretStr: shown as '**********' in repr, logs and validation errors (it holds a password).
    postgres_dsn: SecretStr | None = None
    artifacts_dir: Path = PROJECT_ROOT / "artifacts"
    model_version: str = "2.0.0"
    decision_threshold: float = Field(default=0.5, ge=0, le=1)
    random_state: int = 42
    log_level: LogLevel = "INFO"
    # Keys accepted by the API on /v1/* (ADR-0018), comma-separated: two during a rotation.
    # NoDecode: pydantic-settings would otherwise parse a collection as JSON.
    api_keys: Annotated[tuple[SecretStr, ...], NoDecode] = ()
    # Streaming (ADR-0019): needed by the relay, worker and dashboard commands only.
    rabbitmq_url: SecretStr | None = None
    deliveries_dsn: SecretStr | None = None
    relay_interval_seconds: float = Field(default=2, gt=0)
    relay_batch_size: int = Field(default=100, ge=1)
    # Asked by the browser (user name ignored). None: the dashboard is open to whoever reaches it.
    dashboard_password: SecretStr | None = None
    mlflow_tracking_uri: str = f"sqlite:///{PROJECT_ROOT / 'mlflow.db'}"
    mlflow_artifact_location: str = str(PROJECT_ROOT / "mlruns")

    @field_validator("api_keys", mode="before")
    @classmethod
    def _split_api_keys(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        keys = [key.strip() for key in value.split(",") if key.strip()]
        # Fail closed: "," or a typo must stop the program, not open the API. No key in a message.
        if not keys:
            raise ValueError("API_KEYS is set but contains no key")
        for key in keys:
            if len(key) < MIN_API_KEY_LENGTH or not key.isascii() or not key.isprintable():
                raise ValueError(
                    f"each key of API_KEYS needs at least {MIN_API_KEY_LENGTH} printable ASCII "
                    "characters, e.g. the output of: openssl rand -hex 32"
                )
        return keys

    @field_validator("dashboard_password")
    @classmethod
    def _password_is_ascii(cls, value: SecretStr | None) -> SecretStr | None:
        # FastAPI decodes Basic credentials as ASCII: any other password could never match.
        if value is not None and not value.get_secret_value().isascii():
            raise ValueError("DASHBOARD_PASSWORD must only contain ASCII characters (no accents)")
        return value

    @model_validator(mode="after")
    def _postgres_source_needs_a_dsn(self) -> Self:
        # Checked at startup: a missing DSN fails here, not after minutes of work in a job.
        if self.order_source == "postgres" and self.postgres_dsn is None:
            raise ValueError(
                "ORDER_SOURCE=postgres needs POSTGRES_DSN, e.g. "
                "postgresql://<user>:<password>@<host>:5432/<database>"
            )
        return self


def load_settings() -> Settings:
    return Settings()
