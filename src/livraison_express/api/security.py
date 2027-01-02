import hmac
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader
from pydantic import SecretStr

API_KEY_HEADER = "X-API-Key"

# auto_error=False: a missing key goes through the same check, and the same 401, as a wrong one.
_api_key_header = APIKeyHeader(
    name=API_KEY_HEADER,
    scheme_name="ApiKey",
    description="Required when the server sets API_KEYS (always in production).",
    auto_error=False,
)


def require_api_key(api_keys: Sequence[SecretStr]) -> Callable[..., Awaitable[None]]:
    """Dependency that rejects a request without one of `api_keys` (ADR-0018).

    With no configured key it accepts every request: local and test environments only.
    """
    accepted = [key.get_secret_value().encode() for key in api_keys]

    async def check(received: Annotated[str | None, Security(_api_key_header)]) -> None:
        if not accepted:
            return
        candidate = (received or "").encode()
        # compare_digest takes the same time wherever the first difference is, and the list
        # (not a generator) compares every key: the response time does not help guess a key.
        if not any([hmac.compare_digest(candidate, key) for key in accepted]):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                f"Missing or invalid API key (header {API_KEY_HEADER}).",
                headers={"WWW-Authenticate": "ApiKey"},
            )

    return check
