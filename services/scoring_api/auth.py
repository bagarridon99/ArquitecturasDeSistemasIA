"""X-API-Key authentication: keys and roles come from environment variables."""
import hmac
import os
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException


@dataclass(frozen=True)
class Principal:
    user: str
    role: str


def _configured() -> list[tuple[str, Principal]]:
    return [
        (os.environ.get("API_KEY_CORE", ""), Principal("core-service", "core")),
        (os.environ.get("API_KEY_ANALYST", ""), Principal("analyst", "analyst")),
        (os.environ.get("API_KEY_SUPERVISOR", ""), Principal("supervisor", "supervisor")),
    ]


def authenticate(x_api_key: str | None = Header(default=None)) -> Principal:
    """401 when the key is missing or unknown."""
    if x_api_key:
        for key, principal in _configured():
            if key and hmac.compare_digest(key.encode(), x_api_key.encode()):
                return principal
    raise HTTPException(status_code=401, detail="invalid api key")


def require(*roles: str):
    """403 when the authenticated role is not one of `roles`."""
    def dependency(principal: Principal = Depends(authenticate)) -> Principal:
        if principal.role not in roles:
            raise HTTPException(status_code=403, detail="insufficient role")
        return principal
    return dependency
